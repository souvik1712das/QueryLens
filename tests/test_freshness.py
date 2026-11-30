"""Freshness snapshot tests — all ES responses are faked, no live cluster."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from querylens.api.app import create_app
from querylens.api.service import QueryLensService
from querylens.config import AppConfig, ESConfig, ProviderConfig
from querylens.es.client import ESError
from querylens.es.freshness import compute_freshness
from querylens.store.db import AuditStore

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
TIME_FIELD = "transaction_datetime"


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class FakeFreshnessES:
    def __init__(self, *, newest: datetime | None = None, fail: bool = False) -> None:
        self.newest = newest
        self.fail = fail
        self.bodies: list[dict] = []

    def search(self, index, body):
        self.bodies.append(body)
        if self.fail:
            raise ESError("connection refused", status=503)
        return {
            "hits": {"total": {"value": 100}},
            "aggregations": {
                "newest": {
                    "value": _iso(self.newest) if self.newest else None
                },
                "oldest": {"value": _iso(NOW - timedelta(days=3))},
                "recent": {"doc_count": 12},
                "rate_window": {"doc_count": 60},
            },
        }

    def capabilities(self):
        from querylens.es.client import ESCapabilities
        return ESCapabilities(version="8.14.3", esql_available=True)

    def health(self):
        return {"version": {"number": "8.14.3"}}

    def mapping(self, index):
        return {}


class FreshnessUnitTests(unittest.TestCase):
    def test_fresh_snapshot(self) -> None:
        client = FakeFreshnessES(newest=NOW - timedelta(minutes=3))
        snapshot = compute_freshness(
            client, "idx", TIME_FIELD, now=NOW, fresh_minutes=15, stale_minutes=120
        )
        self.assertEqual(snapshot.status, "fresh")
        self.assertAlmostEqual(snapshot.age_seconds, 180, delta=2)
        self.assertEqual(snapshot.docs_last_5m, 12)
        self.assertEqual(snapshot.docs_last_1h, 60)
        self.assertEqual(snapshot.rate_per_minute, 1.0)
        self.assertEqual(snapshot.docs_total, 100)
        self.assertEqual(snapshot.time_field, TIME_FIELD)
        self.assertIn("fresh", snapshot.message.lower())

    def test_aging_snapshot(self) -> None:
        client = FakeFreshnessES(newest=NOW - timedelta(minutes=45))
        snapshot = compute_freshness(
            client, "idx", TIME_FIELD, now=NOW, fresh_minutes=15, stale_minutes=120
        )
        self.assertEqual(snapshot.status, "aging")
        self.assertIn("slowing", snapshot.message)

    def test_stale_snapshot(self) -> None:
        client = FakeFreshnessES(newest=NOW - timedelta(hours=5))
        snapshot = compute_freshness(
            client, "idx", TIME_FIELD, now=NOW, fresh_minutes=15, stale_minutes=120
        )
        self.assertEqual(snapshot.status, "stale")
        self.assertIn("stale", snapshot.message)

    def test_empty_index_is_unknown(self) -> None:
        client = FakeFreshnessES(newest=None)
        snapshot = compute_freshness(
            client, "idx", TIME_FIELD, now=NOW, fresh_minutes=15, stale_minutes=120
        )
        self.assertEqual(snapshot.status, "unknown")
        self.assertIsNone(snapshot.newest_at)

    def test_es_error_is_unavailable(self) -> None:
        client = FakeFreshnessES(fail=True)
        snapshot = compute_freshness(
            client, "idx", TIME_FIELD, now=NOW, fresh_minutes=15, stale_minutes=120
        )
        self.assertEqual(snapshot.status, "unavailable")
        self.assertIn("Could not read", snapshot.message)

    def test_missing_time_field_is_unavailable(self) -> None:
        client = FakeFreshnessES(newest=NOW)
        snapshot = compute_freshness(client, "idx", "", now=NOW)
        self.assertEqual(snapshot.status, "unavailable")
        self.assertEqual(client.bodies, [])

    def test_search_body_is_bounded(self) -> None:
        client = FakeFreshnessES(newest=NOW)
        compute_freshness(client, "idx", TIME_FIELD, now=NOW)
        body = client.bodies[0]
        self.assertEqual(body["size"], 0)
        self.assertIn("newest", body["aggs"])
        self.assertIn("recent", body["aggs"])
        self.assertIn("rate_window", body["aggs"])

    def test_to_dict_is_json_ready(self) -> None:
        client = FakeFreshnessES(newest=NOW - timedelta(minutes=2))
        payload = compute_freshness(client, "idx", TIME_FIELD, now=NOW).to_dict()
        self.assertEqual(payload["status"], "fresh")
        self.assertIsInstance(payload["age_seconds"], float)
        self.assertIsInstance(payload["rate_per_minute"], float)


class FreshnessApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db_path = Path(self.tmp.name) / "audit.db"
        config = AppConfig(
            provider=ProviderConfig(model="fake-model"),
            es=ESConfig(),
            db_path=db_path,
        )
        self.service = QueryLensService(
            config,
            provider_factory=lambda cfg: object(),
            es_factory=lambda cfg: FakeFreshnessES(
                newest=datetime.now(timezone.utc) - timedelta(minutes=2)
            ),
            audit_store=AuditStore(db_path),
        )
        self.client = TestClient(create_app(self.service))
        self.addCleanup(self.client.close)
        self.client.put(
            "/api/settings", json={"es_host": "http://es.local:9200"}
        )

    def test_freshness_disconnected(self) -> None:
        response = self.client.get("/api/freshness")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "unavailable")

    def test_freshness_after_connect(self) -> None:
        connected = self.client.post("/api/es/test")
        self.assertEqual(connected.status_code, 200, connected.text)
        response = self.client.get("/api/freshness")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "fresh")
        self.assertEqual(body["index"], "xp2p_logging_unique_txn")

    def test_refresh_bypasses_cache(self) -> None:
        self.client.post("/api/es/test")
        first = self.client.get("/api/freshness").json()
        second = self.client.get("/api/freshness?refresh=true").json()
        self.assertEqual(first["status"], second["status"])
        self.assertGreaterEqual(second["checked_at"], first["checked_at"])


if __name__ == "__main__":
    unittest.main()
