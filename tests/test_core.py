"""QueryLens v4 core tests (stdlib unittest, no Streamlit required)."""

from __future__ import annotations

import io
import json
import logging
import unittest

from querylens.config import ApprovalPolicy, Dialect
from querylens.es.schema import SemanticModel, parse_mapping_summary
from querylens.llm.base import LLMHealth
from querylens.logging_config import (
    TraceIdFilter,
    get_logger,
    log_event,
    redact,
    redact_text,
    trace_context,
)
from querylens.presets import XP2P_PRESET
from querylens.query.evaluator import run_evaluator
from querylens.query.intent import IntentSpec, apply_question_shape_hints
from querylens.query.pipeline import QueryPipeline
from querylens.query.policy import assess_risk, requires_approval
from querylens.query.validators import (
    cap_document_size,
    cap_esql_limit,
    coerce_dsl_body,
    repair_dsl_body,
    repair_esql,
    validate_dsl,
    validate_esql,
    validate_intent,
    validate_query,
)

FROM_TS = "2026-11-09T13:00:00Z"
TO_TS = "2026-11-09T13:15:00Z"


def make_model() -> SemanticModel:
    return SemanticModel.from_context(
        XP2P_PRESET.index,
        XP2P_PRESET.time_field,
        XP2P_PRESET.domain,
        XP2P_PRESET.mapping,
    )


def make_intent(days: float = 0.0104) -> IntentSpec:
    from datetime import datetime, timedelta, timezone

    end = datetime(2026, 11, 9, 13, 15, tzinfo=timezone.utc)
    start = end - timedelta(days=days)
    return IntentSpec.from_dict(
        {
            "metric": {"type": "count", "field": None},
            "filters": [{"field": "flag.keyword", "op": "eq", "value": "Fail"}],
            "group_by": [],
            "time_range": {"from": start.isoformat(), "to": end.isoformat()},
            "expected_shape": "scalar",
            "assumptions": [],
        }
    )


def valid_dsl() -> dict:
    return {
        "size": 0,
        "query": {
            "bool": {
                "filter": [
                    {"range": {"transaction_datetime": {"gte": FROM_TS, "lte": TO_TS}}},
                    {"term": {"flag.keyword": "Fail"}},
                ]
            }
        },
    }


class MappingTests(unittest.TestCase):
    def test_parse_mapping_summary(self):
        parsed = parse_mapping_summary(XP2P_PRESET.mapping, XP2P_PRESET.time_field)
        self.assertIn("transaction_datetime", parsed["date_fields"])
        self.assertIn("send_amount", parsed["numeric_fields"])
        self.assertIn("flag.keyword", parsed["keyword_fields"])
        self.assertIn("error_code.keyword", parsed["keyword_fields"])

    def test_model_lookups(self):
        model = make_model()
        self.assertTrue(model.field_exists("flag.keyword"))
        self.assertTrue(model.field_exists("flag"))
        self.assertTrue(model.field_exists("transaction_datetime"))
        self.assertFalse(model.field_exists("does_not_exist"))
        self.assertEqual(model.keyword_path("flag"), "flag.keyword")


