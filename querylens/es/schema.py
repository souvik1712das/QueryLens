"""Semantic model: mapping discovery, field dictionaries, prompt context."""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from querylens.es.client import ESClient, ESError

_NUMERIC_TYPES = {
    "long",
    "integer",
    "short",
    "byte",
    "double",
    "float",
    "half_float",
    "scaled_float",
    "unsigned_long",
}

_SPECIAL_FIELDS = {"_id", "_index", "_score", "_source", "_type", "_routing"}


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            out.append(value)
    return out


def _base_field(name: str) -> str:
    return name[:-8] if name.endswith(".keyword") else name


def parse_mapping_summary(mapping_summary: str, time_field: str = "") -> dict[str, list[str]]:
    """Parse the human-readable mapping format used by presets.

    Recognised sections: DATE fields, NUMERIC fields, KEYWORD-ONLY usage.
    Everything after IMPORTANT RULES is ignored.
    """
    date_fields: list[str] = []
    numeric_fields: list[str] = []
    keyword_fields: list[str] = []
    text_fields: list[str] = []

    section: str | None = None
    for raw in mapping_summary.splitlines():
        line = raw.strip()
        upper = line.upper()
        if not line:
            continue
        if upper.startswith("IMPORTANT"):
            break
        if upper.startswith("DATE FIELDS"):
            section = "date"
            continue
        if upper.startswith("NUMERIC FIELDS"):
            section = "numeric"
            continue
        if upper.startswith("KEYWORD-ONLY"):
            section = "keyword"
            continue
        if not line.startswith("- "):
            continue

        item = line[2:].strip().replace("`", "")
        field_name = item.split(":", 1)[0].split("(", 1)[0].strip()
        if not field_name or " " in field_name:
            continue

        if field_name.endswith(".keyword"):
            keyword_fields.append(field_name)
            text_fields.append(_base_field(field_name))
        elif section == "date":
            date_fields.append(field_name)
        elif section == "numeric":
            numeric_fields.append(field_name)
        elif section == "keyword":
            keyword_fields.append(field_name)

    if time_field:
        date_fields.append(time_field)

    return {
        "date_fields": _dedupe(date_fields),
        "numeric_fields": _dedupe(numeric_fields),
        "keyword_fields": _dedupe(keyword_fields),
        "text_fields": _dedupe(text_fields),
    }


@dataclass
class SemanticModel:
    index: str
    time_field: str
    domain: str = ""
    mapping_summary: str = ""
    date_fields: list[str] = field(default_factory=list)
    keyword_fields: list[str] = field(default_factory=list)
    numeric_fields: list[str] = field(default_factory=list)
    text_fields: list[str] = field(default_factory=list)
    boolean_fields: list[str] = field(default_factory=list)
    all_fields: set[str] = field(default_factory=set)
    value_dictionaries: dict[str, list[str]] = field(default_factory=dict)
    source: str = "preset"
    mapping_hash: str = ""

    def __post_init__(self) -> None:
        for name in (
            self.date_fields
            + self.keyword_fields
            + self.numeric_fields
            + self.text_fields
            + self.boolean_fields
        ):
            self.all_fields.add(name)
            self.all_fields.add(_base_field(name))
        if self.time_field:
            self.all_fields.add(self.time_field)
        if not self.mapping_hash and self.mapping_summary:
            self.mapping_hash = hashlib.sha1(
                self.mapping_summary.encode("utf-8")
            ).hexdigest()[:12]

    @classmethod
    def from_context(
        cls,
        index: str,
        time_field: str,
        domain: str,
        mapping_summary: str,
        *,
        source: str = "preset",
    ) -> "SemanticModel":
        parsed = parse_mapping_summary(mapping_summary, time_field)
        return cls(
            index=index,
            time_field=time_field,
            domain=domain,
            mapping_summary=mapping_summary,
            source=source,
            **parsed,
        )

    # ── lookups ──────────────────────────────────────────────────────────────

    def field_exists(self, name: str) -> bool:
        if not name:
            return False
        if name in _SPECIAL_FIELDS:
            return True
        if name in self.all_fields:
            return True
        if name.endswith(".keyword"):
            return name[:-8] in self.all_fields
        return False

    def keyword_path(self, name: str) -> str:
        if name.endswith(".keyword"):
            return name
        if name in self.text_fields:
            return f"{name}.keyword"
        return name

    def prompt_context(self) -> str:
        return (
            f"Domain Context:\n{self.domain or '(none)'}\n\n"
            f"Mapping:\n{self.mapping_summary or '(none)'}"
        )

    def known_fields(self) -> set[str]:
        return set(self.all_fields)


