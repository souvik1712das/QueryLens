"""LLM provider protocol and shared helpers."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Iterator, Protocol


class LLMError(RuntimeError):
    """Raised when an LLM provider cannot fulfil a request."""


@dataclass
class LLMHealth:
    ok: bool
    detail: str = ""
    models: list[str] = field(default_factory=list)


class LLMProvider(Protocol):
    name: str
    model: str

    def generate_json(
        self,
        prompt: str,
        schema: dict | None = None,
        *,
        temperature: float | None = None,
        timeout: int | None = None,
    ) -> dict:
        """Return a parsed JSON object. `schema` is passed when supported."""

    def generate_text(
        self,
        prompt: str,
        *,
        temperature: float | None = None,
        timeout: int | None = None,
    ) -> str:
        """Return plain text."""

    def stream_text(
        self,
        prompt: str,
        *,
        temperature: float | None = None,
    ) -> Iterator[str]:
        """Yield text chunks as they are generated."""

    def list_models(self) -> list[str]:
        """Return available model identifiers."""

    def health(self) -> LLMHealth:
        """Return provider health and available models."""


_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.MULTILINE)


def parse_json_response(text: str) -> dict:
    """Parse a JSON object from an LLM response, tolerating code fences/prose."""
    if not text or not text.strip():
        raise LLMError("LLM returned an empty response")

    cleaned = _FENCE_RE.sub("", text.strip()).strip()
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise LLMError(f"LLM response is not valid JSON: {text[:300]!r}") from None
        try:
            value = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as exc:
            raise LLMError(
                f"LLM response is not valid JSON ({exc}): {text[:300]!r}"
            ) from exc

    if not isinstance(value, dict):
        raise LLMError(f"Expected a JSON object, got {type(value).__name__}")
    return value
