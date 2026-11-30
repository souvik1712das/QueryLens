"""Entity detection and bounded lookup planning tests.

These tests use the deterministic entity helpers and a fake provider for the
Evaluator call. No Elasticsearch cluster or Ollama server is contacted.
"""

from __future__ import annotations

import json
import unittest

from querylens.config import Dialect
from querylens.es.schema import SemanticModel
from querylens.llm.base import LLMHealth
from querylens.presets import XP2P_PRESET
from querylens.query.entity import (
    MAX_LOOKUP_ROWS,
    EntityError,
    build_lookup_body,
    clean_field,
    clean_value,
    detect_value_kind,
    resolve_field,
    suggest_fields,
)
from querylens.query.pipeline import QueryPipeline

FROM_TS = "2026-11-10T07:15:00Z"
TO_TS = "2026-11-10T08:15:00Z"


class FakeProvider:
    name = "fake"

    def __init__(self) -> None:
        self.model = "fake-model"

    def generate_json(self, prompt, schema=None, *, temperature=None, timeout=None):
        return {
            "verdict": "pass",
            "confidence": 0.95,
            "issues": [],
            "clarification_needed": None,
        }

    def generate_text(self, prompt, *, temperature=None, timeout=None):
        return ""

    def stream_text(self, prompt, *, temperature=None):
        yield ""

    def list_models(self):
        return ["fake-model"]

    def health(self):
        return LLMHealth(ok=True, detail="", models=self.list_models())


def _model() -> SemanticModel:
    return SemanticModel.from_context(
        XP2P_PRESET.index,
        XP2P_PRESET.time_field,
        XP2P_PRESET.domain,
        XP2P_PRESET.mapping,
    )


class ValueKindTests(unittest.TestCase):
    def test_detects_email(self) -> None:
        self.assertEqual(detect_value_kind("user@example.com"), "email")

    def test_detects_uuid(self) -> None:
        value = "123e4567-e89b-12d3-a456-426614174000"
        self.assertEqual(detect_value_kind(value), "uuid")

    def test_detects_formatted_phone(self) -> None:
        self.assertEqual(detect_value_kind("+256 712 345 678"), "phone")
        self.assertEqual(detect_value_kind("+256712345678"), "phone")

    def test_short_digits_are_numeric_id(self) -> None:
        self.assertEqual(detect_value_kind("1234567890"), "numeric_id")

    def test_long_digits_are_phone(self) -> None:
        self.assertEqual(detect_value_kind("256712345678"), "phone")

    def test_reference_code(self) -> None:
        self.assertEqual(detect_value_kind("TXN-2026-001"), "code")

    def test_free_text(self) -> None:
        self.assertEqual(detect_value_kind("MTN Uganda"), "text")


class CleanInputTests(unittest.TestCase):
    def test_clean_value_strips_and_bounds(self) -> None:
        self.assertEqual(clean_value("  abc  "), "abc")
        self.assertEqual(len(clean_value("x" * 500)), 200)

    def test_clean_value_rejects_empty_and_control_chars(self) -> None:
        with self.assertRaises(EntityError):
            clean_value("")
        with self.assertRaises(EntityError):
            clean_value("abc\n123")

    def test_clean_field_rejects_spaces(self) -> None:
        with self.assertRaises(EntityError):
            clean_field("mfs transaction id")
        self.assertEqual(clean_field(" mfs_transaction_id "), "mfs_transaction_id")


class FieldSuggestionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.model = _model()

    def test_numeric_id_suggests_transaction_fields(self) -> None:
        candidates = suggest_fields("1234567890", self.model)
        self.assertTrue(candidates)
        fields = [item.field for item in candidates]
        self.assertIn("mfs_transaction_id", fields)
        top = candidates[0]
        self.assertEqual(top.kind, "numeric_id")
        self.assertTrue(0 < top.confidence <= 0.99)
        self.assertIn("transaction_id", top.query_field)

    def test_email_suggests_email_or_generic_fields(self) -> None:
        candidates = suggest_fields("user@example.com", self.model)
        self.assertTrue(candidates)
        self.assertEqual(candidates[0].kind, "email")

    def test_suggestions_are_bounded(self) -> None:
        candidates = suggest_fields("1234567890", self.model, limit=2)
        self.assertLessEqual(len(candidates), 2)

    def test_explicit_field_is_validated(self) -> None:
        candidate = resolve_field(
            "1234567890", self.model, "mfs_transaction_id.keyword"
        )
        self.assertEqual(candidate.query_field, "mfs_transaction_id.keyword")
        self.assertEqual(candidate.confidence, 1.0)
        with self.assertRaises(EntityError):
            resolve_field("1234567890", self.model, "missing_field")

    def test_keyword_path_adds_keyword_for_text_fields(self) -> None:
        candidate = resolve_field("TXN-001", self.model, "mfs_transaction_id")
        self.assertEqual(candidate.query_field, "mfs_transaction_id.keyword")


class LookupBodyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.model = _model()
        self.candidate = resolve_field("1234567890", self.model)

    def test_body_is_bounded_and_time_filtered(self) -> None:
        body = build_lookup_body(
            self.candidate,
            "1234567890",
            time_field=XP2P_PRESET.time_field,
            from_ts=FROM_TS,
            to_ts=TO_TS,
        )
        self.assertEqual(body["size"], MAX_LOOKUP_ROWS)
        filters = body["query"]["bool"]["filter"]
        self.assertEqual(filters[0], {"term": {"mfs_transaction_id.keyword": "1234567890"}})
        self.assertEqual(
            filters[1],
            {"range": {"transaction_datetime": {"gte": FROM_TS, "lte": TO_TS}}},
        )
        self.assertEqual(
            body["sort"], [{"transaction_datetime": {"order": "desc"}}]
        )

    def test_size_is_capped(self) -> None:
        body = build_lookup_body(
            self.candidate,
            "1234567890",
            time_field=XP2P_PRESET.time_field,
            from_ts=FROM_TS,
            to_ts=TO_TS,
            size=500,
        )
        self.assertEqual(body["size"], MAX_LOOKUP_ROWS)

    def test_body_is_serializable(self) -> None:
        body = build_lookup_body(
            self.candidate,
            "1234567890",
            time_field=XP2P_PRESET.time_field,
            from_ts=FROM_TS,
            to_ts=TO_TS,
        )
        self.assertIsInstance(json.loads(json.dumps(body)), dict)


class LookupPlanTests(unittest.TestCase):
    def test_plan_lookup_goes_through_checks_without_es(self) -> None:
        # No ES client is supplied: planning must succeed without a cluster.
        pipeline = QueryPipeline(FakeProvider(), es_client=None)
        model = _model()
        plan = pipeline.plan_lookup(
            "1234567890",
            index=XP2P_PRESET.index,
            time_field=XP2P_PRESET.time_field,
            from_ts=FROM_TS,
            to_ts=TO_TS,
            domain=XP2P_PRESET.domain,
            mapping=XP2P_PRESET.mapping,
            semantic_model=model,
        )
        self.assertEqual(plan.dialect, Dialect.DSL)
        self.assertTrue(plan.ready)
        self.assertTrue(plan.validation.ok)
        self.assertTrue(plan.evaluator.passed)
        self.assertEqual(plan.original_question, "1234567890")
        self.assertEqual(plan.intent.expected_shape, "documents")
        self.assertEqual(plan.risk.level in {"low", "medium", "high"}, True)
        body = json.loads(plan.query_text)
        self.assertLessEqual(body["size"], MAX_LOOKUP_ROWS)
        self.assertIn("1234567890", plan.query_text)


if __name__ == "__main__":
    unittest.main()
