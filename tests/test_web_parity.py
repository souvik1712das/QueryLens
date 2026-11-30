"""Web client ↔ API contract parity checks.

No Ollama, no Elasticsearch, and no browser are involved. These tests keep the
FastAPI/React client honest against the golden-question and HITL suites by:

* replaying every golden question through ``/api/plan`` and asserting the
  response satisfies the TypeScript ``PlanResponse`` declaration;
* checking that every ``/api`` path used by ``web/src/api.ts`` exists on the
  FastAPI app;
* checking the HITL request/response fields the web client sends and reads;
* checking that the web client consumes the hash-mismatch detail key returned
  by the HITL error contract instead of blindly adopting a server hash.
"""

from __future__ import annotations

import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from querylens.api.app import create_app
from querylens.api.service import ApiError, QueryLensService
from querylens.config import AppConfig, ESConfig, ProviderConfig
from querylens.store.db import AuditStore
from tests.eval.run_eval import DEFAULT_QUESTIONS, load_questions
from tests.test_api import FakeES, FakePipeline, FakeProvider, FROM_TS, TO_TS

WEB_SRC = Path(__file__).resolve().parents[1] / "web" / "src"
API_TS = WEB_SRC / "api.ts"
TYPES_TS = WEB_SRC / "types.ts"
APP_TSX = WEB_SRC / "App.tsx"

REFERENCE = datetime(2026, 11, 10, 8, 15, tzinfo=timezone.utc)


# ── tiny TypeScript readers ──────────────────────────────────────────────────


def _ts_text(path: Path) -> str:
    if not path.is_file():
        raise AssertionError(f"Web client source is missing: {path}")
    return path.read_text(encoding="utf-8")