class IntentHintTests(unittest.TestCase):
    def test_show_transactions_becomes_documents(self):
        intent = make_intent()
        hints = apply_question_shape_hints(
            intent,
            "Show failed transactions that were retried, using the retry "
            "transaction ID in the last 24 hours.",
        )
        self.assertTrue(hints)
        self.assertEqual(intent.expected_shape, "documents")
        self.assertEqual(intent.metric, {"type": "none", "field": None})
        self.assertEqual(intent.limit, 20)
        self.assertTrue(
            any("document retrieval" in item for item in intent.assumptions)
        )

    def test_show_transactions_caps_oversized_limit(self):
        intent = make_intent()
        intent.limit = 1000
        hints = apply_question_shape_hints(intent, "Show failed transactions.")
        self.assertTrue(hints)
        self.assertEqual(intent.limit, 20)

    def test_how_many_stays_scalar(self):
        intent = make_intent()
        hints = apply_question_shape_hints(
            intent, "How many transactions failed in the last 15 minutes?"
        )
        self.assertEqual(hints, [])
        self.assertEqual(intent.expected_shape, "scalar")

    def test_show_number_per_hour_stays_time_series(self):
        intent = make_intent()
        intent.expected_shape = "time_series"
        hints = apply_question_shape_hints(
            intent, "Show the number of transactions per hour for the last 24 hours."
        )
        self.assertEqual(hints, [])
        self.assertEqual(intent.expected_shape, "time_series")

    def test_breakdown_stays_terms(self):
        intent = make_intent()
        intent.expected_shape = "terms"
        hints = apply_question_shape_hints(
            intent,
            "Break down successful transactions by receiving currency in the last 6 hours.",
        )
        self.assertEqual(hints, [])
        self.assertEqual(intent.expected_shape, "terms")

    def test_show_transactions_by_partner_stays_terms(self):
        intent = make_intent()
        intent.expected_shape = "terms"
        hints = apply_question_shape_hints(
            intent, "Show failed transactions by partner in the last 24 hours."
        )
        self.assertEqual(hints, [])
        self.assertEqual(intent.expected_shape, "terms")

    def test_find_transaction_by_id_becomes_documents(self):
        intent = make_intent()
        hints = apply_question_shape_hints(
            intent, "Find the transaction with MFS transaction ID 1234567890."
        )
        self.assertTrue(hints)
        self.assertEqual(intent.expected_shape, "documents")

    def test_existing_documents_is_untouched(self):
        intent = make_intent()
        intent.expected_shape = "documents"
        hints = apply_question_shape_hints(intent, "Show transactions.")
        self.assertEqual(hints, [])


