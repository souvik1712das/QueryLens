"""API and service tests.

Everything here uses fake providers, a fake Elasticsearch client, and a fake
pipeline. No test in this module touches a live cluster or Ollama.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from querylens.api.app import create_app
from querylens.api.service import QueryLensService, hash_query
from querylens.config import AppConfig, Dialect, ESConfig, ProviderConfig
from querylens.es.client import ESCapabilities
from querylens.llm.base import LLMHealth
from querylens.query.evaluator import EvaluatorReport
from querylens.query.intent import IntentSpec
from querylens.query.pipeline import PlanResult, QueryPipeline
from querylens.query.policy import RiskAssessment
from querylens.query.validators import ValidationIssue, ValidationResult
from querylens.store.db import AuditStore

FROM_TS = "2026-11-10T07:15:00Z"
TO_TS = "2026-11-10T08:15:00Z"


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class FakeProvider:
    name = "fake"

    def __init__(self, config: ProviderConfig | None = None) -> None:
        self.model = (config.model if config else "") or "fake-model"

    def generate_json(self, prompt, schema=None, *, temperature=None, timeout=None):
        return {
            "verdict": "pass",
            "confidence": 0.95,
            "issues": [],
            "clarification_needed": None,
        }

    def generate_text(self, prompt, *, temperature=None, timeout=None):
        return "Two successful transactions."

    def stream_text(self, prompt, *, temperature=None):
        yield "Two successful transactions."

    def list_models(self):
        return ["fake-model", "other-model"]

    def health(self):
        return LLMHealth(ok=True, detail="", models=self.list_models())


class FakeES:
    def capabilities(self):
        return ESCapabilities(version="8.14.3", esql_available=True)

    def health(self):
        return {"version": {"number": "8.14.3"}}

    def mapping(self, index):
        return {
            index: {
                "mappings": {
                    "properties": {
                        "transaction_datetime": {"type": "date"},
                        "flag": {
                            "type": "text",
                            "fields": {"keyword": {"type": "keyword"}},
                        },
                        "send_amount": {"type": "float"},
                        "mfs_transaction_id": {
                            "type": "text",
                            "fields": {"keyword": {"type": "keyword"}},
                        },
                    }
                }
            }
        }

    def search(self, index, body):
        return {
            "took": 3,
            "timed_out": False,
            "hits": {
                "total": {"value": 2},
                "hits": [
                    {"_source": {"mfs_transaction_id": "a"}},
                    {"_source": {"mfs_transaction_id": "b"}},
                ],
            },
        }

    def esql(self, query):
        return {
            "columns": [{"name": "count"}],
            "values": [[2]],
        }


def _base_query(from_ts: str, to_ts: str) -> dict:
    return {
        "query": {
            "bool": {
                "filter": [
                    {"range": {"transaction_datetime": {"gte": from_ts, "lte": to_ts}}}
                ]
            }
        },
        "size": 0,
        "track_total_hits": True,
    }


class FakePipeline:
    instances: list["FakePipeline"] = []

    def __init__(
        self,
        provider,
        es_client=None,
        *,
        max_evaluator_loops: int = 2,
        esql_available: bool = False,
    ) -> None:
        self.provider = provider
        self.es_client = es_client
        self.esql_available = esql_available
        self.executed: list[tuple[str, str]] = []
        FakePipeline.instances.append(self)

    def plan(self, question, **kwargs):
        from_ts = kwargs["from_ts"]
        to_ts = kwargs["to_ts"]
        history = kwargs.get("history") or []
        original = question
        rewrite = None
        if history and "them" in question.casefold():
            question = "How many failed transactions?"
            rewrite = {
                "original": original,
                "question": question,
                "rewritten": True,
                "used_history": True,
                "reason": "resolved 'them'",
                "error": None,
                "history_turns": len(history),
            }
        query = _base_query(from_ts, to_ts)
        return PlanResult(
            question=question,
            intent=IntentSpec(
                metric={"type": "count"},
                filters=[],
                group_by=[],
                time_range={"from": from_ts, "to": to_ts},
                expected_shape="scalar",
            ),
            dialect=Dialect.DSL,
            dialect_reason="fake dialect selection",
            query=query,
            query_text=json.dumps(query, indent=2),
            evaluator=EvaluatorReport(verdict="pass", confidence=0.95),
            validation=ValidationResult(),
            risk=RiskAssessment(level="low"),
            attempts=1,
            elapsed_s=0.25,
            trace_id="trace-test",
            original_question=original,
            rewrite=rewrite,
        )

    def plan_lookup(self, value, **kwargs):
        # Delegate to the real deterministic lookup planner with the fake
        # provider; no Ollama call is made because the evaluator is faked.
        pipeline = QueryPipeline(
            self.provider,
            self.es_client,
            esql_available=self.esql_available,
        )
        return pipeline.plan_lookup(value, **kwargs)

    def validate_edited(self, plan, edited_text, model):
        try:
            body = json.loads(edited_text)
        except ValueError:
            return None, ValidationResult(
                [ValidationIssue("blocker", "invalid_syntax", "not JSON")]
            )
        if not isinstance(body, dict) or not ("query" in body or "aggs" in body):
            return None, ValidationResult(
                [ValidationIssue("blocker", "invalid_syntax", "not a search body")]
            )
        return body, ValidationResult()

    def execute(self, plan, *, index):
        self.executed.append((index, plan.query_text))
        return FakeES().search(index, plan.query)

    def interpret(self, question, raw, dialect):
        return "Two successful transactions."


class ApiTestBase(unittest.TestCase):
    plan_ttl_s = 1800

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "audit.db"
        self.clock = FakeClock()
        FakePipeline.instances.clear()
        config = AppConfig(
            provider=ProviderConfig(model="fake-model"),
            es=ESConfig(),
            db_path=self.db_path,
        )
        self.service = QueryLensService(
            config,
            provider_factory=lambda cfg: FakeProvider(cfg),
            es_factory=lambda cfg: FakeES(),
            pipeline_factory=FakePipeline,
            audit_store=AuditStore(self.db_path),
            clock=self.clock,
            plan_ttl_s=self.plan_ttl_s,
        )
        self.client = TestClient(create_app(self.service))
        self.addCleanup(self.client.close)
        self.client.put(
            "/api/settings",
            json={
                "es_host": "http://es.local:9200",
                "model": "fake-model",
                "index": "xp2p_logging_unique_txn",
                "time_field": "transaction_datetime",
            },
        )
        response = self.client.post("/api/es/test")
        self.assertEqual(response.status_code, 200, response.text)

    def _plan(self, **overrides):
        payload = {
            "question": "How many successful transactions?",
            "from_ts": FROM_TS,
            "to_ts": TO_TS,
        }
        payload.update(overrides)
        response = self.client.post("/api/plan", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _execute(self, plan, **overrides):
        payload = {
            "plan_id": plan["plan_id"],
            "query_hash": plan["query_hash"],
            "approved": True,
        }
        payload.update(overrides)
        return self.client.post("/api/execute", json=payload)


class SettingsTests(ApiTestBase):
    def test_secrets_are_never_returned(self) -> None:
        response = self.client.put(
            "/api/settings",
            json={"es_password": "hunter2", "es_api_key": "secret-key"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("hunter2", response.text)
        self.assertNotIn("secret-key", response.text)
        settings = self.client.get("/api/settings").json()
        self.assertTrue(settings["es_password_set"])
        self.assertTrue(settings["es_api_key_set"])
        self.assertNotIn("es_password", settings)

    def test_health_and_presets(self) -> None:
        health = self.client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["status"], "ok")
        self.assertTrue(health.json()["es_connected"])

        presets = self.client.get("/api/presets").json()["presets"]
        self.assertEqual(presets[0]["key"], "xp2p")

    def test_provider_and_model_endpoints(self) -> None:
        health = self.client.post("/api/provider/test")
        self.assertEqual(health.status_code, 200, health.text)
        self.assertTrue(health.json()["ok"])
        models = self.client.get("/api/models")
        self.assertEqual(models.status_code, 200)
        self.assertIn("fake-model", models.json()["models"])

    def test_changing_host_disconnects_es(self) -> None:
        self.client.put("/api/settings", json={"es_host": "http://other:9200"})
        health = self.client.get("/api/health").json()
        self.assertFalse(health["es_connected"])

    def test_plan_requires_a_model(self) -> None:
        self.client.put("/api/settings", json={"model": ""})
        response = self.client.post(
            "/api/plan",
            json={"question": "How many?", "from_ts": FROM_TS, "to_ts": TO_TS},
        )
        self.assertEqual(response.status_code, 400, response.text)


class PlanTests(ApiTestBase):
    def test_plan_payload(self) -> None:
        plan = self._plan()
        self.assertTrue(plan["plan_id"].startswith("pln_"))
        self.assertEqual(len(plan["query_hash"]), 64)
        self.assertEqual(plan["dialect"], "dsl")
        self.assertTrue(plan["ready"])
        self.assertIn("Count of records", plan["intent_summary"])
        self.assertEqual(plan["trace_id"], "trace-test")
        self.assertEqual(plan["validation"]["ok"], True)
        self.assertEqual(plan["evaluator"]["verdict"], "pass")
        self.assertIn("expires_at", plan)

    def test_plan_rejects_inverted_window(self) -> None:
        response = self.client.post(
            "/api/plan",
            json={"question": "How many?", "from_ts": TO_TS, "to_ts": FROM_TS},
        )
        self.assertEqual(response.status_code, 422, response.text)

    def test_plan_rejects_bad_timestamp(self) -> None:
        response = self.client.post(
            "/api/plan",
            json={"question": "How many?", "from_ts": "yesterday", "to_ts": TO_TS},
        )
        self.assertEqual(response.status_code, 422, response.text)


class ExecuteTests(ApiTestBase):
    def test_execution_requires_explicit_approval(self) -> None:
        plan = self._plan()
        response = self._execute(plan, approved=False)
        self.assertEqual(response.status_code, 403, response.text)

    def test_execution_rejects_hash_mismatch(self) -> None:
        plan = self._plan()
        response = self._execute(plan, query_hash="0" * 64)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("expected_hash", response.json())

    def test_execution_rejects_unknown_plan(self) -> None:
        response = self.client.post(
            "/api/execute",
            json={"plan_id": "pln_missing", "query_hash": "0" * 64, "approved": True},
        )
        self.assertEqual(response.status_code, 404, response.text)

    def test_execution_rejects_expired_plan(self) -> None:
        plan = self._plan()
        self.clock.now += self.plan_ttl_s + 1
        response = self._execute(plan)
        self.assertEqual(response.status_code, 410, response.text)

    def test_execution_rejects_when_es_disconnected(self) -> None:
        plan = self._plan()
        self.client.put("/api/settings", json={"es_host": "http://other:9200"})
        response = self._execute(plan)
        self.assertEqual(response.status_code, 409, response.text)

    def test_execution_success_is_audited(self) -> None:
        plan = self._plan()
        response = self._execute(plan)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIsInstance(body["run_id"], int)
        self.assertEqual(len(body["records"]), 2)
        self.assertEqual(body["answer"], "Two successful transactions.")
        self.assertIsNone(body["interpret_error"])
        self.assertEqual(body["result_meta"]["total_hits"], 2)
        self.assertEqual(FakePipeline.instances[-1].executed[0][0], "xp2p_logging_unique_txn")

        runs = self.service.recent_runs(5)
        self.assertEqual(runs[0]["id"], body["run_id"])
        self.assertEqual(runs[0]["executed"], 1)
        self.assertEqual(runs[0]["approved"], 1)

    def test_execution_without_interpretation(self) -> None:
        plan = self._plan()
        response = self._execute(plan, interpret=False)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["answer"], "")

    def test_invalid_edited_query_is_rejected_and_audited(self) -> None:
        plan = self._plan()
        response = self._execute(plan, edited_query="{not json")
        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn("validation", response.json())
        runs = self.service.recent_runs(5)
        self.assertEqual(runs[0]["executed"], 0)
        self.assertIn("failed validation", runs[0]["error"])

    def test_valid_edited_query_is_revalidated_and_executed(self) -> None:
        plan = self._plan()
        edited = _base_query(FROM_TS, TO_TS)
        edited["query"]["bool"]["filter"].append(
            {"term": {"flag.keyword": "SUCCESS"}}
        )
        response = self._execute(plan, edited_query=json.dumps(edited))
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertNotEqual(body["query_hash"], plan["query_hash"])
        self.assertEqual(
            body["query_hash"], hash_query(Dialect.DSL, body["query_text"])
        )
        self.assertIn("flag.keyword", body["query_text"])

    def test_edited_query_rejected_by_evaluator_is_audited(self) -> None:
        plan = self._plan()
        edited = _base_query(FROM_TS, TO_TS)
        edited["query"]["bool"]["filter"].append(
            {"term": {"flag.keyword": "SUCCESS"}}
        )

        class RevisingProvider(FakeProvider):
            def generate_json(self, prompt, schema=None, *, temperature=None, timeout=None):
                return {
                    "verdict": "revise",
                    "confidence": 0.9,
                    "issues": [
                        {
                            "category": "metric_mismatch",
                            "severity": "blocker",
                            "evidence_question": "How many successful transactions?",
                            "evidence_query_path": "query.bool.filter",
                            "fix": "Count only successful transactions.",
                        }
                    ],
                }

        self.service._provider_factory = lambda cfg: RevisingProvider(cfg)
        response = self._execute(plan, edited_query=json.dumps(edited))
        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn("evaluator", response.json())
        runs = self.service.recent_runs(5)
        self.assertEqual(runs[0]["executed"], 0)
        self.assertIn("Evaluator rejected", runs[0]["error"])

    def test_feedback_is_recorded(self) -> None:
        plan = self._plan()
        body = self._execute(plan).json()
        response = self.client.post(
            "/api/feedback",
            json={"run_id": body["run_id"], "rating": 1, "comment": "useful"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["ok"])

    def test_plan_hash_is_stable_across_formatting(self) -> None:
        body = {"query": {"match_all": {}}, "size": 0}
        compact = json.dumps(body, separators=(",", ":"))
        pretty = json.dumps(body, indent=2)
        self.assertEqual(
            hash_query(Dialect.DSL, compact), hash_query(Dialect.DSL, pretty)
        )


class SchemaAndLogTests(ApiTestBase):
    def test_schema_discover_uses_fake_client(self) -> None:
        response = self.client.post("/api/schema/discover")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["index"], "xp2p_logging_unique_txn")
        self.assertEqual(body["counts"]["date"], 1)
        self.assertIn("transaction_datetime", body["fields"]["date"])

    def test_logs_endpoint_returns_text(self) -> None:
        response = self.client.get("/api/logs?lines=10")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("text", response.json())


class ConversationApiTests(ApiTestBase):
    def _new_conversation(self, title="Support triage"):
        response = self.client.post(
            "/api/conversations", json={"title": title}
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["conversation"]

    def test_conversation_crud(self) -> None:
        conversation = self._new_conversation()
        conversation_id = conversation["id"]

        listing = self.client.get("/api/conversations").json()["conversations"]
        self.assertEqual(listing[0]["id"], conversation_id)

        detail = self.client.get(f"/api/conversations/{conversation_id}")
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["messages"], [])

        renamed = self.client.patch(
            f"/api/conversations/{conversation_id}", json={"title": "Ops weekly"}
        )
        self.assertEqual(renamed.status_code, 200, renamed.text)
        self.assertEqual(renamed.json()["conversation"]["title"], "Ops weekly")

        deleted = self.client.delete(f"/api/conversations/{conversation_id}")
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(
            self.client.get(f"/api/conversations/{conversation_id}").status_code, 404
        )

    def test_plan_requires_existing_conversation(self) -> None:
        response = self.client.post(
            "/api/plan",
            json={
                "question": "How many?",
                "from_ts": FROM_TS,
                "to_ts": TO_TS,
                "conversation_id": "conv_missing",
            },
        )
        self.assertEqual(response.status_code, 404, response.text)

    def test_plan_without_conversation_stores_no_messages(self) -> None:
        plan = self._plan()
        self.assertIsNone(plan["conversation_id"])
        self.assertIsNone(plan["user_message_id"])
        self.assertEqual(self.client.get("/api/conversations").json()["conversations"], [])

    def test_multi_turn_rewrite_is_recorded(self) -> None:
        conversation = self._new_conversation()
        conversation_id = conversation["id"]
        first = self.client.post(
            "/api/plan",
            json={
                "question": "How many successful transactions?",
                "from_ts": FROM_TS,
                "to_ts": TO_TS,
                "conversation_id": conversation_id,
            },
        )
        self.assertEqual(first.status_code, 200, first.text)
        first_plan = first.json()
        self.assertEqual(first_plan["question"], "How many successful transactions?")
        self.assertEqual(first_plan["original_question"], "How many successful transactions?")
        self.assertFalse(first_plan["rewrite"])

        second = self.client.post(
            "/api/plan",
            json={
                "question": "How many of them failed?",
                "from_ts": FROM_TS,
                "to_ts": TO_TS,
                "conversation_id": conversation_id,
            },
        )
        self.assertEqual(second.status_code, 200, second.text)
        plan = second.json()
        self.assertEqual(plan["question"], "How many failed transactions?")
        self.assertEqual(plan["original_question"], "How many of them failed?")
        self.assertTrue(plan["rewrite"]["rewritten"])
        self.assertEqual(plan["rewrite"]["history_turns"], 2)
        self.assertIsInstance(plan["user_message_id"], int)

        messages = self.client.get(
            f"/api/conversations/{conversation_id}"
        ).json()["messages"]
        self.assertEqual(len(messages), 4)
        user_turn = messages[2]
        self.assertEqual(user_turn["role"], "user")
        self.assertEqual(user_turn["content"], "How many of them failed?")
        self.assertEqual(
            user_turn["metadata"]["standalone_question"],
            "How many failed transactions?",
        )
        self.assertEqual(messages[3]["role"], "assistant")
        self.assertEqual(messages[3]["metadata"]["plan_id"], plan["plan_id"])

        executed = self._execute(plan)
        self.assertEqual(executed.status_code, 200, executed.text)
        runs = self.service.recent_runs(5)
        self.assertEqual(runs[0]["conversation_id"], conversation_id)
        self.assertEqual(runs[0]["original_question"], "How many of them failed?")
        self.assertEqual(runs[0]["question"], "How many failed transactions?")

    def test_execution_appends_result_message(self) -> None:
        conversation = self._new_conversation()
        conversation_id = conversation["id"]
        plan = self.client.post(
            "/api/plan",
            json={
                "question": "How many successful transactions?",
                "from_ts": FROM_TS,
                "to_ts": TO_TS,
                "conversation_id": conversation_id,
            },
        ).json()
        executed = self._execute(plan)
        self.assertEqual(executed.status_code, 200, executed.text)

        messages = self.client.get(
            f"/api/conversations/{conversation_id}"
        ).json()["messages"]
        self.assertEqual(len(messages), 3)
        result = messages[-1]
        self.assertEqual(result["role"], "assistant")
        self.assertEqual(result["metadata"]["kind"], "result")
        self.assertEqual(
            result["metadata"]["run_id"], executed.json()["run_id"]
        )
        self.assertEqual(result["content"], "Two successful transactions.")

    def test_regeneration_replaces_turn_tail(self) -> None:
        conversation = self._new_conversation()
        conversation_id = conversation["id"]
        body = {
            "question": "How many successful transactions?",
            "from_ts": FROM_TS,
            "to_ts": TO_TS,
            "conversation_id": conversation_id,
        }
        plan = self.client.post("/api/plan", json=body).json()
        regenerated = self.client.post(
            "/api/plan",
            json={**body, "feedback": "break it down by partner"},
        )
        self.assertEqual(regenerated.status_code, 200, regenerated.text)
        messages = self.client.get(
            f"/api/conversations/{conversation_id}"
        ).json()["messages"]
        self.assertEqual(len(messages), 4)
        previous_turn_id = regenerated.json()["user_message_id"]

        retry = self.client.post(
            "/api/plan",
            json={
                **body,
                "feedback": "use receiving partner",
                "replace_message_id": previous_turn_id,
            },
        )
        self.assertEqual(retry.status_code, 200, retry.text)
        messages = self.client.get(
            f"/api/conversations/{conversation_id}"
        ).json()["messages"]
        self.assertEqual(len(messages), 4)
        self.assertEqual(
            messages[2]["metadata"]["feedback"], "use receiving partner"
        )
        self.assertNotEqual(messages[2]["metadata"]["plan_id"], plan["plan_id"])


class LookupApiTests(ApiTestBase):
    def test_suggest_detects_field_and_kind(self) -> None:
        response = self.client.post(
            "/api/lookup/suggest", json={"value": "1234567890"}
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["kind"], "numeric_id")
        self.assertEqual(body["value"], "1234567890")
        self.assertTrue(len(body["candidates"]) > 0)
        fields = [item["field"] for item in body["candidates"]]
        self.assertIn("mfs_transaction_id", fields)

    def test_suggest_email_and_phone(self) -> None:
        email = self.client.post(
            "/api/lookup/suggest", json={"value": "user@example.com"}
        )
        self.assertEqual(email.status_code, 200, email.text)
        self.assertEqual(email.json()["kind"], "email")

        phone = self.client.post(
            "/api/lookup/suggest", json={"value": "+256 712 345 678"}
        )
        self.assertEqual(phone.status_code, 200, phone.text)
        self.assertEqual(phone.json()["kind"], "phone")

    def test_suggest_rejects_empty_value(self) -> None:
        response = self.client.post("/api/lookup/suggest", json={"value": "   "})
        self.assertEqual(response.status_code, 422, response.text)

    def test_lookup_builds_bounded_plan(self) -> None:
        response = self.client.post(
            "/api/lookup",
            json={
                "value": "1234567890",
                "from_ts": FROM_TS,
                "to_ts": TO_TS,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        plan = response.json()
        self.assertEqual(plan["dialect"], "dsl")
        self.assertTrue(plan["ready"])
        self.assertEqual(plan["original_question"], "1234567890")
        self.assertIn("mfs_transaction_id", plan["query_text"])
        body = json.loads(plan["query_text"])
        self.assertLessEqual(body["size"], 20)
        self.assertEqual(body["sort"][0]["transaction_datetime"]["order"], "desc")
        self.assertEqual(len(plan["query_hash"]), 64)

    def test_lookup_with_explicit_field(self) -> None:
        response = self.client.post(
            "/api/lookup",
            json={
                "value": "1234567890",
                "field": "third_party_trans_id.keyword",
                "from_ts": FROM_TS,
                "to_ts": TO_TS,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("third_party_trans_id.keyword", response.json()["query_text"])

    def test_lookup_rejects_unknown_field(self) -> None:
        response = self.client.post(
            "/api/lookup",
            json={
                "value": "1234567890",
                "field": "not_a_field",
                "from_ts": FROM_TS,
                "to_ts": TO_TS,
            },
        )
        self.assertEqual(response.status_code, 422, response.text)

    def test_lookup_requires_existing_conversation(self) -> None:
        response = self.client.post(
            "/api/lookup",
            json={
                "value": "1234567890",
                "from_ts": FROM_TS,
                "to_ts": TO_TS,
                "conversation_id": "conv_missing",
            },
        )
        self.assertEqual(response.status_code, 404, response.text)

    def test_lookup_plan_uses_same_approval_flow(self) -> None:
        plan = self.client.post(
            "/api/lookup",
            json={
                "value": "1234567890",
                "from_ts": FROM_TS,
                "to_ts": TO_TS,
            },
        ).json()
        denied = self._execute(plan, approved=False)
        self.assertEqual(denied.status_code, 403, denied.text)

        mismatch = self._execute(plan, query_hash="0" * 64)
        self.assertEqual(mismatch.status_code, 409, mismatch.text)

        executed = self._execute(plan)
        self.assertEqual(executed.status_code, 200, executed.text)
        self.assertEqual(len(executed.json()["records"]), 2)

    def test_lookup_in_conversation_records_messages(self) -> None:
        created = self.client.post(
            "/api/conversations", json={"title": "Lookup chat"}
        )
        self.assertEqual(created.status_code, 201, created.text)
        conversation_id = created.json()["conversation"]["id"]

        response = self.client.post(
            "/api/lookup",
            json={
                "value": "1234567890",
                "from_ts": FROM_TS,
                "to_ts": TO_TS,
                "conversation_id": conversation_id,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["conversation_id"], conversation_id)
        messages = self.client.get(
            f"/api/conversations/{conversation_id}"
        ).json()["messages"]
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0]["role"], "user")
        self.assertEqual(messages[0]["content"], "1234567890")
        self.assertEqual(messages[1]["role"], "assistant")


if __name__ == "__main__":
    unittest.main()