def _interface_fields(source: str, name: str) -> set[str]:
    """Top-level field names of a TypeScript ``interface`` declaration."""
    match = re.search(rf"\binterface\s+{re.escape(name)}\s*\{{", source)
    if match is None:
        raise AssertionError(f"interface {name} not found in web client types")
    depth = 1
    line_start = match.end()
    fields: set[str] = set()
    for index in range(match.end(), len(source)):
        char = source[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                line = source[line_start:index].strip()
                found = re.match(r"([A-Za-z_][A-Za-z0-9_]*)\??\s*:", line)
                if found:
                    fields.add(found.group(1))
                break
        elif char == "\n" and depth == 1:
            line = source[line_start:index].strip()
            found = re.match(r"([A-Za-z_][A-Za-z0-9_]*)\??\s*:", line)
            if found:
                fields.add(found.group(1))
            line_start = index + 1
    return fields


def _web_api_paths(source: str) -> set[str]:
    """Normalize literal and template-literal /api paths used by api.ts."""
    literals = re.findall(r"`(/api/[^`]*)`", source)
    literals += re.findall(r"[\"'](/api/[^\"']*)[\"']", source)
    paths: set[str] = set()
    for raw in literals:
        # Stop before query strings and template substitutions, then turn any
        # remaining dynamic segment into the FastAPI path parameter form.
        path = raw.split("${", 1)[0].split("?", 1)[0]
        path = re.sub(r"\$\{[^}]*\}", "{id}", path)
        paths.add(path.rstrip("/") or "/api")
    return paths


def _route_key(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "{id}", path).rstrip("/")


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


class ParityPipeline(FakePipeline):
    """FakePipeline that records the kwargs the API hands to the pipeline."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.plan_kwargs: dict[str, Any] = {}

    def plan(self, question: str, **kwargs: Any):  # type: ignore[no-untyped-def]
        self.plan_kwargs = kwargs
        return super().plan(question, **kwargs)


def _build_client(tmp: Path) -> tuple[TestClient, QueryLensService]:
    db_path = tmp / "audit.db"
    config = AppConfig(
        provider=ProviderConfig(model="fake-model"),
        es=ESConfig(),
        db_path=db_path,
    )
    service = QueryLensService(
        config,
        provider_factory=FakeProvider,
        es_factory=lambda cfg: FakeES(),
        pipeline_factory=ParityPipeline,
        audit_store=AuditStore(db_path),
    )
    client = TestClient(create_app(service))
    client.put(
        "/api/settings",
        json={
            "model": "fake-model",
            "es_host": "http://es.local:9200",
            "index": "xp2p_logging_unique_txn",
        },
    )
    client.post("/api/es/test")
    return client, service


class WebApiSurfaceTests(unittest.TestCase):
    """The web client may only call endpoints the API actually exposes."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.api_source = _ts_text(API_TS)
        cls.types_source = _ts_text(TYPES_TS)
        cls.app_source = _ts_text(APP_TSX)
        with tempfile.TemporaryDirectory() as tmp:
            client, _ = _build_client(Path(tmp))
            cls.routes = {
                _route_key(str(route.path))
                for route in client.app.routes
                if str(route.path).startswith("/api")
            }
            client.close()

    def test_web_paths_exist_on_api(self) -> None:
        paths = _web_api_paths(self.api_source)
        self.assertTrue(paths, "no /api paths found in web/src/api.ts")
        unknown = sorted(path for path in paths if _route_key(path) not in self.routes)
        self.assertEqual(unknown, [], f"web client calls endpoints the API lacks: {unknown}")

    def test_core_endpoints_are_used_by_web_client(self) -> None:
        paths = _web_api_paths(self.api_source)
        for path in {
            "/api/settings",
            "/api/models",
            "/api/presets",
            "/api/freshness",
            "/api/plan",
            "/api/execute",
            "/api/lookup",
            "/api/lookup/suggest",
            "/api/conversations",
            "/api/canvas",
            "/api/feedback",
        }:
            self.assertIn(path, paths, f"web client never calls {path}")

    def test_execute_request_matches_hitl_contract(self) -> None:
        fields = _interface_fields(self.api_source, "ExecuteRequest")
        self.assertIn("plan_id", fields)
        self.assertIn("query_hash", fields)
        self.assertIn("approved", fields)
        self.assertIn("edited_query", fields)
        self.assertIn("interpret", fields)
        self.assertIn('"/api/execute"', self.api_source)
        # The web client always sends the explicit approval flag; approval is
        # never inferred from a click in the browser alone.
        match = re.search(r"approved:\s*(true|false)", self.app_source)
        self.assertEqual(match.group(1) if match else None, "true")

    def test_plan_and_lookup_request_fields(self) -> None:
        plan_fields = _interface_fields(self.api_source, "PlanRequest")
        self.assertTrue(
            {"question", "from_ts", "to_ts", "conversation_id"} <= plan_fields
        )
        lookup_fields = _interface_fields(self.api_source, "LookupRequest")
        self.assertTrue(
            {"value", "from_ts", "to_ts", "conversation_id"} <= lookup_fields
        )

    def test_hash_mismatch_detail_is_consumed_by_web_client(self) -> None:
        # The HITL contract returns `expected_hash` on a 409 mismatch. The web
        # client must surface that key and must not silently adopt a hash sent
        # by the server, which would approve a query the user never reviewed.
        self.assertIn("expected_hash", self.app_source)
        self.assertNotIn("details.query_hash", self.app_source)
        self.assertIn("Regenerate", self.app_source)


class GoldenQuestionParityTests(unittest.TestCase):
    """Every golden question is plan-able through the web client's API."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.client, self.service = _build_client(Path(self.tmp.name))
        self.addCleanup(self.client.close)
        self.plan_fields = _interface_fields(_ts_text(TYPES_TS), "PlanResponse")
        self.execute_fields = _interface_fields(_ts_text(TYPES_TS), "ExecuteResponse")

    def _plan_payload(self, spec: dict[str, Any]) -> dict[str, Any]:
        window = int(spec.get("window_minutes") or 1440)
        payload: dict[str, Any] = {
            "question": str(spec["question"]),
            "from_ts": _iso(REFERENCE - timedelta(minutes=window)),
            "to_ts": _iso(REFERENCE),
        }
        pinned = str(spec.get("dialect") or "").strip().lower()
        if pinned and pinned != "auto":
            payload["dialect"] = pinned
        return payload

    def test_all_golden_questions_match_plan_response_type(self) -> None:
        questions = load_questions(DEFAULT_QUESTIONS)
        self.assertEqual(len(questions), 11)
        for spec in questions:
            with self.subTest(id=spec["id"]):
                response = self.client.post("/api/plan", json=self._plan_payload(spec))
                self.assertEqual(response.status_code, 200, response.text)
                plan = response.json()
                missing = sorted(self.plan_fields - set(plan))
                self.assertEqual(missing, [], f"{spec['id']}: missing {missing}")
                self.assertTrue(plan["plan_id"].startswith("pln_"))
                self.assertEqual(len(plan["query_hash"]), 64)
                self.assertIsInstance(plan["ready"], bool)
                self.assertIsInstance(plan["rewrite"], (dict, type(None)))
                self.assertIsInstance(plan["evaluator"], dict)
                self.assertIsInstance(plan["validation"], dict)
                self.assertIsInstance(plan["risk"], dict)

    def test_pinned_dialects_reach_pipeline_from_web_request(self) -> None:
        for spec in load_questions(DEFAULT_QUESTIONS):
            pinned = str(spec.get("dialect") or "").strip().lower()
            if not pinned or pinned == "auto":
                continue
            with self.subTest(id=spec["id"]):
                ParityPipeline.instances.clear()
                response = self.client.post("/api/plan", json=self._plan_payload(spec))
                self.assertEqual(response.status_code, 200, response.text)
                pipeline = ParityPipeline.instances[-1]
                self.assertEqual(
                    pipeline.plan_kwargs["dialect_preference"].value, pinned
                )

    def test_golden_questions_fit_web_plan_request_bounds(self) -> None:
        for spec in load_questions(DEFAULT_QUESTIONS):
            with self.subTest(id=spec["id"]):
                payload = self._plan_payload(spec)
                self.assertLessEqual(len(payload["question"]), 4000)
                self.assertLess(payload["from_ts"], payload["to_ts"])

    def test_execute_response_type_matches_api(self) -> None:
        plan = self.client.post(
            "/api/plan",
            json={
                "question": "How many successful transactions?",
                "from_ts": FROM_TS,
                "to_ts": TO_TS,
            },
        ).json()
        response = self.client.post(
            "/api/execute",
            json={
                "plan_id": plan["plan_id"],
                "query_hash": plan["query_hash"],
                "approved": True,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        missing = sorted(self.execute_fields - set(response.json()))
        self.assertEqual(missing, [], f"ExecuteResponse missing {missing}")


class HITLErrorParityTests(unittest.TestCase):
    """Web-visible HITL error payloads keep their documented shape."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.client, self.service = _build_client(Path(self.tmp.name))
        self.addCleanup(self.client.close)
        self.plan = self.client.post(
            "/api/plan",
            json={
                "question": "How many successful transactions?",
                "from_ts": FROM_TS,
                "to_ts": TO_TS,
            },
        ).json()

    def test_denial_detail_carries_plan_id(self) -> None:
        response = self.client.post(
            "/api/execute",
            json={
                "plan_id": self.plan["plan_id"],
                "query_hash": self.plan["query_hash"],
                "approved": False,
            },
        )
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(response.json()["plan_id"], self.plan["plan_id"])

    def test_hash_mismatch_detail_uses_expected_hash_key(self) -> None:
        response = self.client.post(
            "/api/execute",
            json={
                "plan_id": self.plan["plan_id"],
                "query_hash": "0" * 64,
                "approved": True,
            },
        )
        self.assertEqual(response.status_code, 409, response.text)
        body = response.json()
        self.assertEqual(body["expected_hash"], self.plan["query_hash"])
        self.assertNotIn("query_hash", body)

    def test_unready_plan_returns_actionable_details(self) -> None:
        plan = self.client.post(
            "/api/plan",
            json={
                "question": "How many successful transactions?",
                "from_ts": FROM_TS,
                "to_ts": TO_TS,
            },
        ).json()
        # `ready` is derived from the plan fields; force it false the same way
        # the pipeline does when generation or validation failed.
        self.service._plans[plan["plan_id"]].plan.error = "forced not-ready plan"
        response = self.client.post(
            "/api/execute",
            json={
                "plan_id": plan["plan_id"],
                "query_hash": plan["query_hash"],
                "approved": True,
            },
        )
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("evaluator", response.json())
        self.assertIn("validation", response.json())

    def test_api_error_details_are_flat_json(self) -> None:
        error = ApiError(409, "mismatch", expected_hash="a" * 64)
        self.assertEqual(error.details, {"expected_hash": "a" * 64})


if __name__ == "__main__":
    unittest.main()
