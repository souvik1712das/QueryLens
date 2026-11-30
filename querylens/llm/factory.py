"""Provider factory.

Ollama is the only supported inference runtime in this version. The factory is
kept as a seam for tests and for a future runtime decision.
"""

from __future__ import annotations

from querylens.config import ProviderConfig
from querylens.llm.base import LLMProvider
from querylens.llm.ollama import OllamaProvider


def build_provider(config: ProviderConfig) -> LLMProvider:
    return OllamaProvider(
        base_url=config.base_url,
        model=config.model,
        timeout=config.timeout,
        temperature=config.temperature,
    )
