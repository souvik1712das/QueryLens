"""Seeded Evaluator v2 tests: cost, granularity, timeframe, resolvability."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone

from querylens.config import Dialect
from querylens.es.schema import SemanticModel
from querylens.presets import XP2P_PRESET
from querylens.query.evaluator import run_evaluator
from querylens.query.intent import IntentSpec
from querylens.query.pipeline import QueryPipeline

END = datetime(2026, 11, 9, 13, 15, tzinfo=timezone.utc)
FROM_TS = "2026-11-09T13:00:00Z"
TO_TS = "2026-11-09T13:15:00Z"


def make_model() -> SemanticModel:
    return SemanticModel.from_context(
        XP2P_PRESET.index,
        XP2P_PRESET.time_field,
        XP2P_PRESET.domain,
        XP2P_PRESET.mapping,
    )


def make_intent(
    days: float = 0.0104,
    *,
    shape: str = "scalar",
    group_by: list[dict] | None = None,
) -> IntentSpec:
    start = END - timedelta(days=days)
    return IntentSpec.from_dict(
        {
            "metric": {"type": "none" if shape == "documents" else "count", "field": None},
            "filters": [{"field": "flag.keyword", "op": "eq", "value": "Fail"}],
            "group_by": group_by or [],
            "time_range": {"from": start.isoformat(), "to": END.isoformat()},
            "expected_shape": shape,
            "assumptions": [],
            "limit": 20 if shape == "documents" else 0,
        }
    )


def make_dsl(
    days: float = 0.0104,
    *,
    size: int = 0,
    aggs: dict | None = None,
) -> dict:
    start = END - timedelta(days=days)
    body = {
        "size": size,
        "query": {
            "bool": {
                "filter": [
                    {
                        "range": {
                            "transaction_datetime": {
                                "gte": start.isoformat(),
                                "lte": END.isoformat(),
                            }
                        }
                    },
                    {"term": {"flag.keyword": "Fail"}},
                ]
            }
        },
    }
    if aggs:
        body["aggs"] = aggs
    return body


def pass_payload() -> dict:
    return {"verdict": "pass", "confidence": 0.95, "issues": []}


class StaticProvider:
    name = "fake"
    model = "fake"

    def __init__(self, payload: dict | None = None) -> None:
        self.payload = payload or pass_payload()

    def generate_json(self, prompt, schema=None, **kwargs):
        return self.payload


def evaluate(intent: IntentSpec, query: str | dict, payload: dict | None = None):
    return run_evaluator(
        StaticProvider(payload),
        "How many failed transactions?",
        intent,
        query if isinstance(query, str) else json.dumps(query),
        dialect=Dialect.DSL if isinstance(query, dict) else Dialect.ESQL,
        domain=XP2P_PRESET.domain,
        mapping=XP2P_PRESET.mapping,
        model=make_model(),
    )


class DeterministicEvaluatorTests(unittest.TestCase):
    def test_wide_timeframe_warns_but_passes(self):
        report = evaluate(make_intent(days=20), make_dsl(days=20))
        self.assertTrue(report.passed)
        self.assertTrue(
            any(
                issue.category == "timeframe_too_wide" and issue.severity == "warning"
                for issue in report.issues
            )
        )

    def test_missing_time_bound_blocks(self):
        body = make_dsl()
        body["query"]["bool"]["filter"] = [{"term": {"flag.keyword": "Fail"}}]
        report = evaluate(make_intent(), body)
        self.assertFalse(report.passed)
        self.assertTrue(
            any(
                issue.category == "timeframe_missing" and issue.severity == "blocker"
                for issue in report.issues
            )
        )

    def test_document_size_over_cap_blocks(self):
        report = evaluate(
            make_intent(shape="documents"), make_dsl(size=500)
        )
        self.assertFalse(report.passed)
        self.assertTrue(
            any(
                issue.category == "excessive_granularity"
                and issue.severity == "blocker"
                for issue in report.issues
            )
        )

    def test_terms_size_warns(self):
        report = evaluate(
            make_intent(shape="terms", group_by=[{"field": "flag.keyword"}]),
            make_dsl(aggs={"by_flag": {"terms": {"field": "flag.keyword", "size": 500}}}),
        )
        self.assertTrue(report.passed)
        self.assertTrue(
            any(
                issue.category == "heavy_query" and issue.severity == "warning"
                for issue in report.issues
            )
        )

    def test_high_cardinality_terms_warns(self):
        report = evaluate(
            make_intent(
                shape="terms", group_by=[{"field": "mfs_transaction_id"}]
            ),
            make_dsl(
                aggs={
                    "by_txn": {
                        "terms": {"field": "mfs_transaction_id", "size": 10}
                    }
                }
            ),
        )
        self.assertTrue(report.passed)
        self.assertTrue(
            any(issue.category == "heavy_query" for issue in report.issues)
        )

    def test_bucket_explosion_warns(self):
        report = evaluate(
            make_intent(
                days=7,
                shape="time_series",
                group_by=[{"field": "transaction_datetime", "bucket": "1m"}],
            ),
            make_dsl(
                days=7,
                aggs={
                    "over_time": {
                        "date_histogram": {
                            "field": "transaction_datetime",
                            "fixed_interval": "1m",
                        }
                    }
                },
            ),
        )
        self.assertTrue(report.passed)
        self.assertTrue(
            any(issue.category == "heavy_query" for issue in report.issues)
        )

    def test_esql_bucket_explosion_warns(self):
        query = (
            f'FROM {XP2P_PRESET.index} '
            f'| WHERE transaction_datetime >= "{FROM_TS}" '
            f'AND transaction_datetime <= "{TO_TS}" '
            f"| STATS c = COUNT(*) BY BUCKET(transaction_datetime, \"1 minute\")"
        )
        report = evaluate(
            make_intent(
                days=7,
                shape="time_series",
                group_by=[{"field": "transaction_datetime", "bucket": "1m"}],
            ),
            query,
        )
        self.assertTrue(report.passed)
        self.assertTrue(
            any(issue.category == "heavy_query" for issue in report.issues)
        )

    def test_esql_document_limit_blocks(self):
        query = (
            f'FROM {XP2P_PRESET.index} '
            f'| WHERE transaction_datetime >= "{FROM_TS}" '
            f'AND transaction_datetime <= "{TO_TS}" | LIMIT 500'
        )
        report = evaluate(make_intent(shape="documents"), query)
        self.assertFalse(report.passed)
        self.assertTrue(
            any(
                issue.category == "excessive_granularity"
                and issue.severity == "blocker"
                for issue in report.issues
            )
        )

    def test_legitimate_broad_scalar_not_blocked(self):
        report = evaluate(make_intent(days=10), make_dsl(days=10))
        self.assertTrue(report.passed)
        self.assertEqual(report.blockers, [])


class EvaluatorCorroborationTests(unittest.TestCase):
    def test_llm_hallucinated_timeframe_warning_is_dropped(self):
        payload = {
            "verdict": "revise",
            "confidence": 0.9,
            "issues": [
                {
                    "category": "timeframe_too_wide",
                    "severity": "warning",
                    "evidence_question": "last 15 minutes",
                    "evidence_query_path": "intent.time_range",
                    "fix": "narrow the range",
                }
            ],
        }
        report = evaluate(make_intent(), make_dsl(), payload)
        self.assertTrue(report.passed)
        self.assertEqual(report.issues, [])

    def test_llm_warning_does_not_fail(self):
        payload = {
            "verdict": "revise",
            "confidence": 0.9,
            "issues": [
                {
                    "category": "heavy_query",
                    "severity": "warning",
                    "evidence_question": "broad query",
                    "evidence_query_path": "query",
                    "fix": "consider narrowing",
                }
            ],
        }
        report = evaluate(make_intent(), make_dsl(), payload)
        self.assertTrue(report.passed)
        self.assertEqual(len(report.warnings), 1)

    def test_llm_resolvability_blocker_is_kept(self):
        payload = {
            "verdict": "revise",
            "confidence": 0.9,
            "issues": [
                {
                    "category": "unresolvable_question",
                    "severity": "blocker",
                    "evidence_question": "customer name is not in the mapping",
                    "evidence_query_path": "query",
                    "fix": "use a supported field or clarify",
                }
            ],
        }
        report = evaluate(make_intent(), make_dsl(), payload)
        self.assertFalse(report.passed)
        self.assertTrue(
            any(
                issue.category == "unresolvable_question"
                for issue in report.blockers
            )
        )


class PipelineEvaluatorLoopTests(unittest.TestCase):
    class Provider:
        name = "fake"
        model = "fake"

        def __init__(self, evaluator_payloads: list[dict]) -> None:
            self.evaluator_payloads = evaluator_payloads
            self.evaluator_calls = 0

        def generate_json(self, prompt, schema=None, **kwargs):
            lowered = prompt.lower()
            if "intent extraction" in lowered:
                return {
                    "metric": {"type": "count", "field": None},
                    "filters": [
                        {"field": "flag.keyword", "op": "eq", "value": "Fail"}
                    ],
                    "group_by": [],
                    "time_range": {"from": FROM_TS, "to": TO_TS},
                    "expected_shape": "scalar",
                    "assumptions": [],
                }
            if "strict evaluator" in lowered:
                index = min(
                    self.evaluator_calls, len(self.evaluator_payloads) - 1
                )
                self.evaluator_calls += 1
                return self.evaluator_payloads[index]
            return {"search_body": make_dsl(), "notes": "test"}

    def _plan(self, provider):
        return QueryPipeline(provider, max_evaluator_loops=2).plan(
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

    def test_warning_does_not_trigger_regeneration(self):
        provider = self.Provider(
            [
                {
                    "verdict": "revise",
                    "confidence": 0.9,
                    "issues": [
                        {
                            "category": "heavy_query",
                            "severity": "warning",
                            "evidence_question": "broad query",
                            "evidence_query_path": "query",
                            "fix": "consider narrowing",
                        }
                    ],
                }
            ]
        )
        plan = self._plan(provider)
        self.assertTrue(plan.ready)
        self.assertEqual(plan.attempts, 1)
        self.assertEqual(len(plan.evaluator.warnings), 1)

    def test_blocker_triggers_regeneration(self):
        provider = self.Provider(
            [
                {
                    "verdict": "revise",
                    "confidence": 0.9,
                    "issues": [
                        {
                            "category": "unresolvable_question",
                            "severity": "blocker",
                            "evidence_question": "the question needs an unsupported field",
                            "evidence_query_path": "query",
                            "fix": "clarify or use a supported field",
                        }
                    ],
                },
                pass_payload(),
            ]
        )
        plan = self._plan(provider)
        self.assertTrue(plan.ready)
        self.assertEqual(plan.attempts, 2)
        self.assertEqual(provider.evaluator_calls, 2)


if __name__ == "__main__":
    unittest.main()