class ValidatorTests(unittest.TestCase):
    def test_valid_dsl_passes(self):
        result = validate_dsl(valid_dsl(), make_model())
        self.assertTrue(result.ok, result.summary())

    def test_unknown_field_blocks(self):
        query = valid_dsl()
        query["query"]["bool"]["filter"].append({"term": {"ghost_field": "x"}})
        result = validate_dsl(query, make_model())
        self.assertFalse(result.ok)
        self.assertTrue(any(i.category == "wrong_field" for i in result.issues))

    def test_missing_time_filter_blocks(self):
        query = {
            "size": 0,
            "query": {"term": {"flag.keyword": "Fail"}},
        }
        result = validate_dsl(query, make_model())
        self.assertFalse(result.ok)
        self.assertTrue(any(i.category == "time_range" for i in result.issues))

    def test_script_blocks(self):
        query = valid_dsl()
        query["query"]["bool"]["filter"].append({"script": {"script": "x"}})
        result = validate_dsl(query, make_model())
        self.assertFalse(result.ok)
        self.assertTrue(any(i.category == "unsafe" for i in result.issues))

    def test_esql_valid_and_unsafe(self):
        model = make_model()
        good = (
            f'FROM {model.index} | WHERE {model.time_field} >= "{FROM_TS}" '
            f'AND {model.time_field} <= "{TO_TS}" | STATS total = COUNT(*)'
        )
        self.assertTrue(validate_esql(good, model).ok, validate_esql(good, model).summary())

        bad = f'DELETE FROM {model.index}'
        self.assertFalse(validate_esql(bad, model).ok)

    def test_esql_sqlisms_block(self):
        model = make_model()
        group_by = (
            f'FROM {model.index} | WHERE {model.time_field} >= "{FROM_TS}" '
            f"| STATS total = COUNT(*) GROUP BY flag.keyword"
        )
        result = validate_esql(group_by, model)
        self.assertFalse(result.ok)
        self.assertTrue(any("GROUP BY" in issue.message for issue in result.issues))

        single_quote = (
            f'FROM {model.index} | WHERE {model.time_field} >= "{FROM_TS}" '
            f"AND flag.keyword = 'Fail' | STATS total = COUNT(*)"
        )
        result = validate_esql(single_quote, model)
        self.assertFalse(result.ok)
        self.assertTrue(any("single quotes" in issue.message for issue in result.issues))

        stats_as = (
            f'FROM {model.index} | WHERE {model.time_field} >= "{FROM_TS}" '
            f"| STATS COUNT(*) AS total"
        )
        result = validate_esql(stats_as, model)
        self.assertFalse(result.ok)
        self.assertTrue(any("STATS" in issue.message for issue in result.issues))

    def test_intent_validation(self):
        result = validate_intent(make_intent(), make_model())
        self.assertTrue(result.ok, result.summary())

    def test_terms_shape_requires_aggregation(self):
        result = validate_dsl(valid_dsl(), make_model(), expected_shape="terms")
        self.assertFalse(result.ok)
        self.assertTrue(any(i.category == "wrong_shape" for i in result.issues))

    def test_terms_shape_with_aggregation_passes(self):
        query = valid_dsl()
        query["aggs"] = {"by_flag": {"terms": {"field": "flag.keyword", "size": 10}}}
        result = validate_dsl(query, make_model(), expected_shape="terms")
        self.assertTrue(result.ok, result.summary())

    def test_esql_time_series_sorted_by_metric_warns(self):
        model = make_model()
        query = (
            f'FROM {model.index} | WHERE {model.time_field} >= "{FROM_TS}" '
            f'AND {model.time_field} <= "{TO_TS}" '
            f"| STATS count = COUNT(*) BY BUCKET({model.time_field}, 1h) "
            f"| SORT count DESC | LIMIT 24"
        )
        result = validate_esql(query, model, expected_shape="time_series")
        self.assertTrue(result.ok, result.summary())
        self.assertTrue(any(i.category == "time_series" for i in result.warnings))

    def test_esql_time_series_metric_first_then_time_warns(self):
        model = make_model()
        query = (
            f'FROM {model.index} | WHERE {model.time_field} >= "{FROM_TS}" '
            f'AND {model.time_field} <= "{TO_TS}" '
            f"| STATS count = COUNT(*) BY BUCKET({model.time_field}, 1h) "
            f"| SORT count DESC, {model.time_field} ASC"
        )
        result = validate_esql(query, model, expected_shape="time_series")
        self.assertTrue(any(i.category == "time_series" for i in result.warnings))

    def test_esql_time_series_sorted_by_time_passes(self):
        model = make_model()
        query = (
            f'FROM {model.index} | WHERE {model.time_field} >= "{FROM_TS}" '
            f'AND {model.time_field} <= "{TO_TS}" '
            f"| STATS count = COUNT(*) BY BUCKET({model.time_field}, 1h) "
            f"| SORT {model.time_field} ASC"
        )
        result = validate_esql(query, model, expected_shape="time_series")
        self.assertFalse(any(i.category == "time_series" for i in result.issues))

    def test_esql_time_series_sorted_by_time_alias_passes(self):
        model = make_model()
        query = (
            f'FROM {model.index} | WHERE {model.time_field} >= "{FROM_TS}" '
            f'AND {model.time_field} <= "{TO_TS}" '
            f"| STATS count = COUNT(*) BY bucket = BUCKET({model.time_field}, 1h) "
            f"| SORT bucket ASC"
        )
        result = validate_esql(query, model, expected_shape="time_series")
        self.assertFalse(any(i.category == "time_series" for i in result.issues))

    def test_dsl_time_series_requires_date_histogram(self):
        query = valid_dsl()
        query["aggs"] = {"by_flag": {"terms": {"field": "flag.keyword", "size": 10}}}
        result = validate_dsl(query, make_model(), expected_shape="time_series")
        self.assertTrue(result.ok, result.summary())
        self.assertTrue(any(i.category == "time_series" for i in result.warnings))

    def test_dsl_time_series_with_date_histogram_passes(self):
        query = valid_dsl()
        query["aggs"] = {
            "over_time": {
                "date_histogram": {
                    "field": "transaction_datetime",
                    "fixed_interval": "1h",
                }
            }
        }
        result = validate_dsl(query, make_model(), expected_shape="time_series")
        self.assertFalse(any(i.category == "time_series" for i in result.issues))

    def test_dsl_time_buckets_ordered_by_count_warns(self):
        query = valid_dsl()
        query["aggs"] = {
            "over_time": {
                "terms": {
                    "field": "transaction_datetime",
                    "size": 24,
                    "order": {"_count": "desc"},
                }
            }
        }
        result = validate_dsl(query, make_model(), expected_shape="time_series")
        self.assertTrue(any(i.category == "time_series" for i in result.warnings))

    def test_invalid_size_blocks(self):
        query = valid_dsl()
        query["size"] = "zero"
        result = validate_dsl(query, make_model())
        self.assertFalse(result.ok)
        self.assertTrue(any(i.category == "invalid_syntax" for i in result.issues))

    def test_missing_size_warns_for_scalar(self):
        query = valid_dsl()
        del query["size"]
        result = validate_dsl(query, make_model())
        self.assertTrue(result.ok, result.summary())
        self.assertTrue(any(i.category == "size" for i in result.warnings))

    def test_track_total_hits_must_be_top_level(self):
        query = valid_dsl()
        query["aggs"] = {
            "by_flag": {
                "terms": {
                    "field": "flag.keyword",
                    "size": 10,
                    "track_total_hits": True,
                }
            }
        }
        result = validate_dsl(query, make_model(), expected_shape="terms")
        self.assertFalse(result.ok)
        self.assertTrue(
            any("track_total_hits" in issue.message for issue in result.issues)
        )

        query = valid_dsl()
        query["track_total_hits"] = True
        result = validate_dsl(query, make_model())
        self.assertTrue(result.ok, result.summary())

    def test_intent_coverage_accepts_matching_dsl(self):
        result = validate_query(
            valid_dsl(),
            Dialect.DSL,
            make_model(),
            intent=make_intent(),
        )
        self.assertTrue(result.ok, result.summary())

    def test_intent_coverage_blocks_missing_dsl_filter(self):
        query = valid_dsl()
        query["query"]["bool"]["filter"] = [
            {"range": {"transaction_datetime": {"gte": FROM_TS, "lte": TO_TS}}}
        ]
        result = validate_query(
            query,
            Dialect.DSL,
            make_model(),
            intent=make_intent(),
        )
        self.assertFalse(result.ok)
        self.assertTrue(
            any(issue.category == "intent_coverage" for issue in result.issues)
        )

    def test_intent_coverage_accepts_matching_esql(self):
        model = make_model()
        query = (
            f'FROM {model.index} | WHERE {model.time_field} >= "{FROM_TS}" '
            f'AND {model.time_field} <= "{TO_TS}" '
            f'AND flag.keyword == "Fail" | STATS total = COUNT(*)'
        )
        result = validate_query(
            query,
            Dialect.ESQL,
            model,
            intent=make_intent(),
        )
        self.assertTrue(result.ok, result.summary())

    def test_intent_coverage_blocks_missing_esql_filter(self):
        model = make_model()
        query = (
            f'FROM {model.index} | WHERE {model.time_field} >= "{FROM_TS}" '
            f'AND {model.time_field} <= "{TO_TS}" | STATS total = COUNT(*)'
        )
        result = validate_query(
            query,
            Dialect.ESQL,
            model,
            intent=make_intent(),
        )
        self.assertFalse(result.ok)
        self.assertTrue(
            any(issue.category == "intent_coverage" for issue in result.issues)
        )


