"""LLM Evaluator (verifier) for generated queries.

The Evaluator keeps the original correctness/coverage checks and adds explicit
data-granularity, query-cost, timeframe, and resolvability checks. Deterministic
checks run before the LLM verdict so the UI cannot show contradictory signals.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from querylens.config import Dialect
from querylens.es.schema import SemanticModel
from querylens.llm.base import LLMError, LLMProvider
from querylens.query.intent import IntentSpec
from querylens.query.prompts import EVALUATOR_SCHEMA, build_evaluator_prompt
from querylens.query.validators import check_intent_coverage

# Default guardrails. These are module constants for now; they can move to
# AppConfig when operators need per-connection thresholds.
MAX_TIMEFRAME_DAYS = 15.0
GRANULAR_WINDOW_DAYS = 7.0
MAX_DOCUMENT_ROWS = 20
MAX_TERMS_SIZE = 100
MAX_BUCKETS = 1000

_HIGH_CARDINALITY_TOKENS = (
    "transaction_id",
    "mfs_transaction_id",
    "msisdn",
    "phone",
    "email",
    "bank_account",
    "account_number",
    "iban",
    "card_number",
    "customer_id",
    "user_id",
)


@dataclass
class EvaluatorIssue:
    category: str
    severity: str
    evidence_question: str
    evidence_query_path: str
    fix: str
    source: str = "llm"

    def to_dict(self) -> dict:
        return {
            "category": self.category,
            "severity": self.severity,
            "evidence_question": self.evidence_question,
            "evidence_query_path": self.evidence_query_path,
            "fix": self.fix,
            "source": self.source,
        }


@dataclass
class EvaluatorReport:
    verdict: str
    confidence: float
    issues: list[EvaluatorIssue] = field(default_factory=list)
    clarification_needed: str | None = None
    error: str | None = None

    @property
    def blockers(self) -> list[EvaluatorIssue]:
        return [i for i in self.issues if i.severity == "blocker"]

    @property
    def warnings(self) -> list[EvaluatorIssue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def passed(self) -> bool:
        return self.verdict == "pass" and not self.blockers

    def feedback_text(self) -> str:
        lines = []
        for issue in self.issues:
            lines.append(
                f"- {issue.category} ({issue.severity}): {issue.fix} "
                f"[question evidence: {issue.evidence_question}; "
                f"query path: {issue.evidence_query_path}]"
            )
        if self.clarification_needed:
            lines.append(f"- clarification needed: {self.clarification_needed}")
        return "\n".join(lines) if lines else "No actionable issues."

    def to_dict(self) -> dict:
        return {
            "verdict": self.verdict,
            "confidence": self.confidence,
            "issues": [i.to_dict() for i in self.issues],
            "clarification_needed": self.clarification_needed,
            "error": self.error,
            "blocker_count": len(self.blockers),
            "warning_count": len(self.warnings),
        }


# ── deterministic cost / timeframe checks ────────────────────────────────────

def _issue(
    category: str,
    severity: str,
    message: str,
    path: str,
    *,
    evidence: str = "resolved query",
) -> EvaluatorIssue:
    return EvaluatorIssue(
        category=category,
        severity=severity,
        evidence_question=evidence,
        evidence_query_path=path,
        fix=message,
        source="deterministic",
    )


def _dsl_ranges(node, path: str = "query") -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "range" and isinstance(value, dict):
                for field_name, spec in value.items():
                    if isinstance(spec, dict) and any(
                        bound in spec for bound in ("gte", "gt", "lte", "lt")
                    ):
                        found.append((field_name, f"{path}.range.{field_name}"))
            found.extend(_dsl_ranges(value, f"{path}.{key}"))
    elif isinstance(node, list):
        for index, item in enumerate(node):
            found.extend(_dsl_ranges(item, f"{path}[{index}]"))
    return found


def _iter_aggs(node, path: str = "query"):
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


def _parse_interval_seconds(raw: object) -> float | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    match = re.fullmatch(r"(\d+)\s*([A-Za-z]+)", text)
    if not match:
        return None
    value = int(match.group(1))
    unit_raw = match.group(2)
    unit = unit_raw.lower()
    if unit_raw == "M":
        unit = "month"
    factors = {
        "s": 1,
        "sec": 1,
        "secs": 1,
        "second": 1,
        "seconds": 1,
        "m": 60,
        "min": 60,
        "mins": 60,
        "minute": 60,
        "minutes": 60,
        "h": 3600,
        "hr": 3600,
        "hrs": 3600,
        "hour": 3600,
        "hours": 3600,
        "d": 86400,
        "day": 86400,
        "days": 86400,
        "w": 604800,
        "week": 604800,
        "weeks": 604800,
        "month": 2592000,
        "months": 2592000,
        "q": 7776000,
        "quarter": 7776000,
        "quarters": 7776000,
        "y": 31536000,
        "year": 31536000,
        "years": 31536000,
    }
    factor = factors.get(unit)
    if factor is None:
        return None
    return float(value * factor)


def _high_cardinality(field_name: str) -> bool:
    lowered = field_name.lower()
    if lowered.endswith(".keyword"):
        lowered = lowered[:-8]
    return any(token in lowered for token in _HIGH_CARDINALITY_TOKENS)


def _dsl_cost_issues(
    body: dict,
    *,
    intent: IntentSpec,
    model: SemanticModel | None,
    days: float | None,
) -> list[EvaluatorIssue]:
    issues: list[EvaluatorIssue] = []

    if intent.expected_shape == "documents":
        size = body.get("size")
        if isinstance(size, int) and not isinstance(size, bool) and size > MAX_DOCUMENT_ROWS:
            issues.append(
                _issue(
                    "excessive_granularity",
                    "blocker",
                    f"Document retrieval requests {size} rows; cap it at "
                    f"{MAX_DOCUMENT_ROWS}.",
                    "query.size",
                )
            )
        if days is not None and GRANULAR_WINDOW_DAYS <= days <= MAX_TIMEFRAME_DAYS:
            issues.append(
                _issue(
                    "excessive_granularity",
                    "warning",
                    f"Document retrieval over {days:.1f} days is very granular; "
                    "narrow the window or request an aggregation instead.",
                    "query.size",
                )
            )

    for path, spec in _iter_aggs(body):
        terms = spec.get("terms")
        if isinstance(terms, dict):
            size = terms.get("size")
            if isinstance(size, int) and size > MAX_TERMS_SIZE:
                issues.append(
                    _issue(
                        "heavy_query",
                        "warning",
                        f"Terms aggregation size {size} is large; keep it at or "
                        f"below {MAX_TERMS_SIZE}.",
                        f"{path}.terms.size",
                    )
                )
            field_name = str(terms.get("field") or "")
            if field_name and _high_cardinality(field_name):
                issues.append(
                    _issue(
                        "heavy_query",
                        "warning",
                        f"Terms aggregation on high-cardinality field '{field_name}' "
                        "can create a very large bucket set.",
                        f"{path}.terms.field",
                    )
                )

        histogram = spec.get("date_histogram")
        if isinstance(histogram, dict) and days is not None:
            interval = (
                histogram.get("fixed_interval")
                or histogram.get("interval")
                or histogram.get("calendar_interval")
            )
            seconds = _parse_interval_seconds(interval)
            if seconds:
                bucket_count = days * 86400 / seconds
                if bucket_count > MAX_BUCKETS:
                    issues.append(
                        _issue(
                            "heavy_query",
                            "warning",
                            f"About {bucket_count:.0f} time buckets for this range; "
                            f"keep it below {MAX_BUCKETS}.",
                            f"{path}.date_histogram",
                        )
                    )
                if (
                    GRANULAR_WINDOW_DAYS <= days <= MAX_TIMEFRAME_DAYS
                    and seconds < 86400
                ):
                    issues.append(
                        _issue(
                            "excessive_granularity",
                            "warning",
                            f"Sub-day buckets over {days:.1f} days are very granular; "
                            "use a coarser bucket or a narrower window.",
                            f"{path}.date_histogram",
                        )
                    )

    lowered = json.dumps(body, default=str).lower()
    if re.search(r'"(regexp|wildcard)"\s*:\s*\{\s*"[^"]+"\s*:\s*"\*', lowered):
        issues.append(
            _issue(
                "heavy_query",
                "warning",
                "Leading wildcard/regexp matching can be cluster-heavy.",
                "query",
            )
        )
    return issues


def _esql_cost_issues(
    text: str,
    *,
    intent: IntentSpec,
    days: float | None,
) -> list[EvaluatorIssue]:
    issues: list[EvaluatorIssue] = []

    if intent.expected_shape == "documents":
        limit_match = re.search(r"\|\s*LIMIT\s+(\d+)\b", text, re.IGNORECASE)
        if limit_match:
            limit = int(limit_match.group(1))
            if limit > MAX_DOCUMENT_ROWS:
                issues.append(
                    _issue(
                        "excessive_granularity",
                        "blocker",
                        f"Document retrieval uses LIMIT {limit}; cap it at "
                        f"{MAX_DOCUMENT_ROWS}.",
                        "query.LIMIT",
                    )
                )
        if days is not None and GRANULAR_WINDOW_DAYS <= days <= MAX_TIMEFRAME_DAYS:
            issues.append(
                _issue(
                    "excessive_granularity",
                    "warning",
                    f"Document retrieval over {days:.1f} days is very granular; "
                    "narrow the window or request an aggregation instead.",
                    "query.LIMIT",
                )
            )

    for match in re.finditer(
        r"BUCKET\s*\(\s*[^,]+,\s*([^)]+)\)", text, re.IGNORECASE
    ):
        seconds = _parse_interval_seconds(match.group(1).strip().strip('"'))
        if seconds and days is not None:
            bucket_count = days * 86400 / seconds
            if bucket_count > MAX_BUCKETS:
                issues.append(
                    _issue(
                        "heavy_query",
                        "warning",
                        f"About {bucket_count:.0f} time buckets for this range; "
                        f"keep it below {MAX_BUCKETS}.",
                        "query.BUCKET",
                    )
                )
            if GRANULAR_WINDOW_DAYS <= days <= MAX_TIMEFRAME_DAYS and seconds < 86400:
                issues.append(
                    _issue(
                        "excessive_granularity",
                        "warning",
                        f"Sub-day buckets over {days:.1f} days are very granular; "
                        "use a coarser bucket or a narrower window.",
                        "query.BUCKET",
                    )
                )

    by_match = re.search(r"\bSTATS\b[^|]*\bBY\b([^|]+)", text, re.IGNORECASE)
    if by_match:
        for raw_field in by_match.group(1).split(","):
            field_name = raw_field.strip().split("=", 1)[-1].strip()
            field_name = re.sub(r"\s*\(.*", "", field_name).strip()
            if field_name and _high_cardinality(field_name):
                issues.append(
                    _issue(
                        "heavy_query",
                        "warning",
                        f"Grouping by high-cardinality field '{field_name}' can create "
                        "a very large bucket set.",
                        "query.STATS BY",
                    )
                )

    if re.search(r"LIKE\s+\"\*", text, re.IGNORECASE):
        issues.append(
            _issue(
                "heavy_query",
                "warning",
                "Leading wildcard LIKE can be cluster-heavy.",
                "query.WHERE",
            )
        )
    return issues


def _has_time_bound(
    query_text: str,
    *,
    dialect: Dialect,
    model: SemanticModel | None,
) -> bool:
    if dialect is Dialect.ESQL:
        if model is None:
            return bool(re.search(r"\b(?:>=|>|<=|<)\s*\"?\d{4}-", query_text))
        return model.time_field in query_text
    try:
        body = json.loads(query_text) if isinstance(query_text, str) else query_text
    except json.JSONDecodeError:
        return False
    if not isinstance(body, dict):
        return False
    ranges = _dsl_ranges(body)
    if model is None:
        return bool(ranges)
    return any(field == model.time_field for field, _ in ranges)


def deterministic_evaluator_checks(
    intent: IntentSpec,
    query_text: str,
    *,
    dialect: Dialect,
    model: SemanticModel | None = None,
) -> list[EvaluatorIssue]:
    """Run cheap cost/granularity/timeframe checks before the LLM verdict."""
    days = intent.time_range_days()
    issues: list[EvaluatorIssue] = []

    has_time = _has_time_bound(query_text, dialect=dialect, model=model)
    if not has_time:
        issues.append(
            _issue(
                "timeframe_missing",
                "blocker",
                "The query has no bounded time range on the primary time field.",
                "query.time_range",
                evidence="every question must be scoped to a resolved time range",
            )
        )
    elif days is not None and days > MAX_TIMEFRAME_DAYS:
        issues.append(
            _issue(
                "timeframe_too_wide",
                "warning",
                f"The resolved range is {days:.1f} days, beyond the "
                f"{MAX_TIMEFRAME_DAYS:.0f}-day guardrail; narrow it or confirm the "
                "wide scan.",
                "intent.time_range",
                evidence=f"resolved range is {days:.1f} days",
            )
        )

    if dialect is Dialect.ESQL:
        issues.extend(_esql_cost_issues(query_text, intent=intent, days=days))
    else:
        try:
            body = json.loads(query_text) if isinstance(query_text, str) else query_text
        except json.JSONDecodeError:
            body = None
        if isinstance(body, dict):
            issues.extend(
                _dsl_cost_issues(body, intent=intent, model=model, days=days)
            )

    return issues


# ── LLM evaluator ────────────────────────────────────────────────────────────

def _dedupe_key(issue: EvaluatorIssue) -> tuple[str, str, str]:
    return (
        issue.category.lower(),
        issue.evidence_query_path.lower(),
        issue.fix.lower(),
    )


def _drop_hallucinated_issue(
    issue: EvaluatorIssue,
    *,
    intent: IntentSpec,
    query_text: str,
    dialect: Dialect,
    model: SemanticModel | None,
    coverage_ok: bool,
) -> bool:
    """Return True when a deterministic cross-check contradicts the LLM issue."""
    days = intent.time_range_days()
    if issue.category == "missing_filter" and coverage_ok:
        return True
    if issue.category == "timeframe_too_wide" and days is not None and days <= MAX_TIMEFRAME_DAYS:
        return True
    if issue.category == "timeframe_missing" and _has_time_bound(
        query_text, dialect=dialect, model=model
    ):
        return True
    return False


def run_evaluator(
    provider: LLMProvider,
    question: str,
    intent: IntentSpec,
    query_text: str,
    *,
    dialect: Dialect,
    domain: str,
    mapping: str,
    model: SemanticModel | None = None,
) -> EvaluatorReport:
    deterministic = deterministic_evaluator_checks(
        intent, query_text, dialect=dialect, model=model
    )

    prompt = build_evaluator_prompt(
        question,
        intent,
        query_text,
        dialect=dialect,
        domain=domain,
        mapping=mapping,
    )
    try:
        data = provider.generate_json(prompt, EVALUATOR_SCHEMA, temperature=0.0)
    except LLMError as exc:
        # Fail open on infrastructure errors: deterministic validators still gate
        # execution, and the UI surfaces that evaluation was unavailable.
        return EvaluatorReport(
            verdict="pass" if not any(i.severity == "blocker" for i in deterministic) else "revise",
            confidence=0.0,
            issues=deterministic,
            error=f"Evaluator unavailable: {exc}",
        )

    coverage = check_intent_coverage(intent, query_text, dialect, model)

    issues: list[EvaluatorIssue] = list(deterministic)
    seen = {_dedupe_key(issue) for issue in issues}

    for raw in data.get("issues") or []:
        if not isinstance(raw, dict):
            continue
        evidence_question = str(raw.get("evidence_question") or "").strip()
        evidence_query_path = str(raw.get("evidence_query_path") or "").strip()
        # Evidence rule: drop unsubstantiated issues.
        if not evidence_question or not evidence_query_path:
            continue
        category = str(raw.get("category") or "other")
        severity = str(raw.get("severity") or "warning").lower()
        if severity not in {"blocker", "warning"}:
            severity = "warning"
        issue = EvaluatorIssue(
            category=category,
            severity=severity,
            evidence_question=evidence_question,
            evidence_query_path=evidence_query_path,
            fix=str(raw.get("fix") or ""),
            source="llm",
        )
        if _drop_hallucinated_issue(
            issue,
            intent=intent,
            query_text=query_text,
            dialect=dialect,
            model=model,
            coverage_ok=coverage.ok,
        ):
            continue
        key = _dedupe_key(issue)
        if key in seen:
            continue
        seen.add(key)
        issues.append(issue)

    try:
        confidence = float(data.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = min(max(confidence, 0.0), 1.0)

    verdict = str(data.get("verdict") or "pass").lower()
    if verdict not in {"pass", "revise"}:
        verdict = "pass"
    if any(i.severity == "blocker" for i in issues):
        verdict = "revise"
    elif verdict == "revise":
        # Nothing actionable survived the evidence/corroboration filter.
        verdict = "pass"

    clarification = data.get("clarification_needed")
    return EvaluatorReport(
        verdict=verdict,
        confidence=confidence,
        issues=issues,
        clarification_needed=str(clarification) if clarification else None,
    )
