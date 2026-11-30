"""Risk assessment and HITL approval policy."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from querylens.config import ApprovalPolicy, Dialect
from querylens.es.schema import SemanticModel
from querylens.query.intent import IntentSpec

_PII_TOKENS = ("msisdn", "phone", "email", "account", "iban", "card")


@dataclass
class RiskAssessment:
    level: str  # low | medium | high
    reasons: list[str] = field(default_factory=list)
    pii_fields: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "level": self.level,
            "reasons": self.reasons,
            "pii_fields": self.pii_fields,
        }


def assess_risk(
    intent: IntentSpec,
    query_text: str,
    *,
    dialect: Dialect,
    model: SemanticModel,
) -> RiskAssessment:
    high: list[str] = []
    medium: list[str] = []

    days = intent.time_range_days()
    if days is None:
        high.append("time range could not be resolved")
    elif days > 15:
        high.append(f"time range is {days:.1f} days (> 15 days)")
    elif days > 7:
        medium.append(f"time range is {days:.1f} days (7-15 days)")
    elif days > 1:
        medium.append(f"time range is {days:.1f} days")

    lowered = query_text.lower()
    if re.search(r'"script(_score|_fields)?"\s*:', lowered):
        high.append("script usage")
    if re.search(r'"(regexp|runtime_mappings)"\s*:', lowered):
        high.append("regexp/runtime mapping usage")
    if re.search(r'"(wildcard)"\s*:\s*\{\s*"[^"]+"\s*:\s*"\*', lowered):
        high.append("leading wildcard")
    if dialect is Dialect.ESQL and re.search(r"like\s+\"\*", lowered):
        high.append("leading wildcard LIKE")

    for match in re.finditer(r'"size"\s*:\s*(\d+)', lowered):
        try:
            if int(match.group(1)) > 100:
                medium.append(f"terms/aggregation size {match.group(1)}")
        except ValueError:
            pass

    if intent.expected_shape == "documents":
        size_match = re.search(r'"size"\s*:\s*(\d+)', lowered)
        if not size_match:
            medium.append("document retrieval without an explicit size cap")
        elif int(size_match.group(1)) > 20:
            high.append(f"document retrieval size {size_match.group(1)} (> 20)")

    if re.search(
        r'"terms"\s*:\s*\{[^}]*"field"\s*:\s*"[^"]*'
        r'(transaction_id|msisdn|phone|email|account|iban|card)',
        lowered,
    ):
        medium.append("terms aggregation on a high-cardinality field")

    pii_fields: list[str] = []
    for field_name in model.all_fields:
        if any(token in field_name.lower() for token in _PII_TOKENS):
            if field_name in query_text or field_name.replace(".keyword", "") in query_text:
                pii_fields.append(field_name)
    if pii_fields:
        if intent.expected_shape == "documents":
            high.append("PII fields returned in documents")
        else:
            medium.append("PII fields referenced in query")

    if high:
        level = "high"
    elif medium:
        level = "medium"
    else:
        level = "low"

    return RiskAssessment(level=level, reasons=high + medium, pii_fields=sorted(set(pii_fields)))


def requires_approval(
    policy: ApprovalPolicy,
    risk: RiskAssessment,
    *,
    environment: str = "production",
    allow_production_auto_execute: bool = False,
) -> bool:
    """Decide whether a human must approve before execution.

    Production is pinned to approval unless the operator explicitly opts in to
    production auto-execution. This is the safeguard that lets the same
    pipeline run safely in production while v4 remains HITL-first.
    """
    if environment.lower() == "production" and not allow_production_auto_execute:
        return True
    if policy is ApprovalPolicy.ALWAYS:
        return True
    if policy is ApprovalPolicy.RISKY_ONLY:
        return risk.level != "low"
    return False