class DslCoercionTests(unittest.TestCase):
    def test_new_wrapper(self):
        payload = {"search_body": valid_dsl(), "notes": "ok"}
        self.assertEqual(coerce_dsl_body(payload), valid_dsl())

    def test_legacy_body_wrapper(self):
        payload = {"query": valid_dsl(), "notes": "legacy"}
        self.assertEqual(coerce_dsl_body(payload), valid_dsl())

    def test_legacy_clause_wrapper(self):
        payload = {"query": valid_dsl()["query"], "notes": "legacy bug"}
        coerced = coerce_dsl_body(payload)
        self.assertEqual(coerced, {"query": valid_dsl()["query"]})
        self.assertTrue(validate_dsl(coerced, make_model()).ok)

    def test_bare_clause(self):
        coerced = coerce_dsl_body(valid_dsl()["query"])
        self.assertEqual(coerced, {"query": valid_dsl()["query"]})

    def test_flattened_body_with_notes_keeps_size(self):
        payload = {**valid_dsl(), "notes": "flattened"}
        self.assertEqual(coerce_dsl_body(payload), valid_dsl())

    def test_unparseable_payload(self):
        self.assertIsNone(coerce_dsl_body("not json"))
        self.assertIsNone(coerce_dsl_body({"foo": "bar"}))

    def test_wrapper_only_keys_are_removed(self):
        payload = {
            "aggs": {"by_flag": {"terms": {"field": "flag.keyword", "size": 10}}},
            "notes": "not part of the body",
        }
        coerced = coerce_dsl_body(payload)
        self.assertIn("aggs", coerced)
        self.assertNotIn("notes", coerced)

    def test_cap_document_size(self):
        body = valid_dsl()
        body["size"] = 1000
        capped, repairs = cap_document_size(body)
        self.assertEqual(capped["size"], 20)
        self.assertEqual(body["size"], 1000)
        self.assertTrue(repairs)

        small = {**valid_dsl(), "size": 10}
        capped, repairs = cap_document_size(small)
        self.assertEqual(capped["size"], 10)
        self.assertEqual(repairs, [])

    def test_cap_esql_limit(self):
        capped, repairs = cap_esql_limit(
            'FROM xp2p_logging_unique_txn | LIMIT 1000'
        )
        self.assertEqual(capped, 'FROM xp2p_logging_unique_txn | LIMIT 20')
        self.assertTrue(repairs)

        capped, repairs = cap_esql_limit(
            'FROM xp2p_logging_unique_txn | LIMIT 10'
        )
        self.assertEqual(capped, 'FROM xp2p_logging_unique_txn | LIMIT 10')
        self.assertEqual(repairs, [])

    def test_repair_moves_nested_track_total_hits(self):
        body = valid_dsl()
        body["aggs"] = {
            "by_flag": {
                "terms": {
                    "field": "flag.keyword",
                    "size": 10,
                    "track_total_hits": True,
                }
            }
        }
        repaired, repairs = repair_dsl_body(body)
        self.assertTrue(repairs)
        self.assertNotIn(
            "track_total_hits", repaired["aggs"]["by_flag"]["terms"]
        )
        self.assertIs(repaired["track_total_hits"], True)
        self.assertTrue(
            validate_dsl(repaired, make_model(), expected_shape="terms").ok
        )

    def test_repair_keeps_existing_top_level_value(self):
        body = valid_dsl()
        body["track_total_hits"] = 1000
        body["aggs"] = {
            "by_flag": {
                "terms": {
                    "field": "flag.keyword",
                    "size": 10,
                    "track_total_hits": True,
                }
            }
        }
        repaired, repairs = repair_dsl_body(body)
        self.assertTrue(repairs)
        self.assertEqual(repaired["track_total_hits"], 1000)

    def test_repair_esql_single_quotes(self):
        query = (
            "FROM xp2p | WHERE flag.keyword = 'Fail' "
            "AND operation.keyword = 'trans_com response'"
        )
        repaired, repairs = repair_esql(query)
        self.assertEqual(
            repaired,
            'FROM xp2p | WHERE flag.keyword == "Fail" '
            'AND operation.keyword == "trans_com response"',
        )
        self.assertEqual(len(repairs), 4)
        self.assertEqual(sum("==" in r for r in repairs), 2)

    def test_repair_esql_where_equality(self):
        # The live ES 9.4.2 failure: a single '=' in WHERE is a parsing error.
        query = (
            'FROM xp2p_logging_unique_txn | WHERE transaction_datetime >= "2026-11-23T09:42:00Z" '
            'AND transaction_datetime <= "2026-11-23T09:57:00Z" '
            'AND flag.keyword = "Fail" | STATS total = COUNT(*) | LIMIT 20'
        )
        repaired, repairs = repair_esql(query)
        self.assertIn('flag.keyword == "Fail"', repaired)
        self.assertIn('STATS total = COUNT(*)', repaired)
        self.assertIn('>= "2026-11-23T09:42:00Z"', repaired)
        self.assertIn('<= "2026-11-23T09:57:00Z"', repaired)
        self.assertTrue(any("==" in item for item in repairs))
        self.assertTrue(validate_esql(repaired, make_model()).ok)

    def test_validate_esql_single_equals_in_where_blocks(self):
        model = make_model()
        query = (
            f'FROM {model.index} | WHERE {model.time_field} >= "{FROM_TS}" '
            'AND flag.keyword = "Fail" | STATS total = COUNT(*)'
        )
        result = validate_esql(query, model)
        self.assertFalse(result.ok)
        self.assertTrue(any("==" in issue.message for issue in result.issues))

    def test_repair_esql_preserves_comparisons_and_aliases(self):
        query = (
            'FROM xp2p | WHERE a != 1 AND b >= 2 AND c <= 3 AND d == 4 '
            'AND note == "a=b" | STATS total = COUNT(*) | EVAL ratio = total / 2'
        )
        repaired, repairs = repair_esql(query)
        self.assertEqual(repaired, query)
        self.assertEqual(repairs, [])

    def test_repair_esql_ignores_apostrophes_in_double_quotes(self):
        query = 'FROM xp2p | WHERE name == "O\'Reilly"'
        repaired, repairs = repair_esql(query)
        self.assertEqual(repaired, query)
        self.assertEqual(repairs, [])


