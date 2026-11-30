"""Tests for the golden-question eval scoring helpers (no model calls)."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from types import SimpleNamespace

from querylens.query.intent import IntentSpec
from querylens.query.validators import repair_esql
from tests.eval.run_eval import (
    DEFAULT_QUESTIONS,
    _field_in_text,
    _intent_match,
    _normalize_field,
    _value_in_text,
    load_questions,
)


def make_intent(**overrides) -> IntentSpec:
    data = {
        "metric": {"type": "count", "field": None},
        "filters": [{"field": "flag.keyword", "op": "eq", "value": "Fail"}],
        "group_by": [{"field": "flag.keyword"}],
        "time_range": {
            "from": "2026-11-10T07:15:00+00:00",
            "to": "2026-11-10T08:15:00+00:00",
        },
        "expected_shape": "terms",
        "assumptions": [],
    }
    data.update(overrides)
    return IntentSpec.from_dict(data)


def plan_with(intent: IntentSpec):
    return SimpleNamespace(intent=intent)


class EvalScoringTests(unittest.TestCase):
    def test_normalize_field(self):
        self.assertEqual(_normalize_field("Flag.Keyword"), "flag")
        self.assertEqual(_normalize_field("send_amount"), "send_amount")

    def test_field_matches_keyword_and_base(self):
        self.assertTrue(
            _field_in_text("flag.keyword", '{"term": {"flag.keyword": "Fail"}}')
        )
        self.assertTrue(_field_in_text("flag.keyword", 'FROM x | WHERE flag == "Fail"'))
        self.assertFalse(_field_in_text("flag.keyword", "flag_other"))
        self.assertFalse(
            _field_in_text("sending_partner.keyword", "sending_partner_name.keyword")
        )

    def test_value_does_not_match_prefix(self):
        self.assertTrue(_value_in_text("Fail", '"flag.keyword": "Fail"'))
        self.assertFalse(_value_in_text("Fail", '"flag.keyword": "failed"'))
        self.assertFalse(_value_in_text("RW", '"currency": "RWF"'))
        self.assertTrue(_value_in_text("RW", '"sending_country.keyword": "RW"'))
        self.assertTrue(_value_in_text("1234567890", '"mfs_transaction_id": "1234567890"'))

    def test_intent_match_accepts_expected_shape_filters_and_grouping(self):
        expected = {
            "shape": "terms",
            "metric": "count",
            "filters": [{"field": "flag.keyword", "value": "Fail"}],
            "group_by": ["flag.keyword"],
        }
        self.assertTrue(_intent_match(plan_with(make_intent()), expected))

    def test_intent_match_rejects_wrong_shape_or_missing_filter(self):
        expected = {"shape": "scalar"}
        self.assertFalse(_intent_match(plan_with(make_intent()), expected))

        expected = {
            "filters": [{"field": "error_code.keyword", "value": "503"}],
        }
        self.assertFalse(_intent_match(plan_with(make_intent()), expected))

    def test_intent_match_accepts_base_name_for_keyword_field(self):
        intent = make_intent(
            filters=[{"field": "flag", "op": "eq", "value": "Fail"}],
            group_by=[{"field": "flag"}],
        )
        expected = {
            "filters": [{"field": "flag.keyword", "value": "Fail"}],
            "group_by": ["flag.keyword"],
        }
        self.assertTrue(_intent_match(plan_with(intent), expected))


class GoldenSetTests(unittest.TestCase):
    def test_golden_set_loads(self):
        questions = load_questions(DEFAULT_QUESTIONS)
        self.assertEqual(len(questions), 11)
        self.assertEqual(len({item["id"] for item in questions}), 11)

    def test_every_question_has_a_supported_shape(self):
        for item in load_questions(DEFAULT_QUESTIONS):
            expected = item.get("expected") or {}
            self.assertIn(
                expected.get("shape"),
                {"scalar", "terms", "time_series", "documents"},
                item["id"],
            )
            self.assertTrue(expected.get("must_contain_fields"), item["id"])

    def test_pinned_dialects_are_valid(self):
        for item in load_questions(DEFAULT_QUESTIONS):
            self.assertIn(
                str(item.get("dialect") or "auto").lower(),
                {"auto", "dsl", "esql"},
                item["id"],
            )


class BaselineSyntaxTests(unittest.TestCase):
    """Historical ES|QL baselines predate the live 9.4.2 equality fix."""

    def test_baseline_esql_queries_repair_to_valid_equality(self):
        path = (
            Path(__file__).resolve().parent
            / "eval"
            / "baselines"
            / "ollama-qwen2.5-coder-7b-esql.json"
        )
        data = json.loads(path.read_text(encoding="utf-8"))
        repaired_any = False
        for item in data["results"]:
            with self.subTest(id=item["id"]):
                query = item["query_text"]
                once, repairs = repair_esql(query)
                repaired_any = repaired_any or bool(repairs)
                twice, second_repairs = repair_esql(once)
                self.assertEqual(twice, once, item["id"])
                self.assertEqual(second_repairs, [], item["id"])
        self.assertTrue(
            repaired_any,
            "Baseline should contain the historical single-'=' equality syntax",
        )


if __name__ == "__main__":
    unittest.main()
