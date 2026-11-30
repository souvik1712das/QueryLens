"""Lightweight data-freshness snapshot from a live Elasticsearch index.

One bounded ``_search`` (``size: 0`` plus a few metric aggregations) answers:
how old is the newest document, how much data arrived recently, and is the index
fresh, aging, or stale. This module never writes to the cluster and is safe to
poll on a short interval.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from querylens.es.client import ESClient, ESError
from querylens.logging_config import get_logger, log_event

logger = get_logger("es.freshness")

DEFAULT_FRESH_MINUTES = 15
DEFAULT_STALE_MINUTES = 120
RECENT_WINDOW_MINUTES = 5
RATE_WINDOW_MINUTES = 60

VALID_STATUSES = {"fresh", "aging", "stale", "unknown", "unavailable"}


def _env_minutes(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return max(1, value)


def fresh_thresholds() -> tuple[int, int]:
    """Return (fresh_minutes, stale_minutes) from environment or defaults."""
    fresh = _env_minutes("QUERYLENS_FRESH_MINUTES", DEFAULT_FRESH_MINUTES)
    stale = _env_minutes("QUERYLENS_STALE_MINUTES", DEFAULT_STALE_MINUTES)
    return fresh, max(fresh + 1, stale)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_es_date(value: Any) -> datetime | None:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000.0, tz=timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


@dataclass
class FreshnessSnapshot:
    status: str
    index: str
    time_field: str
    checked_at: str
    newest_at: str | None = None
    oldest_at: str | None = None
    age_seconds: float | None = None
    docs_total: int = 0
    docs_last_5m: int = 0
    docs_last_1h: int = 0
    rate_per_minute: float = 0.0
    fresh_minutes: int = DEFAULT_FRESH_MINUTES
    stale_minutes: int = DEFAULT_STALE_MINUTES
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "index": self.index,
            "time_field": self.time_field,
            "checked_at": self.checked_at,
            "newest_at": self.newest_at,
            "oldest_at": self.oldest_at,
            "age_seconds": self.age_seconds,
            "docs_total": self.docs_total,
            "docs_last_5m": self.docs_last_5m,
            "docs_last_1h": self.docs_last_1h,
            "rate_per_minute": self.rate_per_minute,
            "fresh_minutes": self.fresh_minutes,
            "stale_minutes": self.stale_minutes,
            "message": self.message,
        }


def _unavailable(index: str, time_field: str, message: str, *, fresh: int, stale: int) -> FreshnessSnapshot:
    return FreshnessSnapshot(
        status="unavailable",
        index=index,
        time_field=time_field,
        checked_at=_iso(datetime.now(timezone.utc)),
        fresh_minutes=fresh,
        stale_minutes=stale,
        message=message,
    )


def compute_freshness(
    client: ESClient,
    index: str,
    time_field: str,
    *,
    now: datetime | None = None,
    fresh_minutes: int | None = None,
    stale_minutes: int | None = None,
) -> FreshnessSnapshot:
    """Compute a freshness snapshot with one bounded search.

    ``now`` is injectable for deterministic tests. Failures degrade to an
    ``unavailable`` snapshot rather than raising, so polling never breaks the UI.
    """
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    fresh = fresh_minutes or fresh_thresholds()[0]
    stale = stale_minutes or fresh_thresholds()[1]
    stale = max(fresh + 1, stale)

    if not time_field:
        return _unavailable(
            index, time_field, "No time field is configured for this index.",
            fresh=fresh, stale=stale,
        )

    recent_start = _iso(current - timedelta(minutes=RECENT_WINDOW_MINUTES))
    rate_start = _iso(current - timedelta(minutes=RATE_WINDOW_MINUTES))
    current_iso = _iso(current)
    body: dict[str, Any] = {
        "size": 0,
        "aggs": {
            "newest": {"max": {"field": time_field}},
            "oldest": {"min": {"field": time_field}},
            "recent": {
                "filter": {"range": {time_field: {"gte": recent_start, "lte": current_iso}}}
            },
            "rate_window": {
                "filter": {"range": {time_field: {"gte": rate_start, "lte": current_iso}}}
            },
        },
    }

    try:
        response = client.search(index, body)
    except ESError as exc:
        log_event(
            "freshness_unavailable",
            logger=logger,
            level=logging.WARNING,
            index=index,
            error=str(exc)[:300],
        )
        return _unavailable(
            index, time_field, f"Could not read freshness from Elasticsearch: {exc}",
            fresh=fresh, stale=stale,
        )

    aggs = response.get("aggregations") or {}
    newest_raw = (aggs.get("newest") or {}).get("value")
    docs_total = int(((response.get("hits") or {}).get("total") or {}).get("value") or 0)
    if newest_raw is None:
        return FreshnessSnapshot(
            status="unknown",
            index=index,
            time_field=time_field,
            checked_at=current_iso,
            docs_total=docs_total,
            fresh_minutes=fresh,
            stale_minutes=stale,
            message="No documents with a timestamp were found in this index.",
        )

    newest = _parse_es_date(newest_raw)
    oldest = _parse_es_date((aggs.get("oldest") or {}).get("value"))
    age_seconds = (current - newest).total_seconds() if newest else None
    docs_last_5m = int((aggs.get("recent") or {}).get("doc_count") or 0)
    docs_last_1h = int((aggs.get("rate_window") or {}).get("doc_count") or 0)
    rate = round(docs_last_1h / RATE_WINDOW_MINUTES, 2)

    if age_seconds is None:
        status = "unknown"
        message = "Newest timestamp could not be parsed."
    elif age_seconds <= fresh * 60:
        status = "fresh"
        message = f"Fresh — newest document is {_human_age(age_seconds)} old."
    elif age_seconds <= stale * 60:
        status = "aging"
        message = f"Newest document is {_human_age(age_seconds)} old — ingest may be slowing."
    else:
        status = "stale"
        message = (
            f"Newest document is {_human_age(age_seconds)} old — "
            "this index looks stale."
        )

    snapshot = FreshnessSnapshot(
        status=status,
        index=index,
        time_field=time_field,
        checked_at=current_iso,
        newest_at=_iso(newest) if newest else str(newest_raw),
        oldest_at=_iso(oldest) if oldest else None,
        age_seconds=round(age_seconds, 1) if age_seconds is not None else None,
        docs_total=docs_total,
        docs_last_5m=docs_last_5m,
        docs_last_1h=docs_last_1h,
        rate_per_minute=rate,
        fresh_minutes=fresh,
        stale_minutes=stale,
        message=message,
    )
    log_event(
        "freshness_checked",
        logger=logger,
        index=index,
        status=status,
        age_seconds=snapshot.age_seconds,
        rate_per_minute=rate,
    )
    return snapshot


def _human_age(seconds: float) -> str:
    minutes = seconds / 60.0
    if minutes < 1:
        return f"{int(seconds)}s"
    if minutes < 60:
        return f"{minutes:.0f}m"
    hours = minutes / 60.0
    if hours < 24:
        return f"{hours:.1f}h"
    return f"{hours / 24.0:.1f}d"