class LoggingTests(unittest.TestCase):
    def test_redaction(self):
        value = {
            "password": "hunter2",
            "nested": {"api_key": "abc", "note": "https://user:secret@host"},
            "authorization": "Bearer topsecret",
        }
        redacted = redact(value)
        self.assertEqual(redacted["password"], "***")
        self.assertEqual(redacted["nested"]["api_key"], "***")
        self.assertEqual(redacted["nested"]["note"], "https://user:***@host")
        self.assertEqual(redacted["authorization"], "***")
        self.assertEqual(redact_text("password=abc token: xyz"), "password=*** token: ***")

    def test_redaction_does_not_match_benign_words(self):
        value = {
            "evaluator_passed": True,
            "validation_passed": True,
            "bypass": False,
            "author": "support",
            "monkey": "business",
        }
        self.assertEqual(redact(value), value)
        self.assertEqual(redact({"apiKey": "abc"})["apiKey"], "***")
        self.assertEqual(redact({"db_password": "x"})["db_password"], "***")
        self.assertEqual(redact({"access_key": "x"})["access_key"], "***")

    def test_trace_id_is_attached_to_records(self):
        stream = io.StringIO()
        test_logger = get_logger("tests.trace")
        test_logger.setLevel(logging.INFO)
        test_logger.propagate = False
        handler = logging.StreamHandler(stream)
        handler.addFilter(TraceIdFilter())
        handler.setFormatter(logging.Formatter("%(trace_id)s %(message)s"))
        test_logger.addHandler(handler)
        try:
            with trace_context("ql-test-trace"):
                log_event(
                    "unit_event",
                    logger=test_logger,
                    password="secret",
                    nested={"api_key": "abc"},
                )
        finally:
            test_logger.removeHandler(handler)
        output = stream.getvalue()
        self.assertIn("ql-test-trace", output)
        self.assertIn("unit_event", output)
        self.assertIn('"password": "***"', output)
        self.assertIn('"api_key": "***"', output)
        self.assertNotIn("secret", output)
        self.assertNotIn("abc", output)


