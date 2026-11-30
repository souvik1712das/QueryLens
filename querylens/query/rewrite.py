"""Multi-turn follow-up resolution.

The rewrite stage runs before intent extraction. It is deliberately gated: a
self-contained question skips the extra LLM call, which matters when the local
model is the bottleneck. Any rewrite must preserve the user's meaning and may
only borrow context that is present in the stored conversation.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from querylens.llm.base import LLMError, LLMProvider
from querylens.logging_config import get_logger, log_event
from querylens.query.prompts import REWRITE_SCHEMA, build_rewrite_prompt

logger = get_logger("query.rewrite")

MAX_CONTEXT_TURNS = 6
MAX_QUESTION_CHARS = 2000

_FOLLOW_UP_PATTERNS = (
    r"\b(it|its|they|them|their|this|that|those|these|there|same|also|instead|again)\b",
    r"\b(what about|how about|why|which one|the last one|earlier|previous|above)\b",
    r"\b(break (it|that|them) down|show (me )?(more|less|the same)|now do)\b",
    r"^\s*(and|but|so|ok|okay|yes|no|right|plus)\b",
)
_FOLLOW_UP_RE = re.compile("|".join(_FOLLOW_UP_PATTERNS), re.IGNORECASE)


@dataclass
class RewriteResult:
    """Outcome of the optional rewrite stage."""

    original: str
    question: str
    rewritten: bool = False
    reason: str = ""
    used_history: bool = False
    error: str | None = None
    history_turns: int = 0

    def to_dict(self) -> dict:
        return {
            "original": self.original,
            "question": self.question,
            "rewritten": self.rewritten,
            "reason": self.reason,
            "used_history": self.used_history,
            "error": self.error,
            "history_turns": self.history_turns,
        }


def recent_turns(history: list[dict] | None, limit: int = MAX_CONTEXT_TURNS) -> list[dict]:
    """Return clean, chronological turns suitable for a rewrite prompt."""
    if not history:
        return []
    turns: list[dict] = []
    for item in history[-max(1, limit) :]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "user").strip().lower()
        content = str(item.get("content") or "").strip()
        if role not in {"user", "assistant"} or not content:
            continue
        turns.append({"role": role, "content": content[:MAX_QUESTION_CHARS]})
    return turns


def needs_rewrite(question: str, history: list[dict] | None) -> bool:
    """Return True when a question probably depends on prior turns.

    This is a latency optimisation, not a correctness gate: false positives are
    harmless because the model is told to return standalone questions unchanged.
    """
    text = (question or "").strip()
    if not text:
        return False
    turns = recent_turns(history)
    if not turns:
        return False
    if len(text) > MAX_QUESTION_CHARS:
        return False
    if _FOLLOW_UP_RE.search(text):
        return True
    # Very short questions ("By partner?", "Today?") are almost always elliptical.
    return len(text.split()) <= 5


def rewrite_question(
    provider: LLMProvider,
    question: str,
    history: list[dict] | None = None,
) -> RewriteResult:
    """Resolve a follow-up into a standalone question, or return the original."""
    original = (question or "").strip()
    turns = recent_turns(history)
    result = RewriteResult(original=original, question=original, history_turns=len(turns))

    if not needs_rewrite(original, turns):
        return result

    prompt = build_rewrite_prompt(original, turns)
    try:
        payload = provider.generate_json(
            prompt, REWRITE_SCHEMA, temperature=0.0
        )
    except LLMError as exc:
        result.error = str(exc)
        log_event(
            "rewrite_failed",
            logger=logger,
            level=logging.WARNING,
            error=str(exc),
            turns=len(turns),
        )
        return result

    candidate = str(payload.get("standalone_question") or "").strip()
    if not candidate or len(candidate) > MAX_QUESTION_CHARS:
        result.error = "rewrite returned no usable question"
        log_event(
            "rewrite_failed",
            logger=logger,
            level=logging.WARNING,
            error=result.error,
            turns=len(turns),
        )
        return result

    result.question = candidate
    result.rewritten = candidate.casefold() != original.casefold()
    result.used_history = bool(payload.get("used_history", False))
    result.reason = str(payload.get("reason") or "").strip()
    if result.rewritten:
        log_event(
            "rewrite_applied",
            logger=logger,
            turns=len(turns),
            original_chars=len(original),
            rewritten_chars=len(candidate),
        )
    return result
