"""Entity detection and field suggestions for bounded quick lookups.

Given a pasted identifier (MFS transaction id, MSISDN, email, account number),
suggest the mapped field most likely to contain it. Detection is deterministic:
it uses the semantic model's field names and sampled value dictionaries, never
an LLM and never an extra cluster query.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from querylens.es.schema import SemanticModel

MAX_LOOKUP_VALUE_CHARS = 200
MAX_SUGGESTIONS = 5
MAX_LOOKUP_ROWS = 20

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_PHONE_RE = re.compile(r"^\+?[0-9][0-9 ()-]{5,18}[0-9]$")
_DIGITS_RE = re.compile(r"^[0-9]{4,20}$")
_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{2,63}$")

# Ordered hints: earlier, more specific hints score higher.
_VALUE_HINTS: dict[str, tuple[tuple[str, ...], str]] = {
    "email": (("email", "mail"), "email address"),
    "phone": (("msisdn", "phone", "mobile", "tel"), "phone / MSISDN"),
    "uuid": (("uuid", "guid", "id"), "UUID identifier"),
    "numeric_id": (
        (
            "transaction_id",
            "trans_id",
            "id",
            "account",
            "number",
            "msisdn",
            "phone",
        ),
        "numeric identifier",
    ),
    "code": (("code", "ref", "reference", "id", "number"), "reference code"),
    "text": ((), "text value"),
}


class EntityError(ValueError):
    """Raised when a lookup value or field cannot be resolved."""


@dataclass(frozen=True)
class EntityCandidate:
    field: str
    query_field: str
    label: str
    confidence: float
    reason: str
    kind: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "query_field": self.query_field,
            "label": self.label,
            "confidence": self.confidence,
            "reason": self.reason,
            "kind": self.kind,
        }


def clean_value(value: str) -> str:
    cleaned = (value or "").strip()[:MAX_LOOKUP_VALUE_CHARS]
    if not cleaned:
        raise EntityError("Enter a value to look up.")
    if any(ord(char) < 32 for char in cleaned):
        raise EntityError("Lookup values cannot contain control characters.")
    return cleaned


def detect_value_kind(value: str) -> str:
    text = clean_value(value)
    if _EMAIL_RE.match(text):
        return "email"
    if _UUID_RE.match(text):
        return "uuid"
    if _PHONE_RE.match(text) and any(char in text for char in "+ -()"):
        # Formatted numbers (with a country code or separators) are clearly
        # phone/MSISDN values, not opaque transaction ids.
        return "phone"
    if _DIGITS_RE.match(text):
        # Long digit strings are typically MSISDNs (country code + subscriber
        # number); shorter ones are ambiguous, so treat them as generic ids.
        return "phone" if len(text) >= 11 else "numeric_id"
    if _CODE_RE.match(text):
        return "code"
    return "text"


def _base_field(name: str) -> str:
    return name[:-8] if name.endswith(".keyword") else name


def _field_tokens(name: str) -> set[str]:
    return {token for token in re.split(r"[^a-z0-9]+", _base_field(name).lower()) if token}


def _score_field(
    field: str,
    kind: str,
    model: SemanticModel,
    value: str,
) -> tuple[int, str]:
    hints, label = _VALUE_HINTS[kind]
    tokens = _field_tokens(field)
    score = 0
    reasons: list[str] = []

    for index, hint in enumerate(hints):
        if hint in tokens:
            score += max(1, 4 - index)
            reasons.append(f"field name matches {hint}")
            break

    query_field = model.keyword_path(field)
    if query_field.endswith(".keyword") or query_field in model.keyword_fields:
        score += 2
        reasons.append("exact-match keyword field")

    dictionary = model.value_dictionaries.get(field) or []
    if any(str(item) == value for item in dictionary):
        score += 10
        reasons.append("value present in sampled dictionary")

    if field in model.numeric_fields and kind not in {"numeric_id", "uuid"}:
        score -= 2
        reasons.append("numeric field")
    if field == model.time_field:
        score -= 5
        reasons.append("primary time field")

    if not reasons:
        reasons.append(f"generic {label} candidate")
    return score, "; ".join(reasons)


def suggest_fields(
    value: str,
    model: SemanticModel,
    *,
    limit: int = MAX_SUGGESTIONS,
) -> list[EntityCandidate]:
    """Rank mapped fields by how likely they are to contain ``value``."""
    cleaned = clean_value(value)
    kind = detect_value_kind(cleaned)
    hints = _VALUE_HINTS[kind][0]

    # Prefer keyword fields, then other mapped fields; de-duplicate base names.
    ordered: list[str] = []
    seen: set[str] = set()
    for name in list(model.keyword_fields) + sorted(model.all_fields):
        base = _base_field(name)
        if base in seen or not base or base.startswith("_"):
            continue
        seen.add(base)
        ordered.append(base)

    candidates: list[tuple[int, EntityCandidate]] = []
    for field in ordered:
        score, reason = _score_field(field, kind, model, cleaned)
        if score <= 0 and hints:
            continue
        confidence = round(min(0.99, 0.4 + score * 0.12), 2)
        candidates.append(
            (
                score,
                EntityCandidate(
                    field=field,
                    query_field=model.keyword_path(field),
                    label=_VALUE_HINTS[kind][1],
                    confidence=confidence,
                    reason=reason,
                    kind=kind,
                ),
            )
        )

    candidates.sort(key=lambda item: (-item[0], item[1].field))
    return [candidate for _, candidate in candidates[: max(1, limit)]]


def resolve_field(
    value: str,
    model: SemanticModel,
    field: str | None = None,
) -> EntityCandidate:
    """Return the chosen candidate, validating an explicit field if supplied."""
    cleaned = clean_value(value)
    kind = detect_value_kind(cleaned)
    if field:
        requested = clean_field(field)
        if not model.field_exists(requested):
            raise EntityError(f"Field '{requested}' is not in the current mapping.")
        return EntityCandidate(
            field=_base_field(requested),
            query_field=model.keyword_path(requested),
            label=_VALUE_HINTS[kind][1],
            confidence=1.0,
            reason="selected field",
            kind=kind,
        )

    candidates = suggest_fields(cleaned, model)
    if not candidates:
        raise EntityError(
            "Could not detect a likely field for this value. Select a field manually."
        )
    return candidates[0]


def clean_field(field: str) -> str:
    value = (field or "").strip()[:200]
    if not value or any(char.isspace() for char in value):
        raise EntityError("Field names must be a single mapped path.")
    if any(ord(char) < 32 for char in value):
        raise EntityError("Field names cannot contain control characters.")
    return value


def build_lookup_body(
    candidate: EntityCandidate,
    value: str,
    *,
    time_field: str,
    from_ts: str,
    to_ts: str,
    size: int = MAX_LOOKUP_ROWS,
) -> dict[str, Any]:
    """Build a bounded, newest-first document lookup body."""
    filters: list[dict[str, Any]] = [
        {"term": {candidate.query_field: clean_value(value)}}
    ]
    if time_field:
        filters.append(
            {"range": {time_field: {"gte": from_ts, "lte": to_ts}}}
        )
    body: dict[str, Any] = {
        "size": max(1, min(int(size), MAX_LOOKUP_ROWS)),
        "query": {"bool": {"filter": filters}},
        "sort": [{time_field: {"order": "desc"}}] if time_field else [],
    }
    return body