class PolicyTests(unittest.TestCase):
    def test_risk_levels(self):
        model = make_model()
        low = assess_risk(make_intent(days=0.01), "{}", dialect=Dialect.DSL, model=model)
        medium = assess_risk(make_intent(days=8), "{}", dialect=Dialect.DSL, model=model)
        high = assess_risk(make_intent(days=16), "{}", dialect=Dialect.DSL, model=model)
        self.assertEqual(low.level, "low")
        self.assertEqual(medium.level, "medium")
        self.assertEqual(high.level, "high")

    def test_hitl_policy(self):
        model = make_model()
        risk = assess_risk(make_intent(), "{}", dialect=Dialect.DSL, model=model)
        self.assertTrue(
            requires_approval(ApprovalPolicy.ALWAYS, risk, environment="production")
        )
        self.assertTrue(
            requires_approval(ApprovalPolicy.NEVER, risk, environment="production")
        )
        self.assertFalse(
            requires_approval(
                ApprovalPolicy.NEVER,
                risk,
                environment="production",
                allow_production_auto_execute=True,
            )
        )


class FakeProvider:
    name = "fake"
    model = "fake"

    def generate_json(self, prompt, schema=None, **kwargs):
        lowered = prompt.lower()
        if "intent extraction" in lowered:
            return {
                "metric": {"type": "count", "field": None},
                "filters": [{"field": "flag.keyword", "op": "eq", "value": "Fail"}],
                "group_by": [],
                "time_range": {"from": FROM_TS, "to": TO_TS},
                "expected_shape": "scalar",
                "assumptions": [],
            }
        if "strict evaluator" in lowered:
            return {"verdict": "pass", "confidence": 0.95, "issues": []}
        return {"query": valid_dsl(), "notes": "test query"}

    def generate_text(self, prompt, **kwargs):
        return "There were 0 failed transactions."

    def stream_text(self, prompt, **kwargs):
        yield "There were "
        yield "0 failed transactions."

    def list_models(self):
        return ["fake"]

    def health(self):
        return LLMHealth(ok=True, detail="ok", models=["fake"])


