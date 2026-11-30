"""Tests for durable conversation and message storage."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from querylens.store.conversations import ConversationStore


class ConversationStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "conversations.db"
        self.store = ConversationStore(self.path, max_messages=4, max_conversations=2)

    def test_create_and_get(self) -> None:
        conversation = self.store.create("Support triage")
        self.assertTrue(conversation.id.startswith("conv_"))
        fetched = self.store.get(conversation.id)
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched.title, "Support triage")
        self.assertEqual(fetched.message_count, 0)

    def test_rename_and_delete(self) -> None:
        conversation = self.store.create()
        self.assertIsNotNone(self.store.rename(conversation.id, "Ops weekly"))
        self.assertEqual(self.store.get(conversation.id).title, "Ops weekly")
        self.assertTrue(self.store.delete(conversation.id))
        self.assertIsNone(self.store.get(conversation.id))
        self.assertFalse(self.store.delete(conversation.id))

    def test_messages_are_chronological_with_metadata(self) -> None:
        conversation = self.store.create()
        first = self.store.add_message(
            conversation.id, "user", "How many failed?", {"intent": "count"}
        )
        second = self.store.add_message(
            conversation.id, "assistant", "Planned DSL query — Count of records"
        )
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        messages = self.store.messages(conversation.id)
        self.assertEqual([m.id for m in messages], [first.id, second.id])
        self.assertEqual(messages[0].metadata, {"intent": "count"})
        self.assertEqual(messages[1].metadata, {})

    def test_turns_are_prompt_ready(self) -> None:
        conversation = self.store.create()
        self.store.add_message(conversation.id, "user", "How many failed?")
        self.store.add_message(conversation.id, "assistant", "Planned a query")
        turns = self.store.turns(conversation.id)
        self.assertEqual([turn["role"] for turn in turns], ["user", "assistant"])
        self.assertEqual(turns[0]["content"], "How many failed?")

    def test_delete_from_removes_tail(self) -> None:
        conversation = self.store.create()
        ids = [
            self.store.add_message(conversation.id, "user", f"question {i}").id
            for i in range(3)
        ]
        self.assertTrue(self.store.delete_from(conversation.id, ids[1]))
        self.assertEqual(
            [m.content for m in self.store.messages(conversation.id)], ["question 0"]
        )
        self.assertFalse(self.store.delete_from(conversation.id, 99999))

    def test_message_cap_keeps_most_recent(self) -> None:
        conversation = self.store.create()
        for i in range(7):
            self.store.add_message(conversation.id, "user", f"question {i}")
        messages = self.store.messages(conversation.id)
        self.assertEqual(len(messages), 4)
        self.assertEqual(
            [m.content for m in messages],
            ["question 3", "question 4", "question 5", "question 6"],
        )

    def test_conversation_cap_and_cascade_delete(self) -> None:
        first = self.store.create("one")
        second = self.store.create("two")
        self.store.add_message(second.id, "user", "keep me")
        third = self.store.create("three")
        remaining = {item.id for item in self.store.list()}
        self.assertNotIn(first.id, remaining)
        self.assertIn(second.id, remaining)
        self.assertIn(third.id, remaining)
        # Cascade must remove messages, not leave orphans behind.
        self.assertTrue(self.store.delete(second.id))
        self.assertEqual(self.store.messages(second.id), [])

    def test_pruning_is_deterministic_when_timestamps_tie(self) -> None:
        # SQLite can tie on an ISO timestamp inside a tight loop; the rowid
        # tie-breaker must keep the two most recently inserted chats.
        from unittest.mock import patch

        with patch(
            "querylens.store.conversations._now",
            return_value="2026-01-01T00:00:00+00:00",
        ):
            first = self.store.create("one")
            second = self.store.create("two")
            third = self.store.create("three")
        remaining = {item.id for item in self.store.list()}
        self.assertNotIn(first.id, remaining)
        self.assertIn(second.id, remaining)
        self.assertIn(third.id, remaining)

    def test_messages_for_unknown_conversation_are_not_written(self) -> None:
        self.assertIsNone(self.store.add_message("conv_missing", "user", "hello"))

    def test_invalid_role_is_rejected(self) -> None:
        conversation = self.store.create()
        with self.assertRaises(ValueError):
            self.store.add_message(conversation.id, "tool", "nope")


if __name__ == "__main__":
    unittest.main()
