"""Normalize Elasticsearch results into compact, renderer-friendly summaries."""

from __future__ import annotations

from typing import Any

from querylens.config import Dialect


def _trim_bucket(bucket: Any, depth: int = 0) -> Any:
    if not isinstance(bucket, dict):
        return bucket
    out: dict[str, Any] = {
        key: bucket[key]
        for key in ("key", "key_as_string", "doc_count", "from", "to")
        if key in bucket
    }
    for key, value in bucket.items():
        if key in out:
            continue
        if isinstance(value, dict) and "doc_count" in value:
            out[key] = _trim_agg(value, depth + 1)
    return out


def _trim_agg(value: Any, depth: int = 0) -> Any:
    if depth > 2:
        return "…"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if key == "buckets" and isinstance(item, list):
                out[key] = [_trim_bucket(bucket, depth + 1) for bucket in item[:20]]
            elif isinstance(item, (dict, list)):
                out[key] = _trim_agg(item, depth + 1)
            else:
                out[key] = item
        return out
    if isinstance(value, list):
        return [_trim_agg(item, depth + 1) for item in value[:20]]
    return value


def summarize_result(raw: dict, dialect: Dialect) -> dict:
    """Return a small summary for the interpretation prompt and UI."""
    if dialect is Dialect.ESQL:
        columns = [c.get("name", "") for c in raw.get("columns", [])]
        values = raw.get("values") or []
        return {
            "dialect": "esql",
            "columns": columns,
            "row_count": len(values),
            "rows": values[:20],
        }

    hits_block = raw.get("hits") or {}
    total = hits_block.get("total")
    if isinstance(total, dict):
        total = total.get("value")
    hits = hits_block.get("hits") or []
    return {
        "dialect": "dsl",
        "took_ms": raw.get("took"),
        "timed_out": raw.get("timed_out"),
        "total_hits": total,
        "aggregations": _trim_agg(raw.get("aggregations") or {}),
        "documents": [hit.get("_source") or {} for hit in hits[:10]],
    }


def result_meta(raw: dict, dialect: Dialect) -> dict:
    if dialect is Dialect.ESQL:
        values = raw.get("values") or []
        return {"dialect": "esql", "rows": len(values), "columns": len(raw.get("columns", []))}
    hits_block = raw.get("hits") or {}
    total = hits_block.get("total")
    if isinstance(total, dict):
        total = total.get("value")
    return {
        "dialect": "dsl",
        "took_ms": raw.get("took"),
        "total_hits": total,
        "returned_hits": len(hits_block.get("hits") or []),
    }


def records_from_result(raw: dict, dialect: Dialect) -> list[dict]:
    """Flatten a result into rows for a dataframe/CSV."""
    if dialect is Dialect.ESQL:
        columns = [c.get("name", f"col_{i}") for i, c in enumerate(raw.get("columns", []))]
        rows = []
        for values in raw.get("values") or []:
            if isinstance(values, (list, tuple)):
                rows.append(dict(zip(columns, values)))
            else:
                rows.append({"value": values})
        return rows

    hits = ((raw.get("hits") or {}).get("hits") or [])
    if hits:
        return [hit.get("_source") or {} for hit in hits]

    rows = []
    for agg_name, agg_data in (raw.get("aggregations") or {}).items():
        if isinstance(agg_data, dict) and isinstance(agg_data.get("buckets"), list):
            for bucket in agg_data["buckets"]:
                if isinstance(bucket, dict):
                    row = {"aggregation": agg_name}
                    row.update(
                        {
                            key: bucket[key]
                            for key in ("key", "key_as_string", "doc_count")
                            if key in bucket
                        }
                    )
                    rows.append(row)
    return rows
