"""Deterministic validators — cheap checks that run before the LLM evaluator."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field

from querylens.config import Dialect
from querylens.es.schema import SemanticModel
from querylens.query.intent import IntentSpec


@dataclass
class ValidationIssue:
    severity: str  # "blocker" | "warning"
    category: str
    message: str
    path: str = ""


@dataclass
class ValidationResult:
    issues: list[ValidationIssue] = field(default_factory=list)

    @property
    def blockers(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "blocker"]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def ok(self) -> bool:
        return not self.blockers

    def summary(self) -> str:
        if not self.issues:
            return "All deterministic checks passed."
        return "\n".join(
            f"[{i.severity}] {i.category}: {i.message}"
            + (f" ({i.path})" if i.path else "")
            for i in self.issues
        )


_DSL_FIELD_CONTAINERS = {
    "term",
    "terms",
    "range",
    "exists",
    "wildcard",
    "prefix",
    "match",
    "match_phrase",
    "match_phrase_prefix",
    "regexp",
    "fuzzy",
    "terms_set",
}

_DSL_NON_FIELD_KEYS = {
    "boost",
    "format",
    "time_zone",
    "relation",
    "value",
    "minimum_should_match",
    "analyzer",
    "flags",
    "case_insensitive",
    "rewrite",
    "max_expansions",
    "fuzziness",
    "prefix_length",
}

_SCRIPT_KEYS = {"script", "script_score", "runtime_mappings", "script_fields"}
_FORBIDDEN_ESQL = re.compile(
    r"\b(DELETE|UPDATE|INSERT|DROP|ALTER|CREATE)\b", re.IGNORECASE
)

# Common SQL habits that Elasticsearch rejects with a 400. Catching them here
# turns a failed execution into a regeneration with actionable feedback.
_ESQL_SQLISMS = (
    (
        re.compile(r"\bSELECT\b", re.IGNORECASE),
        "ES|QL has no SELECT clause; start with FROM.",
    ),
    (
        re.compile(r"\bGROUP\s+BY\b", re.IGNORECASE),
        "Use STATS ... BY ... instead of GROUP BY.",
    ),
    (
        re.compile(r"\bORDER\s+BY\b", re.IGNORECASE),
        "Use SORT ... instead of ORDER BY.",
    ),
    (
        re.compile(r"\bHAVING\b", re.IGNORECASE),
        "ES|QL has no HAVING; filter after STATS with a WHERE clause.",
    ),
    (
        re.compile(r"(?<!LOOKUP\s)\bJOIN\b", re.IGNORECASE),
        "SQL-style JOIN is not supported; only LOOKUP JOIN in recent versions.",
    ),
    (
        re.compile(r"'[^']*'"),
        "Use double quotes for ES|QL string literals, not single quotes.",
    ),
    (
        re.compile(r"\bCOUNT\s*\(\s*DISTINCT\b", re.IGNORECASE),
        "Use COUNT_DISTINCT(field) instead of COUNT(DISTINCT field).",
    ),
    (
        re.compile(r"\bSTATS\b[^|]*\bAS\b", re.IGNORECASE),
        "Use 'name = expression' in STATS, not 'expression AS name'.",
    ),
)

# Keys that belong to a complete /_search body (as opposed to a bare query
# clause). Used by coerce_dsl_body() to disambiguate model output.
_DSL_BODY_KEYS = {
    "query",
    "aggs",
    "aggregations",
    "size",
    "from",
    "sort",
    "_source",
    "track_total_hits",
    "fields",
    "highlight",
    "collapse",
    "min_score",
    "post_filter",
    "search_after",
    "timeout",
    "terminate_after",
    "version",
    "seq_no_primary_term",
    "explain",
    "stored_fields",
    "docvalue_fields",
    "script_fields",
    "runtime_mappings",
    "pit",
    "knn",
    "rank",
    "indices_boost",
    "stats",
    "suggest",
}

_DSL_CLAUSE_KEYS = {
    "bool",
    "term",
    "terms",
    "range",
    "exists",
    "wildcard",
    "prefix",
    "match",
    "match_phrase",
    "match_phrase_prefix",
    "regexp",
    "fuzzy",
    "terms_set",
    "ids",
    "nested",
    "constant_score",
    "dis_max",
    "function_score",
    "query_string",
    "simple_query_string",
    "multi_match",
    "match_all",
    "match_none",
    "geo_distance",
    "geo_bounding_box",
    "geo_shape",
}


def _looks_like_body(node) -> bool:
    if not isinstance(node, dict):
        return False
    if "search_body" in node:
        return False
    if set(node) & (_DSL_BODY_KEYS - {"query"}):
        return True
    return isinstance(node.get("query"), (dict, str))


def _looks_like_clause(node) -> bool:
    return isinstance(node, dict) and bool(_DSL_CLAUSE_KEYS & set(node))


def _clean_body(body: dict) -> dict:
    """Drop wrapper-only keys (for example "notes") from a search body."""
    return {key: value for key, value in body.items() if key in _DSL_BODY_KEYS}


def coerce_dsl_body(payload: dict | str | None) -> dict | None:
    """Normalize model output into a complete Elasticsearch search body.

    Models have been observed returning four different shapes for the same
    contract:

    1. ``{"search_body": {...}, "notes": "..."}`` — the current contract.
    2. ``{"query": {...body...}, "notes": "..."}`` — the legacy wrapper.
    3. ``{"query": {"bool": ...}, "notes": "..."}`` — a wrapper around a bare
       clause (the original v4 bug).
    4. ``{"bool": ...}`` — a bare clause with no wrapper at all.

    This function accepts all four and returns a body that validate_dsl() can
    check. It returns ``None`` when the payload cannot be interpreted.
    """
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError:
            return None
    if not isinstance(payload, dict):
        return None

    if "search_body" in payload:
        body = payload["search_body"]
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except json.JSONDecodeError:
                return None
        return _clean_body(body) if isinstance(body, dict) else None

    # A key outside the search-body vocabulary (usually "notes") means the
    # payload is a wrapper, not a body that happens to contain "query".
    if "query" in payload and set(payload) - _DSL_BODY_KEYS:
        inner = payload["query"]
        if isinstance(inner, str):
            try:
                inner = json.loads(inner)
            except json.JSONDecodeError:
                return None
        if not isinstance(inner, dict):
            return None
        if _looks_like_body(inner):
            return _clean_body(inner)
        if _looks_like_clause(inner):
            # Keep any body-level options the model placed beside the clause
            # (for example "size": 0) instead of silently dropping them.
            body = {"query": inner}
            for key in _DSL_BODY_KEYS - {"query"}:
                if key in payload:
                    body[key] = payload[key]
            return body
        return None

    if _looks_like_body(payload):
        body = _clean_body(payload)
        if isinstance(body.get("query"), str):
            try:
                body["query"] = json.loads(body["query"])
            except json.JSONDecodeError:
                return None
        return body

    if _looks_like_clause(payload):
        return {"query": payload}

    return None


def repair_dsl_body(body: dict) -> tuple[dict, list[str]]:
    """Apply safe, unambiguous structural repairs to a search body.

    The most common model mistake observed in live testing is placing
    ``track_total_hits`` inside a ``terms`` aggregation. It is a top-level
    search-body parameter, so moving it up preserves the intended behaviour and
    prevents a guaranteed Elasticsearch 400.
    """
    if not isinstance(body, dict):
        return body, []

    cleaned = copy.deepcopy(body)
    repairs: list[str] = []
    moved: list[object] = []

    def strip(node, path: str) -> None:
        if isinstance(node, dict):
            for key in list(node):
                value = node[key]
                current = f"{path}.{key}" if path else key
                if key == "track_total_hits" and path:
                    moved.append(value)
                    del node[key]
                    repairs.append(
                        f"moved track_total_hits from {current} to top level"
                    )
                else:
                    strip(value, current)
        elif isinstance(node, list):
            for index, item in enumerate(node):
                strip(item, f"{path}[{index}]")

    strip(cleaned, "")
    if moved and "track_total_hits" not in cleaned:
        value = moved[0]
        if isinstance(value, bool) or (
            isinstance(value, int) and not isinstance(value, bool) and value >= 0
        ):
            cleaned["track_total_hits"] = value
        else:
            cleaned["track_total_hits"] = True
    return cleaned, repairs


_ESQL_SINGLE_EQ = re.compile(r"(?<![<>=!~])=(?![=~])")


def _split_esql_commands(query: str) -> list[str]:
    """Split an ES|QL query on pipes outside double quotes and backticks."""
    parts: list[str] = []
    current: list[str] = []
    in_double = False
    in_backtick = False
    index = 0
    while index < len(query):
        char = query[index]
        if in_double and char == "\\" and index + 1 < len(query):
            current.append(char)
            current.append(query[index + 1])
            index += 2
            continue
        if char == '"' and not in_backtick:
            in_double = not in_double
        elif char == "`" and not in_double:
            in_backtick = not in_backtick
        elif char == "|" and not in_double and not in_backtick:
            parts.append("".join(current))
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    parts.append("".join(current))
    return parts


def _repair_where_equality(query: str) -> tuple[str, list[str]]:
    """Rewrite a lone ``=`` used for equality in WHERE into ``==``.

    ES|QL uses ``==`` for comparison; a single ``=`` is only valid for aliases
    in STATS/EVAL. Comparison operators (``>=``, ``<=``, ``!=``, ``==``) and
    quoted text are left untouched.
    """
    if not isinstance(query, str) or "=" not in query:
        return query, []
    repairs: list[str] = []
    changed = False
    commands = _split_esql_commands(query)
    for position, command in enumerate(commands):
        head = command.strip().split(None, 1)
        if not head or head[0].upper() != "WHERE":
            continue
        out: list[str] = []
        in_double = False
        in_backtick = False
        index = 0
        while index < len(command):
            char = command[index]
            if in_double and char == "\\" and index + 1 < len(command):
                out.append(char)
                out.append(command[index + 1])
                index += 2
                continue
            if char == '"' and not in_backtick:
                in_double = not in_double
            elif char == "`" and not in_double:
                in_backtick = not in_backtick
            elif (
                char == "="
                and not in_double
                and not in_backtick
                and _ESQL_SINGLE_EQ.match(command, index)
            ):
                out.append("==")
                repairs.append("converted single '=' to '==' in WHERE clause")
                changed = True
                index += 1
                continue
            out.append(char)
            index += 1
        commands[position] = "".join(out)
    return ("|".join(commands) if changed else query), repairs


def repair_esql(query: str) -> tuple[str, list[str]]:
    """Repair simple ES|QL syntax issues before validation.

    Converts single-quoted literals to double quotes and single ``=`` equality
    in WHERE clauses to ``==``. Repairs are conservative: quoted text,
    backtick-quoted identifiers, comparison operators, and STATS/EVAL aliases
    are left for the validator.
    """
    if not isinstance(query, str) or ("'" not in query and "=" not in query):
        return query, []

    out: list[str] = []
    repairs: list[str] = []
    in_double = False
    index = 0
    while index < len(query):
        char = query[index]
        if in_double and char == "\\" and index + 1 < len(query):
            out.append(char)
            out.append(query[index + 1])
            index += 2
            continue
        if char == '"':
            in_double = not in_double
            out.append(char)
            index += 1
            continue
        if char == "'" and not in_double:
            end = query.find("'", index + 1)
            if end != -1:
                inner = query[index + 1 : end]
                if '"' not in inner and "\\" not in inner:
                    out.append('"' + inner + '"')
                    repairs.append(
                        f"converted single-quoted literal {inner!r} to double quotes"
                    )
                    index = end + 1
                    continue
        out.append(char)
        index += 1
    repaired = "".join(out)
    equality_repaired, equality_repairs = _repair_where_equality(repaired)
    return equality_repaired, repairs + equality_repairs


def cap_document_size(body: dict, max_size: int = 20) -> tuple[dict, list[str]]:
    """Bound a DSL document retrieval body to ``max_size`` hits."""
    if not isinstance(body, dict):
        return body, []
    size = body.get("size")
    if (
        isinstance(size, int)
        and not isinstance(size, bool)
        and size > max_size
    ):
        cleaned = copy.deepcopy(body)
        cleaned["size"] = max_size
        return cleaned, [f"capped document size from {size} to {max_size}"]
    return body, []


def cap_esql_limit(query: str, max_limit: int = 20) -> tuple[str, list[str]]:
    """Bound a document-retrieval ES|QL query to ``max_limit`` rows."""
    if not isinstance(query, str):
        return query, []
    repairs: list[str] = []

    def replace(match: re.Match) -> str:
        value = int(match.group(1))
        if value <= max_limit:
            return match.group(0)
        repairs.append(f"capped ES|QL LIMIT from {value} to {max_limit}")
        return match.group(0).replace(match.group(1), str(max_limit), 1)

    capped = re.sub(r"\|\s*LIMIT\s+(\d+)\b", replace, query, flags=re.IGNORECASE)
    return capped, repairs


def _check_field(
    name: str,
    model: SemanticModel,
    issues: list[ValidationIssue],
    path: str,
) -> None:
    if not name or name.startswith("_"):
        return
    if not model.field_exists(name):
        issues.append(
            ValidationIssue(
                "blocker",
                "wrong_field",
                f"Field '{name}' does not exist in the current mapping.",
                path,
            )
        )
        return
    if (
        name in model.text_fields
        and not name.endswith(".keyword")
        and model.field_exists(f"{name}.keyword")
    ):
        issues.append(
            ValidationIssue(
                "warning",
                "keyword_usage",
                f"Use '{name}.keyword' for exact matches, filters, and aggregations.",
                path,
            )
        )


def _walk_dsl(
    node,
    *,
    model: SemanticModel,
    issues: list[ValidationIssue],
    path: str = "query",
) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            current = f"{path}.{key}"
            if key in _SCRIPT_KEYS:
                issues.append(
                    ValidationIssue(
                        "blocker",
                        "unsafe",
                        f"'{key}' is not allowed by default (read-only, bounded queries only).",
                        current,
                    )
                )
            if key == "track_total_hits" and path != "query":
                issues.append(
                    ValidationIssue(
                        "blocker",
                        "invalid_syntax",
                        "'track_total_hits' is only valid at the top level of the search body, "
                        "not inside a query clause or aggregation.",
                        current,
                    )
                )
            if key == "field" and isinstance(value, str):
                _check_field(value, model, issues, current)
            # Two shapes share these keys:
            #   query form:   {"term": {"flag.keyword": "Fail"}}
            #   aggregation:  {"terms": {"field": "flag.keyword", "size": 10}}
            # Only the query form has field names as keys.
            if (
                key in _DSL_FIELD_CONTAINERS
                and isinstance(value, dict)
                and "field" not in value
            ):
                for field_name, spec in value.items():
                    if field_name in _DSL_NON_FIELD_KEYS:
                        continue
                    _check_field(field_name, model, issues, f"{current}.{field_name}")
                    _walk_dsl(spec, model=model, issues=issues, path=f"{current}.{field_name}")
            else:
                _walk_dsl(value, model=model, issues=issues, path=current)
    elif isinstance(node, list):
        for index, item in enumerate(node):
            _walk_dsl(item, model=model, issues=issues, path=f"{path}[{index}]")


def _collect_ranges(node, path: str = "query") -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "range" and isinstance(value, dict):
                for field_name, spec in value.items():
                    if isinstance(spec, dict) and (
                        "gte" in spec or "gt" in spec or "lte" in spec or "lt" in spec
                    ):
                        found.append((field_name, f"{path}.range.{field_name}"))
            found.extend(_collect_ranges(value, f"{path}.{key}"))
    elif isinstance(node, list):
        for index, item in enumerate(node):
            found.extend(_collect_ranges(item, f"{path}[{index}]"))
    return found


def _terms_sizes(node, path: str = "query") -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "terms" and isinstance(value, dict) and isinstance(value.get("size"), int):
                found.append((value["size"], f"{path}.terms"))
            found.extend(_terms_sizes(value, f"{path}.{key}"))
    elif isinstance(node, list):
        for index, item in enumerate(node):
            found.extend(_terms_sizes(item, f"{path}[{index}]"))
    return found


def _iter_aggs(node, path: str = "query"):
    """Yield ``(path, aggregation_spec)`` for every named aggregation."""
    if not isinstance(node, dict):
        return
    for container_key in ("aggs", "aggregations"):
        container = node.get(container_key)
        if not isinstance(container, dict):
            continue
        for name, spec in container.items():
            if not isinstance(spec, dict):
                continue
            current = f"{path}.{container_key}.{name}"
            yield current, spec
            yield from _iter_aggs(spec, current)


def _same_field(left: str, right: str) -> bool:
    base_left = left[:-8] if left.endswith(".keyword") else left
    base_right = right[:-8] if right.endswith(".keyword") else right
    return base_left == base_right


def _check_time_series_dsl(
    query: dict, model: SemanticModel, issues: list[ValidationIssue]
) -> None:
    has_time_bucket = False
    for path, spec in _iter_aggs(query):
        if "date_histogram" in spec or "auto_date_histogram" in spec:
            has_time_bucket = True
        terms = spec.get("terms")
        if (
            isinstance(terms, dict)
            and _same_field(str(terms.get("field") or ""), model.time_field)
        ):
            order = terms.get("order")
            if isinstance(order, dict) and any(
                str(key).lower() == "_count" for key in order
            ):
                issues.append(
                    ValidationIssue(
                        "warning",
                        "time_series",
                        "Time-series buckets should stay in chronological order; this "
                        "terms aggregation orders the time field by document count.",
                        f"{path}.terms.order",
                    )
                )
    if not has_time_bucket:
        issues.append(
            ValidationIssue(
                "warning",
                "time_series",
                "Time-series questions should bucket time with a date_histogram or "
                "auto_date_histogram aggregation.",
                "query.aggs",
            )
        )


def _check_time_series_esql(
    text: str, model: SemanticModel, issues: list[ValidationIssue]
) -> None:
    if not re.search(r"\b(BUCKET|DATE_TRUNC)\s*\(", text, re.IGNORECASE):
        issues.append(
            ValidationIssue(
                "warning",
                "time_series",
                "Time-series questions should bucket time with BUCKET(field, interval) "
                "or DATE_TRUNC(unit, field).",
            )
        )
    time_aliases = {
        match.group(1)
        for match in re.finditer(
            r"(?i)\b(\w+)\s*=\s*(?:BUCKET|DATE_TRUNC)\s*\([^)]*"
            + re.escape(model.time_field),
            text,
        )
    }
    for match in re.finditer(r"\|\s*SORT\s+([^|]+)", text, re.IGNORECASE):
        # Only the primary sort key decides whether the series is chronological.
        first_key = match.group(1).split(",", 1)[0]
        mentions_time = _field_used_in_esql(model.time_field, first_key) or any(
            re.search(r"(?<![\w.])" + re.escape(alias) + r"(?![\w])", first_key)
            for alias in time_aliases
        )
        if not mentions_time:
            issues.append(
                ValidationIssue(
                    "warning",
                    "time_series",
                    "Time-series results should be sorted by time, not by the metric; "
                    "remove this SORT or sort on the time bucket.",
                )
            )


def validate_intent(intent: IntentSpec, model: SemanticModel) -> ValidationResult:
    issues: list[ValidationIssue] = []

    metric_field = intent.metric.get("field")
    if metric_field:
        _check_field(str(metric_field), model, issues, "intent.metric.field")

    for index, item in enumerate(intent.filters):
        _check_field(str(item.get("field", "")), model, issues, f"intent.filters[{index}]")

    for index, item in enumerate(intent.group_by):
        _check_field(str(item.get("field", "")), model, issues, f"intent.group_by[{index}]")

    try:
        start = str(intent.time_range["from"])
        end = str(intent.time_range["to"])
        from datetime import datetime

        parsed_start = datetime.fromisoformat(start.replace("Z", "+00:00"))
        parsed_end = datetime.fromisoformat(end.replace("Z", "+00:00"))
        if parsed_start >= parsed_end:
            issues.append(
                ValidationIssue("blocker", "time_range", "'from' must be earlier than 'to'.", "intent.time_range")
            )
    except (KeyError, ValueError):
        issues.append(
            ValidationIssue("blocker", "time_range", "Time range must contain valid ISO timestamps.", "intent.time_range")
        )

    return ValidationResult(issues)


def validate_dsl(
    query: dict | str,
    model: SemanticModel,
    *,
    expected_shape: str = "scalar",
    require_time_filter: bool = True,
) -> ValidationResult:
    issues: list[ValidationIssue] = []
    if isinstance(query, str):
        try:
            query = json.loads(query)
        except json.JSONDecodeError as exc:
            return ValidationResult(
                [ValidationIssue("blocker", "invalid_syntax", f"Invalid JSON: {exc}")]
            )
    if not isinstance(query, dict):
        return ValidationResult(
            [ValidationIssue("blocker", "invalid_syntax", "DSL query must be a JSON object.")]
        )
    if "query" not in query and "aggs" not in query and "aggregations" not in query:
        issues.append(
            ValidationIssue(
                "blocker",
                "invalid_syntax",
                "Search body must contain 'query' or 'aggs'/'aggregations'.",
            )
        )

    unknown_keys = set(query) - _DSL_BODY_KEYS
    if unknown_keys:
        issues.append(
            ValidationIssue(
                "warning",
                "unknown_key",
                "Unknown top-level search-body keys may be rejected by Elasticsearch: "
                + ", ".join(sorted(unknown_keys)),
            )
        )

    if "query" in query and not isinstance(query["query"], dict):
        issues.append(
            ValidationIssue(
                "blocker",
                "invalid_syntax",
                "Top-level 'query' must be an object (a query clause), not a string or list.",
                "query.query",
            )
        )

    has_aggs = isinstance(query.get("aggs"), dict) or isinstance(
        query.get("aggregations"), dict
    )
    if expected_shape in {"terms", "time_series"} and not has_aggs:
        issues.append(
            ValidationIssue(
                "blocker",
                "wrong_shape",
                f"Expected shape '{expected_shape}' requires an 'aggs'/'aggregations' block.",
                "query.aggs",
            )
        )

    _walk_dsl(query, model=model, issues=issues)

    if expected_shape == "time_series":
        _check_time_series_dsl(query, model, issues)

    if require_time_filter:
        ranges = _collect_ranges(query)
        if not any(field == model.time_field for field, _ in ranges):
            if ranges:
                issues.append(
                    ValidationIssue(
                        "warning",
                        "time_range",
                        f"Time filter uses {ranges[0][0]} instead of the primary time field {model.time_field}.",
                        ranges[0][1],
                    )
                )
            else:
                issues.append(
                    ValidationIssue(
                        "blocker",
                        "time_range",
                        f"Missing time range filter on {model.time_field}.",
                        "query",
                    )
                )

    size = query.get("size")
    if size is not None and (
        isinstance(size, bool) or not isinstance(size, int) or size < 0
    ):
        issues.append(
            ValidationIssue(
                "blocker",
                "invalid_syntax",
                "'size' must be a non-negative integer.",
                "query.size",
            )
        )
    elif expected_shape != "documents":
        if size is None:
            issues.append(
                ValidationIssue(
                    "warning",
                    "size",
                    "Aggregation/scalar questions should set size: 0 to avoid returning hits.",
                    "query.size",
                )
            )
        elif size > 0:
            issues.append(
                ValidationIssue(
                    "warning",
                    "size",
                    "Aggregation/scalar questions should use size: 0.",
                    "query.size",
                )
            )
    elif isinstance(size, int) and size > 20:
        issues.append(
            ValidationIssue(
                "warning",
                "size",
                "Document retrieval should return at most 20 documents.",
                "query.size",
            )
        )

    for terms_size, path in _terms_sizes(query):
        if terms_size > 100:
            issues.append(
                ValidationIssue(
                    "warning",
                    "aggregation_size",
                    f"Terms aggregation size {terms_size} is large; consider <= 100.",
                    path,
                )
            )

    return ValidationResult(issues)


def _balanced(text: str) -> bool:
    depth = 0
    in_string = False
    escaped = False
    for char in text:
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0 and not in_string


def validate_esql(
    query: str,
    model: SemanticModel,
    *,
    expected_shape: str = "scalar",
    require_time_filter: bool = True,
) -> ValidationResult:
    issues: list[ValidationIssue] = []
    if not isinstance(query, str) or not query.strip():
        return ValidationResult(
            [ValidationIssue("blocker", "invalid_syntax", "ES|QL query must be a non-empty string.")]
        )

    stripped = query.strip()
    if _FORBIDDEN_ESQL.search(stripped):
        issues.append(
            ValidationIssue(
                "blocker",
                "unsafe",
                "ES|QL query contains a write/admin command; only read queries are allowed.",
            )
        )

    if not re.match(r"^(FROM|ROW|SHOW|TS)\b", stripped, re.IGNORECASE):
        issues.append(
            ValidationIssue(
                "blocker",
                "invalid_syntax",
                "ES|QL query must start with FROM (or ROW/SHOW/TS).",
            )
        )

    for pattern, message in _ESQL_SQLISMS:
        if pattern.search(stripped):
            issues.append(
                ValidationIssue("blocker", "invalid_syntax", message)
            )

    if _repair_where_equality(stripped)[1]:
        issues.append(
            ValidationIssue(
                "blocker",
                "invalid_syntax",
                "ES|QL uses '==' for equality in WHERE; a single '=' is only valid for STATS/EVAL aliases.",
            )
        )

    from_match = re.match(r"FROM\s+([^\s|]+)", stripped, re.IGNORECASE)
    if from_match and model.index:
        source = from_match.group(1).strip('"`')
        if source != model.index and "*" not in source and "," not in source:
            issues.append(
                ValidationIssue(
                    "warning",
                    "wrong_index",
                    f"FROM source '{source}' differs from the configured index '{model.index}'.",
                )
            )

    if not _balanced(stripped):
        issues.append(
            ValidationIssue(
                "blocker",
                "invalid_syntax",
                "ES|QL query has unbalanced parentheses or quotes.",
            )
        )

    if require_time_filter and model.time_field not in stripped:
        issues.append(
            ValidationIssue(
                "blocker",
                "time_range",
                f"Missing time filter on {model.time_field}.",
            )
        )

    if expected_shape == "documents" and not re.search(r"\bLIMIT\b", stripped, re.IGNORECASE):
        issues.append(
            ValidationIssue(
                "warning",
                "limit",
                "Document retrieval should include a LIMIT clause.",
            )
        )

    if re.search(r"LIKE\s+\"\*", stripped, re.IGNORECASE):
        issues.append(
            ValidationIssue(
                "warning",
                "wildcard",
                "Leading wildcard LIKE can be expensive.",
            )
        )

    if expected_shape == "time_series":
        _check_time_series_esql(stripped, model, issues)

    return ValidationResult(issues)


def validate_query(
    query: dict | str,
    dialect: Dialect,
    model: SemanticModel,
    *,
    expected_shape: str = "scalar",
    intent: IntentSpec | None = None,
) -> ValidationResult:
    if dialect is Dialect.ESQL:
        result = validate_esql(query, model, expected_shape=expected_shape)
    else:
        result = validate_dsl(query, model, expected_shape=expected_shape)
    if intent is not None:
        result.issues.extend(
            check_intent_coverage(intent, query, dialect, model).issues
        )
    return result


def _dsl_field_names(node) -> set[str]:
    """Collect field names referenced by queries and aggregations."""
    fields: set[str] = set()
    if isinstance(node, dict):
        direct = node.get("field")
        if isinstance(direct, str):
            fields.add(direct)
        for key, value in node.items():
            if (
                key in _DSL_FIELD_CONTAINERS
                and isinstance(value, dict)
                and "field" not in value
            ):
                for field_name, spec in value.items():
                    if field_name in _DSL_NON_FIELD_KEYS:
                        continue
                    fields.add(field_name)
                    fields |= _dsl_field_names(spec)
            else:
                fields |= _dsl_field_names(value)
    elif isinstance(node, list):
        for item in node:
            fields |= _dsl_field_names(item)
    return fields


def _field_used_in_dsl(field: str, fields: set[str]) -> bool:
    base = field[:-8] if field.endswith(".keyword") else field
    for candidate in {field, base}:
        if candidate in fields:
            return True
        if any(name.startswith(candidate + ".") for name in fields):
            return True
    return False


def _field_used_in_esql(field: str, text: str) -> bool:
    base = field[:-8] if field.endswith(".keyword") else field
    for candidate in {field, base}:
        pattern = r"(?<![\w.])" + re.escape(candidate) + r"(?![\w])"
        if re.search(pattern, text, re.IGNORECASE):
            return True
    return False


def check_intent_coverage(
    intent: IntentSpec,
    query: dict | str,
    dialect: Dialect,
    model: SemanticModel | None = None,
) -> ValidationResult:
    """Check that the query applies the intent's filters, grouping, and metric.

    This is intentionally conservative: it verifies field and literal presence,
    not full semantic equivalence. It catches the common failure where a model
    drops a filter (for example ``flag = Fail``) while still producing a valid
    query.
    """
    issues: list[ValidationIssue] = []

    if dialect is Dialect.ESQL:
        text = str(query)

        def field_used(field: str) -> bool:
            return _field_used_in_esql(field, text)

        def value_used(value: object) -> bool:
            return str(value).lower() in text.lower()

    else:
        body = query
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except json.JSONDecodeError:
                return ValidationResult()
        if not isinstance(body, dict):
            return ValidationResult()
        fields = _dsl_field_names(body)
        text = json.dumps(body, default=str).lower()

        def field_used(field: str) -> bool:
            return _field_used_in_dsl(field, fields)

        def value_used(value: object) -> bool:
            return str(value).lower() in text

    for index, item in enumerate(intent.filters):
        field = str(item.get("field") or "").strip()
        if not field:
            continue
        op = str(item.get("op") or "eq").lower()
        value = item.get("value")
        path = f"intent.filters[{index}]"
        if not field_used(field):
            issues.append(
                ValidationIssue(
                    "blocker",
                    "intent_coverage",
                    f"Intent filter field '{field}' is not used in the query.",
                    path,
                )
            )
            continue
        if value is not None and op not in {"exists", "gte", "gt", "lte", "lt"}:
            candidates = value if isinstance(value, list) else [value]
            missing = [candidate for candidate in candidates if not value_used(candidate)]
            if missing:
                issues.append(
                    ValidationIssue(
                        "blocker",
                        "intent_coverage",
                        f"Intent filter '{field} {op} {missing!r}' is not applied in the query.",
                        path,
                    )
                )

    for index, item in enumerate(intent.group_by):
        field = str(item.get("field") or "").strip()
        if field and not field_used(field):
            issues.append(
                ValidationIssue(
                    "blocker",
                    "intent_coverage",
                    f"Intent grouping field '{field}' is not used in the query.",
                    f"intent.group_by[{index}]",
                )
            )

    metric_type = str(intent.metric.get("type") or "none").lower()
    metric_field = intent.metric.get("field")
    if (
        metric_type in {"sum", "avg", "min", "max", "cardinality"}
        and metric_field
        and not field_used(str(metric_field))
    ):
        issues.append(
            ValidationIssue(
                "blocker",
                "intent_coverage",
                f"Intent metric field '{metric_field}' is not used in the query.",
                "intent.metric.field",
            )
        )

    return ValidationResult(issues)
