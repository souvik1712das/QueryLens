"""Structured intent spec — the contract between question and query."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

_ALLOWED_METRICS = {
    "count",
    "sum",
    "avg",
    "min",
    "max",
    "cardinality",
    "none",
}
_ALLOWED_SHAPES = {"scalar", "time_series", "terms", "documents"}


class IntentError(ValueError):
    """Raised when an intent spec is structurally invalid."""


def _require_dict(value: Any, name: str) -> dict:
    if not isinstance(value, dict):
        raise IntentError(f"{name} must be an object")
    return value


def _require_list(value: Any, name: str) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise IntentError(f"{name} must be an array")
    return value


@dataclass
class IntentSpec:
    metric: dict
    filters: list[dict]
    group_by: list[dict]
    time_range: dict
    expected_shape: str
    assumptions: list[str] = field(default_factory=list)
    sort: dict | None = None
    limit: int = 0

    @classmethod
    def from_dict(cls, data: dict) -> "IntentSpec":
        if not isinstance(data, dict):
            raise IntentError("Intent must be a JSON object")

        metric = _require_dict(data.get("metric") or {"type": "none"}, "metric")
        metric_type = str(metric.get("type", "none")).lower()
        if metric_type not in _ALLOWED_METRICS:
            raise IntentError(f"Unsupported metric type: {metric_type}")
        metric["type"] = metric_type
        if metric_type not in {"count", "none"} and not metric.get("field"):
            raise IntentError(f"Metric '{metric_type}' requires a field")

        filters = _require_list(data.get("filters"), "filters")
        for item in filters:
            if not isinstance(item, dict) or not item.get("field"):
                raise IntentError("Each filter needs a 'field'")

        group_by = _require_list(data.get("group_by"), "group_by")
        for item in group_by:
            if not isinstance(item, dict) or not item.get("field"):
                raise IntentError("Each group_by entry needs a 'field'")

        time_range = _require_dict(data.get("time_range") or {}, "time_range")
        if not time_range.get("from") or not time_range.get("to"):
            raise IntentError("time_range requires 'from' and 'to'")

        shape = str(data.get("expected_shape", "scalar")).lower()
        if shape not in _ALLOWED_SHAPES:
            raise IntentError(f"Unsupported expected_shape: {shape}")

        try:
            limit = int(data.get("limit") or 0)
        except (TypeError, ValueError) as exc:
            raise IntentError("limit must be an integer") from exc

        assumptions = data.get("assumptions") or []
        if not isinstance(assumptions, list):
            assumptions = [str(assumptions)]

        sort = data.get("sort")
        if sort is not None and not isinstance(sort, dict):
            sort = None

        return cls(
            metric=metric,
            filters=filters,
            group_by=group_by,
            time_range=time_range,
            expected_shape=shape,
            assumptions=[str(a) for a in assumptions],
            sort=sort,
            limit=max(limit, 0),
        )

    def to_dict(self) -> dict:
        return {
            "metric": self.metric,
            "filters": self.filters,
            "group_by": self.group_by,
            "time_range": self.time_range,
            "expected_shape": self.expected_shape,
            "assumptions": self.assumptions,
            "sort": self.sort,
            "limit": self.limit,
        }

    def time_range_days(self) -> float | None:
        try:
            start = datetime.fromisoformat(str(self.time_range["from"]).replace("Z", "+00:00"))
            end = datetime.fromisoformat(str(self.time_range["to"]).replace("Z", "+00:00"))
        except (KeyError, ValueError):
            return None
        return (end - start).total_seconds() / 86400.0

    def plain_english(self) -> str:
        metric_type = self.metric.get("type", "none")
        metric_field = self.metric.get("field")
        if metric_type == "count":
            metric = "Count of records"
        elif metric_type == "none":
            metric = "Retrieve records"
        elif metric_field:
            metric = f"{metric_type.upper()} of {metric_field}"
        else:
            metric = metric_type

        parts = [metric]
        if self.filters:
            rendered = []
            for item in self.filters:
                rendered.append(
                    f"{item.get('field')} {item.get('op', 'eq')} {item.get('value')!r}"
                )
            parts.append("where " + " and ".join(rendered))

        if self.group_by:
            groups = []
            for item in self.group_by:
                bucket = item.get("bucket")
                groups.append(
                    f"{item.get('field')} ({bucket} buckets)" if bucket else str(item.get("field"))
                )
            parts.append("grouped by " + ", ".join(groups))

        parts.append(
            f"from {self.time_range.get('from')} to {self.time_range.get('to')}"
        )
        if self.expected_shape:
            parts.append(f"expected shape: {self.expected_shape}")

        sentence = ", ".join(parts) + "."
        if self.assumptions:
            sentence += " Assumptions: " + "; ".join(self.assumptions)
        return sentence


_DOCUMENT_REQUEST = re.compile(
    r"\b(show|find|list|display|get|retrieve|lookup|look\s+up)\b", re.IGNORECASE
)
_TRANSACTION_NOUN = re.compile(
    r"\b(transactions?|records?|logs?|entries|rows|documents?)\b", re.IGNORECASE
)
_AGGREGATE_HINT = re.compile(
    r"\b(number|counts?|how\s+many|totals?|sum|average|avg|rates?|volumes?|"
    r"breakdown|distribution|trend|per|top|most|least)\b"
    r"|\bbreak\s+down\b"
    r"|\bgrouped\s+by\b"
    r"|\bby\s+(status|flag|partner|country|currency|hour|day|error\s+code|operation)\b",
    re.IGNORECASE,
)


def apply_question_shape_hints(intent: IntentSpec, question: str) -> list[str]:
    """Correct the common "show transactions" → scalar misclassification.

    A local model often reads "show failed transactions ..." as a count because
    the question mentions a status. If the wording asks to see the records
    themselves and has no aggregation cue, treat the intent as a document
    retrieval. The adjustment is recorded in ``assumptions`` so the UI and
    audit trail show it. Returns the list of applied hints.
    """
    if intent.expected_shape == "documents":
        return []
    if not _DOCUMENT_REQUEST.search(question) or not _TRANSACTION_NOUN.search(question):
        return []
    if _AGGREGATE_HINT.search(question):
        return []

    intent.expected_shape = "documents"
    intent.metric = {"type": "none", "field": None}
    intent.group_by = []
    # Document retrieval is hard-capped at 20 rows. Keep the intent in sync so
    # the evaluator does not flag the capped query as a limit mismatch.
    intent.limit = min(intent.limit, 20) if intent.limit > 0 else 20
    hint = (
        "Treated as a document retrieval because the question asks to show, find, "
        "or list transactions/records."
    )
    intent.assumptions.append(hint)
    return [hint]