class EvaluatorTests(unittest.TestCase):
    def test_evidence_rule_drops_unsubstantiated_issue(self):
        class NoEvidenceProvider(FakeProvider):
            def generate_json(self, prompt, schema=None, **kwargs):
                return {
                    "verdict": "revise",
                    "confidence": 0.9,
                    "issues": [
                        {
                            "category": "missing_filter",
                            "severity": "blocker",
                            "evidence_question": "",
                            "evidence_query_path": "",
                            "fix": "add a filter",
                        }
                    ],
                }

        report = run_evaluator(
            NoEvidenceProvider(),
            "How many failed transactions?",
            make_intent(),
            json.dumps(valid_dsl()),
            dialect=Dialect.DSL,
            domain=XP2P_PRESET.domain,
            mapping=XP2P_PRESET.mapping,
            model=make_model(),
        )
        self.assertTrue(report.passed)
        self.assertEqual(report.issues, [])

    def test_evidence_rule_keeps_substantiated_issue(self):
        class EvidenceProvider(FakeProvider):
            def generate_json(self, prompt, schema=None, **kwargs):
                return {
                    "verdict": "revise",
                    "confidence": 0.9,
                    "issues": [
                        {
                            "category": "wrong_value",
                            "severity": "blocker",
                            "evidence_question": "failed transactions",
                            "evidence_query_path": "query.bool.filter",
                            "fix": "use flag=Fail",
                        }
                    ],
                }

        report = run_evaluator(
            EvidenceProvider(),
            "How many failed transactions?",
            make_intent(),
            json.dumps(valid_dsl()),
            dialect=Dialect.DSL,
            domain=XP2P_PRESET.domain,
            mapping=XP2P_PRESET.mapping,
            model=make_model(),
        )
        self.assertFalse(report.passed)
        self.assertEqual(len(report.issues), 1)

    def test_hallucinated_missing_filter_is_dropped(self):
        class HallucinatingProvider(FakeProvider):
            def generate_json(self, prompt, schema=None, **kwargs):
                return {
                    "verdict": "revise",
                    "confidence": 0.9,
                    "issues": [
                        {
                            "category": "missing_filter",
                            "severity": "blocker",
                            "evidence_question": "failed transactions",
                            "evidence_query_path": "query.bool.filter",
                            "fix": "add flag=Fail",
                        }
                    ],
                }

        import json as _json

        report = run_evaluator(
            HallucinatingProvider(),
            "How many failed transactions?",
            make_intent(),
            _json.dumps(valid_dsl()),
            dialect=Dialect.DSL,
            domain=XP2P_PRESET.domain,
            mapping=XP2P_PRESET.mapping,
        )
        self.assertTrue(report.passed)
        self.assertEqual(report.issues, [])


