"""Tests for follow-up rewrite gating and safe fallback behaviour."""

from __future__ import annotations

import unittest

from querylens.llm.base import LLMError, LLMHealth
from querylens.query.rewrite import needs_rewrite, recent_turns, rewrite_question


class FakeProvider:
    name = "fake"
    model = "fake-model"

    def __init__(self, payload: dict | None = None, error: str | None = None) -> None:
        self.payload = payload or {
            "standalone_question": "How many failed transactions by partner?",
            "used_history": True,
            "reason": "resolved 'them' to failed transactions",
        }
        self.error = error
        self.prompts: list[str] = []

    def generate_json(self, prompt, schema=None, *, temperature=None, timeout=None):
        self.prompts.append(prompt)
        if self.error:
            raise LLMError(self.error)
        return self.payload

    def generate_text(self, prompt, *, temperature=None, timeout=None):
        return ""

    def stream_text(self, prompt, *, temperature=None):
        yield ""

    def list_models(self):
        return [self.model]

    def health(self):
        return LLMHealth(ok=True)


HISTORY = [
    {"role": "user", "content": "How many failed transactions last hour?"},
    {
        "role": "assistant",
        "content": "Planned DSL query — Count of records where flag.keyword eq Fail",
    },
]


class GateTests(unittest.TestCase):
    def test_no_history_skips_rewrite(self) -> None:
        self.assertFalse(needs_rewrite("What about them?", []))
        self.assertFalse(needs_rewrite("What about them?", None))

    def test_follow_up_marker_triggers_rewrite(self) -> None:
        for question in (
            "How many of them failed?",
            "Break it down by partner",
            "What about the last one?",
            "And by status?",
        ):
            with self.subTest(question=question):
                self.assertTrue(needs_rewrite(question, HISTORY))

    def test_short_elliptical_question_triggers_rewrite(self) -> None:
        self.assertTrue(needs_rewrite("By partner?", HISTORY))

    def test_standalone_question_skips_rewrite(self) -> None:
        question = "Show the count of successful transactions grouped by partner for today"
        self.assertFalse(needs_rewrite(question, HISTORY))

    def test_recent_turns_are_clean_and_bounded(self) -> None:
        history = [{"role": "system", "content": "ignore me"}] + HISTORY * 5
        turns = recent_turns(history, limit=4)
        self.assertEqual(len(turns), 4)
        self.assertTrue(all(turn["role"] in {"user", "assistant"} for turn in turns))
        self.assertEqual(turns[0], HISTORY[0])


class RewriteTests(unittest.TestCase):
    def test_standalone_question_does_not_call_provider(self) -> None:
        provider = FakeProvider()
        result = rewrite_question(
            provider,
            "Show the count of successful transactions grouped by partner for today",
            HISTORY,
        )
        self.assertEqual(result.question, result.original)
        self.assertFalse(result.rewritten)
        self.assertEqual(provider.prompts, [])

    def test_follow_up_is_rewritten_from_history(self) -> None:
        provider = FakeProvider()
        result = rewrite_question(provider, "How many of them failed?", HISTORY)
        self.assertEqual(
            result.question, "How many failed transactions by partner?"
        )
        self.assertTrue(result.rewritten)
        self.assertTrue(result.used_history)
        self.assertEqual(result.history_turns, 2)
        self.assertIn("How many failed transactions last hour?", provider.prompts[0])
        self.assertIn("standalone_question", provider.prompts[0])

    def test_unchanged_rewrite_is_not_flagged(self) -> None:
        question = "How many of them failed?"
        provider = FakeProvider(
            {"standalone_question": question, "used_history": False, "reason": "clear"}
        )
        result = rewrite_question(provider, question, HISTORY)
        self.assertFalse(result.rewritten)
        self.assertEqual(result.question, question)

    def test_provider_error_falls_back_to_original(self) -> None:
        provider = FakeProvider(error="Ollama is offline")
        result = rewrite_question(provider, "How many of them failed?", HISTORY)
        self.assertEqual(result.question, "How many of them failed?")
        self.assertFalse(result.rewritten)
        self.assertEqual(result.error, "Ollama is offline")

    def test_empty_rewrite_falls_back_to_original(self) -> None:
        provider = FakeProvider({"standalone_question": "   "})
        result = rewrite_question(provider, "How many of them failed?", HISTORY)
        self.assertEqual(result.question, "How many of them failed?")
        self.assertEqual(result.error, "rewrite returned no usable question")


if __name__ == "__main__":
    unittest.main()