def _walk_properties(
    properties: dict[str, Any], prefix: str, out: dict[str, str]
) -> None:
    for name, spec in properties.items():
        if not isinstance(spec, dict):
            continue
        field_name = f"{prefix}{name}"
        field_type = spec.get("type")
        if field_type:
            out[field_name] = field_type
        if field_type == "text":
            subfields = spec.get("fields") or {}
            if "keyword" in subfields:
                out[f"{field_name}.keyword"] = "keyword"
        nested = spec.get("properties")
        if isinstance(nested, dict):
            _walk_properties(nested, f"{field_name}.", out)


def _extract_mapping_fields(mapping_response: dict) -> dict[str, str]:
    fields: dict[str, str] = {}
    for index_name, index_data in mapping_response.items():
        if index_name.startswith("_"):
            continue
        properties = (index_data.get("mappings") or {}).get("properties") or {}
        _walk_properties(properties, "", fields)
    return fields


def _get_nested(source: dict, dotted: str) -> Any:
    current: Any = source
    for part in dotted.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def _render_mapping_summary(index: str, fields: dict[str, str]) -> str:
    date_fields = sorted(f for f, t in fields.items() if t == "date")
    numeric_fields = sorted(f for f, t in fields.items() if t in _NUMERIC_TYPES)
    keyword_fields = sorted(
        f
        for f, t in fields.items()
        if t == "keyword" or (f.endswith(".keyword") and t == "keyword")
    )
    boolean_fields = sorted(f for f, t in fields.items() if t == "boolean")

    lines = [
        f"Elasticsearch mapping summary for index: {index}",
        "(auto-discovered from the live cluster)",
        "",
        "DATE fields:",
    ]
    lines.extend(f"- {name}: date" for name in date_fields)
    lines.extend(["", "NUMERIC fields:"])
    lines.extend(f"- {name}: {fields[name]}" for name in numeric_fields)
    lines.extend(
        [
            "",
            "KEYWORD fields (use .keyword for exact match, filters, aggregations):",
        ]
    )
    lines.extend(f"- {name}: keyword" for name in keyword_fields)
    if boolean_fields:
        lines.extend(["", "BOOLEAN fields:"])
        lines.extend(f"- {name}: boolean" for name in boolean_fields)
    return "\n".join(lines)


def discover(
    client: ESClient,
    index: str,
    time_field: str = "",
    *,
    sample_size: int = 50,
    max_values: int = 10,
) -> SemanticModel:
    """Discover a semantic model from the live cluster.

    Uses mappings + sampled documents. Value dictionaries are sampled from
    documents (no extra aggregations), which keeps discovery cheap on
    production clusters.
    """
    mapping_response = client.mapping(index)
    fields = _extract_mapping_fields(mapping_response)

    date_fields = sorted(f for f, t in fields.items() if t == "date")
    numeric_fields = sorted(f for f, t in fields.items() if t in _NUMERIC_TYPES)
    keyword_fields = sorted(f for f, t in fields.items() if t == "keyword")
    boolean_fields = sorted(f for f, t in fields.items() if t == "boolean")
    text_fields = sorted(
        _base_field(f) for f, t in fields.items() if t == "text"
    )

    if not time_field:
        for candidate in ("transaction_datetime", "@timestamp"):
            if candidate in date_fields:
                time_field = candidate
                break
        if not time_field and date_fields:
            time_field = date_fields[0]

    sample_body: dict[str, Any] = {"size": sample_size}
    if time_field and time_field in fields:
        sample_body["sort"] = [{time_field: {"order": "desc"}}]

    sources: list[dict] = []
    try:
        response = client.search(index, sample_body)
        sources = [
            hit.get("_source") or {}
            for hit in (response.get("hits") or {}).get("hits", [])
        ]
    except ESError:
        sources = []

    value_dictionaries: dict[str, list[str]] = {}
    for keyword_field in keyword_fields:
        base = _base_field(keyword_field)
        counter: Counter[str] = Counter()
        for source in sources:
            value = _get_nested(source, base)
            if value is None:
                continue
            if isinstance(value, list):
                counter.update(str(v) for v in value if v is not None)
            else:
                counter[str(value)] += 1
        if counter:
            value_dictionaries[base] = [v for v, _ in counter.most_common(max_values)]

    mapping_summary = _render_mapping_summary(index, fields)
    model = SemanticModel(
        index=index,
        time_field=time_field,
        mapping_summary=mapping_summary,
        date_fields=date_fields,
        keyword_fields=keyword_fields,
        numeric_fields=numeric_fields,
        text_fields=_dedupe(text_fields),
        boolean_fields=boolean_fields,
        value_dictionaries=value_dictionaries,
        source="discovered",
    )
    model.all_fields.update(fields.keys())
    return model
