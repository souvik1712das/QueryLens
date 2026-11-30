"""Tests for the Docker demo seed script (no Elasticsearch required)."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from querylens.presets import XP2P_PRESET
from scripts.seed_demo import build_documents, build_mapping

NOW = datetime(2026, 11, 10, 8, 15, tzinfo=timezone.utc)


class SeedDemoTests(unittest.TestCase):
    def test_mapping_matches_preset_shape(self):
        mapping = build_mapping()["mappings"]["properties"]
        self.assertEqual(mapping["transaction_datetime"]["type"], "date")
        self.assertEqual(mapping["send_amount"]["type"], "float")
        self.assertEqual(mapping["id"]["type"], "long")
        for field in (
            "flag.keyword",
            "error_code.keyword",
            "sending_partner.keyword",
            "receiving_country.keyword",
            "mfs_transaction_id.keyword",
        ):
            base = field[:-8]
            self.assertIn("keyword", mapping[base]["fields"])

    def test_documents_are_fully_mapped(self):
        mapping = build_mapping()["mappings"]["properties"]
        documents = build_documents(480, now=NOW)
        for document in documents:
            self.assertTrue(
                set(document) <= set(mapping),
                f"unmapped fields: {sorted(set(document) - set(mapping))}",
            )

    def test_documents_cover_statuses_and_lookup(self):
        documents = build_documents(480, now=NOW)
        flags = {document["flag"] for document in documents}
        self.assertEqual(flags, {"Success", "Fail", "Pending", "Cancelled"})
        self.assertIn("1234567890", {d["mfs_transaction_id"] for d in documents})
        self.assertTrue(
            any(d["retry_mfs_transaction_id"] for d in documents if d["flag"] == "Fail")
        )

    def test_recent_window_has_events(self):
        documents = build_documents(480, now=NOW)
        recent = [
            document
            for document in documents
            if datetime.fromisoformat(
                document["transaction_datetime"].replace("Z", "+00:00")
            )
            >= NOW - timedelta(minutes=15)
        ]
        self.assertGreaterEqual(len(recent), 8)
        self.assertIn("Fail", {document["flag"] for document in recent})
        self.assertIn("Success", {document["flag"] for document in recent})
        for document in documents:
            occurred = datetime.fromisoformat(
                document["transaction_datetime"].replace("Z", "+00:00")
            )
            self.assertLessEqual(occurred, NOW)
            self.assertGreaterEqual(occurred, NOW - timedelta(hours=24))

    def test_preset_contract(self):
        self.assertEqual(XP2P_PRESET.index, "xp2p_logging_unique_txn")
        self.assertEqual(XP2P_PRESET.time_field, "transaction_datetime")


if __name__ == "__main__":
    unittest.main()
