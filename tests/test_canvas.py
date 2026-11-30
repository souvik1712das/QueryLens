"""Persistent canvas tests — store bounds and API contract.

Everything uses a temporary SQLite database; no Elasticsearch or Ollama calls
are made. The tests also assert that only compact summaries are stored.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from querylens.api.app import create_app
from querylens.api.service import QueryLensService
from querylens.config import AppConfig, ESConfig, ProviderConfig
from querylens.store.canvas import (
    MAX_ITEMS_PER_CONVERSATION,
    MAX_SERIES_POINTS,
    CanvasStore,
)
from querylens.store.conversations import ConversationStore
from querylens.store.db import AuditStore

SERIES = [
    {"label": "MTN", "value": 120},
    {"label": "Airtel", "value": 75},
    {"label": "Other", "value": 5},
]


class CanvasStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "audit.db"
        self.conversations = ConversationStore(self.db)
        self.canvas = CanvasStore(self.db, max_items=3)
        self.conversation = self.conversations.create("Canvas chat")
        self.conversation_id = self.conversation.id

    def _add(self, title: str = "Failed transactions") -> str:
        item = self.canvas.add(
            self.conversation_id,
            kind="chart",
            title=title,
            subtitle="Last hour · by partner",
            answer="MTN led with 120 failures.",
            headline="200 failures",
            series=SERIES,
            source_run_id=42,
        )
        assert item is not None
        return item.id

    def test_add_and_list_round_trip(self) -> None:
        item_id = self._add()
        items = self.canvas.list(self.conversation_id)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item.id, item_id)
        self.assertEqual(item.kind, "chart")
        self.assertEqual(item.title, "Failed transactions")
        self.assertEqual(item.subtitle, "Last hour · by partner")
        self.assertEqual(item.headline, "200 failures")
        self.assertEqual(item.source_run_id, 42)
        self.assertEqual(item.series, SERIES)
        self.assertTrue(item.created_at)

    def test_missing_conversation_returns_none(self) -> None:
        item = self.canvas.add(
            "conv_missing", kind="kpi", title="Nope"
        )
        self.assertIsNone(item)

    def test_invalid_kind_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.canvas.add(self.conversation_id, kind="raw", title="Nope")

    def test_empty_title_returns_none(self) -> None:
        self.assertIsNone(
            self.canvas.add(self.conversation_id, kind="kpi", title="  ")
        )

    def test_series_is_bounded(self) -> None:
        long_series = [
            {"label": f"label-{i}", "value": i} for i in range(50)
        ]
        item = self.canvas.add(
            self.conversation_id, kind="chart", title="Wide", series=long_series
        )
        assert item is not None
        self.assertEqual(len(item.series), MAX_SERIES_POINTS)

    def test_fields_are_bounded(self) -> None:
        item = self.canvas.add(
            self.conversation_id,
            kind="chart",
            title="x" * 500,
            subtitle="y" * 500,
            answer="z" * 2000,
            headline="h" * 500,
            series=[{"label": "l" * 500, "value": "v" * 500}],
        )
        assert item is not None
        self.assertEqual(len(item.title), 120)
        self.assertEqual(len(item.subtitle), 240)
        self.assertEqual(len(item.answer), 600)
        self.assertEqual(len(item.headline), 80)
        self.assertEqual(len(item.series[0]["label"]), 120)
        self.assertEqual(len(item.series[0]["value"]), 120)

    def test_invalid_series_points_are_dropped(self) -> None:
        item = self.canvas.add(
            self.conversation_id,
            kind="chart",
            title="Clean",
            series=[
                {"label": "", "value": 1},
                {"label": "ok", "value": {"nested": "object"}},
                "not a dict",
                {"label": "valid", "value": 2},
            ],
        )
        assert item is not None
        self.assertEqual(item.series, [{"label": "valid", "value": 2}])

    def test_item_cap_keeps_newest(self) -> None:
        cap = self.canvas.max_items
        for index in range(cap + 2):
            self._add(f"Card {index}")
        items = self.canvas.list(self.conversation_id)
        self.assertEqual(len(items), cap)
        self.assertEqual(items[-1].title, f"Card {cap + 1}")

    def test_delete_and_clear(self) -> None:
        first = self._add("First")
        second = self._add("Second")
        self.assertTrue(self.canvas.delete(self.conversation_id, first))
        self.assertEqual([item.title for item in self.canvas.list(self.conversation_id)], ["Second"])
        self.assertFalse(self.canvas.delete(self.conversation_id, first))
        self.assertEqual(self.canvas.clear(self.conversation_id), 1)
        self.assertEqual(self.canvas.list(self.conversation_id), [])
        self.assertFalse(self.canvas.delete(self.conversation_id, second))

    def test_conversation_delete_cascades(self) -> None:
        self._add()
        self.assertTrue(self.conversations.delete(self.conversation_id))
        self.assertEqual(self.canvas.list(self.conversation_id), [])

    def test_no_raw_document_fields_are_stored(self) -> None:
        self._add()
        with self.conversations._connect() as connection:  # shares the DB file
            row = connection.execute(
                "SELECT series_json FROM canvas_items LIMIT 1"
            ).fetchone()
        stored = json.loads(str(row["series_json"]))
        self.assertEqual(stored, SERIES)
        # Only label/value keys exist — no ES document payloads.
        for point in stored:
            self.assertEqual(set(point.keys()), {"label", "value"})


class CanvasApiTests(unittest.TestCase):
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
            es_factory=lambda cfg: object(),
            audit_store=AuditStore(db_path),
            conversation_store=ConversationStore(db_path),
            canvas_store=CanvasStore(db_path),
        )
        self.client = TestClient(create_app(self.service))
        self.addCleanup(self.client.close)
        created = self.client.post(
            "/api/conversations", json={"title": "Canvas chat"}
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.conversation_id = created.json()["conversation"]["id"]

    def _payload(self, **overrides):
        payload = {
            "conversation_id": self.conversation_id,
            "kind": "chart",
            "title": "Failures by partner",
            "subtitle": "Last hour",
            "answer": "MTN led with 120 failures.",
            "headline": "200 failures",
            "series": SERIES,
            "source_run_id": 7,
        }
        payload.update(overrides)
        return payload

    def test_empty_canvas(self) -> None:
        response = self.client.get(
            "/api/canvas", params={"conversation_id": self.conversation_id}
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["items"], [])

    def test_pin_list_unpin(self) -> None:
        pinned = self.client.post("/api/canvas", json=self._payload())
        self.assertEqual(pinned.status_code, 201, pinned.text)
        item = pinned.json()["item"]
        self.assertEqual(item["title"], "Failures by partner")
        self.assertEqual(item["series"], SERIES)

        listing = self.client.get(
            "/api/canvas", params={"conversation_id": self.conversation_id}
        ).json()["items"]
        self.assertEqual(len(listing), 1)

        removed = self.client.delete(
            f"/api/canvas/{item['id']}",
            params={"conversation_id": self.conversation_id},
        )
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertEqual(
            self.client.get(
                "/api/canvas", params={"conversation_id": self.conversation_id}
            ).json()["items"],
            [],
        )

    def test_clear_canvas(self) -> None:
        self.client.post("/api/canvas", json=self._payload())
        self.client.post("/api/canvas", json=self._payload(title="Second"))
        response = self.client.delete(
            "/api/canvas", params={"conversation_id": self.conversation_id}
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["cleared"], 2)

    def test_missing_conversation_returns_404(self) -> None:
        response = self.client.get(
            "/api/canvas", params={"conversation_id": "conv_missing"}
        )
        self.assertEqual(response.status_code, 404, response.text)

    def test_missing_item_returns_404(self) -> None:
        response = self.client.delete(
            "/api/canvas/card_missing",
            params={"conversation_id": self.conversation_id},
        )
        self.assertEqual(response.status_code, 404, response.text)

    def test_oversize_api_payload_is_rejected(self) -> None:
        response = self.client.post(
            "/api/canvas",
            json=self._payload(
                title="x" * 500,
                series=[{"label": f"l{i}", "value": i} for i in range(50)],
            ),
        )
        self.assertEqual(response.status_code, 422, response.text)

    def test_valid_api_payload_keeps_all_points(self) -> None:
        response = self.client.post(
            "/api/canvas",
            json=self._payload(
                series=[{"label": f"l{i}", "value": i} for i in range(MAX_SERIES_POINTS)]
            ),
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(len(response.json()["item"]["series"]), MAX_SERIES_POINTS)

    def test_deleting_conversation_removes_canvas(self) -> None:
        self.client.post("/api/canvas", json=self._payload())
        removed = self.client.delete(
            f"/api/conversations/{self.conversation_id}"
        )
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertEqual(
            self.client.get(
                "/api/canvas", params={"conversation_id": self.conversation_id}
            ).status_code,
            404,
        )


if __name__ == "__main__":
    unittest.main()
