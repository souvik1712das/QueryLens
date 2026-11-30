"""Durable per-conversation canvas cards for QueryLens.

The canvas holds *compact summaries* of executed results (a headline, a short
answer, and at most a handful of label/value chart points). Raw Elasticsearch
documents are deliberately never persisted, matching the conversation store.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from querylens.config import default_db_path
from querylens.logging_config import get_logger, log_event

logger = get_logger("store.canvas")

MAX_ITEMS_PER_CONVERSATION = 12
MAX_SERIES_POINTS = 8

_SCHEMA = """
CREATE TABLE IF NOT EXISTS canvas_items (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    subtitle TEXT NOT NULL DEFAULT '',
    answer TEXT NOT NULL DEFAULT '',
    headline TEXT NOT NULL DEFAULT '',
    series_json TEXT NOT NULL DEFAULT '[]',
    source_run_id INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_canvas_conversation
    ON canvas_items (conversation_id, created_at);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value or [], default=str)


def _clean_series(series: Any) -> list[dict[str, Any]]:
    """Normalize chart points to a bounded, JSON-safe list."""
    if not isinstance(series, list):
        return []
    cleaned: list[dict[str, Any]] = []
    for point in series[:MAX_SERIES_POINTS]:
        if not isinstance(point, dict):
            continue
        label = str(point.get("label") or "").strip()[:120]
        if not label:
            continue
        value = point.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            # Drop points whose value is not a simple scalar (e.g. a raw doc).
            continue
        if isinstance(value, str):
            value = value[:120]
        cleaned.append({"label": label, "value": value})
    return cleaned


@dataclass
class CanvasItem:
    id: str
    conversation_id: str
    kind: str
    title: str
    subtitle: str
    answer: str
    headline: str
    series: list[dict[str, Any]] = field(default_factory=list)
    source_run_id: int | None = None
    created_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "conversation_id": self.conversation_id,
            "kind": self.kind,
            "title": self.title,
            "subtitle": self.subtitle,
            "answer": self.answer,
            "headline": self.headline,
            "series": self.series,
            "source_run_id": self.source_run_id,
            "created_at": self.created_at,
        }


class CanvasStore:
    """SQLite-backed canvas, sharing the audit/conversation database file."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        max_items: int = MAX_ITEMS_PER_CONVERSATION,
    ) -> None:
        self.path = Path(path) if path else default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_items = max(1, int(max_items))
        with self._connect() as connection:
            connection.executescript(_SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _item(row: sqlite3.Row) -> CanvasItem:
        try:
            series = json.loads(str(row["series_json"] or "[]"))
        except (TypeError, ValueError):
            series = []
        if not isinstance(series, list):
            series = []
        return CanvasItem(
            id=str(row["id"]),
            conversation_id=str(row["conversation_id"]),
            kind=str(row["kind"]),
            title=str(row["title"]),
            subtitle=str(row["subtitle"] or ""),
            answer=str(row["answer"] or ""),
            headline=str(row["headline"] or ""),
            series=_clean_series(series),
            source_run_id=(int(row["source_run_id"]) if row["source_run_id"] is not None else None),
            created_at=str(row["created_at"]),
        )

    # ── items ─────────────────────────────────────────────────────────────────

    def add(
        self,
        conversation_id: str,
        *,
        kind: str,
        title: str,
        subtitle: str = "",
        answer: str = "",
        headline: str = "",
        series: Any = None,
        source_run_id: int | None = None,
    ) -> CanvasItem | None:
        if kind not in {"kpi", "chart"}:
            raise ValueError(f"Unsupported canvas card kind: {kind}")
        cleaned_title = (title or "").strip()[:120]
        if not cleaned_title:
            return None
        item_id = f"card_{secrets.token_hex(8)}"
        now = _now()
        with self._connect() as connection:
            if connection.execute(
                "SELECT 1 FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone() is None:
                return None
            connection.execute(
                "INSERT INTO canvas_items (id, conversation_id, kind, title, subtitle, "
                "answer, headline, series_json, source_run_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    item_id,
                    conversation_id,
                    kind,
                    cleaned_title,
                    (subtitle or "").strip()[:240],
                    (answer or "").strip()[:600],
                    (headline or "").strip()[:80],
                    _json(_clean_series(series)),
                    source_run_id,
                    now,
                ),
            )
            self._prune(connection, conversation_id)
            row = connection.execute(
                "SELECT * FROM canvas_items WHERE id = ?", (item_id,)
            ).fetchone()
        log_event(
            "canvas_item_added",
            logger=logger,
            conversation_id=conversation_id,
            item_id=item_id,
            kind=kind,
        )
        assert row is not None
        return self._item(row)

    def list(self, conversation_id: str, limit: int = MAX_ITEMS_PER_CONVERSATION) -> list[CanvasItem]:
        limit = max(1, min(int(limit), 50))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM canvas_items WHERE conversation_id = ? "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                (conversation_id, limit),
            ).fetchall()
        return [self._item(row) for row in reversed(rows)]

    def delete(self, conversation_id: str, item_id: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM canvas_items WHERE id = ? AND conversation_id = ?",
                (item_id, conversation_id),
            )
        deleted = bool(cursor.rowcount)
        if deleted:
            log_event(
                "canvas_item_deleted",
                logger=logger,
                conversation_id=conversation_id,
                item_id=item_id,
            )
        return deleted

    def clear(self, conversation_id: str) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM canvas_items WHERE conversation_id = ?",
                (conversation_id,),
            )
        count = int(cursor.rowcount or 0)
        if count:
            log_event(
                "canvas_cleared",
                logger=logger,
                conversation_id=conversation_id,
                count=count,
            )
        return count

    def count(self, conversation_id: str) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS total FROM canvas_items WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
        return int(row["total"] or 0) if row else 0

    def _prune(self, connection: sqlite3.Connection, conversation_id: str) -> None:
        rows = connection.execute(
            "SELECT id FROM canvas_items WHERE conversation_id = ? "
            "ORDER BY created_at DESC, id DESC",
            (conversation_id,),
        ).fetchall()
        for row in rows[self.max_items :]:
            connection.execute("DELETE FROM canvas_items WHERE id = ?", (row["id"],))
