"""Dialect selection heuristics (ES|QL vs DSL)."""

from __future__ import annotations

from querylens.config import Dialect

_ANALYTICS_TERMS = (
    "how many",
    "count",
    "number of",
    "total",
    "sum",
    "average",
    "avg",
    "mean",
    "median",
    "max",
    "min",
    "trend",
    "over time",
    "per hour",
    "per day",
    "per minute",
    "hourly",
    "daily",
    "breakdown",
    "break down",
    "group by",
    "grouped by",
    "top ",
    "distribution",
    "rate",
    "compare",
    "comparison",
    "percentage",
    "share",
)

_DOCUMENT_TERMS = (
    "show me",
    "show the",
    "list ",
    "sample",
    "documents",
    "records",
    "raw",
    "details",
    "find transaction",
    "lookup",
    "look up",
)


def choose_dialect(
    question: str,
    preference: Dialect,
    *,
    esql_available: bool,
) -> tuple[Dialect, str]:
    """Return the effective dialect and a short reason for the UI."""
    if preference is Dialect.DSL:
        return Dialect.DSL, "DSL selected manually"
    if preference is Dialect.ESQL:
        if esql_available:
            return Dialect.ESQL, "ES|QL selected manually"
        return Dialect.DSL, "ES|QL unavailable on this cluster; using DSL"

    lowered = question.lower()
    wants_analytics = any(term in lowered for term in _ANALYTICS_TERMS)
    wants_documents = any(term in lowered for term in _DOCUMENT_TERMS)

    if wants_analytics and not wants_documents and esql_available:
        return Dialect.ESQL, "analytics question -> ES|QL (Auto)"
    return Dialect.DSL, "document/support question -> DSL (Auto)"