class LegacyClauseProvider(FakeProvider):
    """Reproduces the v4 bug: the model returns a bare clause under 'query'."""

    def generate_json(self, prompt, schema=None, **kwargs):
        lowered = prompt.lower()
        if "intent extraction" in lowered:
            return {
                "metric": {"type": "count", "field": None},
                "filters": [{"field": "flag.keyword", "op": "eq", "value": "Fail"}],
                "group_by": [],
                "time_range": {"from": FROM_TS, "to": TO_TS},
                "expected_shape": "scalar",
                "assumptions": [],
            }
        if "strict evaluator" in lowered:
            return {"verdict": "pass", "confidence": 0.95, "issues": []}
        return {"query": valid_dsl()["query"], "notes": "legacy clause"}


class PipelineTests(unittest.TestCase):
    def _plan(self, pipeline):
        return pipeline.plan(
            "How many failed transactions in the last 15 minutes?",
            index=XP2P_PRESET.index,
            time_field=XP2P_PRESET.time_field,
            from_ts=FROM_TS,
            to_ts=TO_TS,
            domain=XP2P_PRESET.domain,
            mapping=XP2P_PRESET.mapping,
            semantic_model=make_model(),
            dialect_preference=Dialect.DSL,
        )

    def test_plan_passes_with_fake_provider(self):
        pipeline = QueryPipeline(FakeProvider(), max_evaluator_loops=2)
        plan = self._plan(pipeline)
        self.assertEqual(plan.dialect, Dialect.DSL)
        self.assertTrue(plan.validation.ok, plan.validation.summary())
        self.assertTrue(plan.evaluator.passed)
        self.assertTrue(plan.ready)
        self.assertEqual(plan.attempts, 1)
        self.assertTrue(plan.trace_id)

    def test_plan_recovers_legacy_clause_wrapper(self):
        pipeline = QueryPipeline(LegacyClauseProvider(), max_evaluator_loops=2)
        plan = self._plan(pipeline)
        self.assertTrue(plan.ready, plan.validation.summary())
        self.assertEqual(plan.query, {"query": valid_dsl()["query"]})

    def test_validate_edited_accepts_bare_clause(self):
        pipeline = QueryPipeline(FakeProvider(), max_evaluator_loops=2)
        plan = self._plan(pipeline)
        edited = json.dumps(valid_dsl()["query"])
        query, validation = pipeline.validate_edited(plan, edited, make_model())
        self.assertTrue(validation.ok, validation.summary())
        self.assertEqual(query, {"query": valid_dsl()["query"]})


if __name__ == "__main__":
    unittest.main()
