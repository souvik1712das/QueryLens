"""Ollama provider.

Uses /api/generate. Newer Ollama versions accept a JSON schema in `format`,
which gives structured output without prompt-only JSON mode. On a 400 response
we fall back to `format: "json"` for older servers.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Iterator

import requests

from querylens.llm.base import LLMError, LLMHealth, parse_json_response
from querylens.logging_config import get_logger, log_event, log_exception

logger = get_logger("llm.ollama")


class OllamaProvider:
    name = "ollama"

    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        model: str = "",
        *,
        timeout: int = 300,
        temperature: float = 0.1,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.temperature = temperature

    # ── internals ────────────────────────────────────────────────────────────

    def _post(self, path: str, payload: dict, timeout: int | None = None) -> requests.Response:
        started = time.perf_counter()
        try:
            response = requests.post(
                f"{self.base_url}{path}",
                json=payload,
                timeout=timeout or self.timeout,
            )
        except requests.RequestException as exc:
            log_exception(
                "ollama_request_failed",
                exc,
                logger=logger,
                path=path,
                base_url=self.base_url,
                model=self.model,
            )
            raise LLMError(f"Cannot reach Ollama at {self.base_url}: {exc}") from exc
        log_event(
            "ollama_response",
            logger=logger,
            level=logging.DEBUG,
            path=path,
            model=self.model,
            status=response.status_code,
            elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
        )
        return response

    def _base_payload(self, prompt: str, temperature: float | None) -> dict:
        return {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": self.temperature if temperature is None else temperature
            },
        }

    # ── public API ───────────────────────────────────────────────────────────

    def generate_json(
        self,
        prompt: str,
        schema: dict | None = None,
        *,
        temperature: float | None = None,
        timeout: int | None = None,
    ) -> dict:
        payload = self._base_payload(prompt, temperature)
        payload["format"] = schema or "json"
        response = self._post("/api/generate", payload, timeout)

        if response.status_code == 400 and schema is not None:
            # Older Ollama: schema objects are unsupported; retry with plain JSON mode.
            log_event(
                "ollama_schema_fallback",
                logger=logger,
                level=logging.WARNING,
                model=self.model,
            )
            payload["format"] = "json"
            response = self._post("/api/generate", payload, timeout)

        if response.status_code >= 400:
            log_event(
                "ollama_http_error",
                logger=logger,
                level=logging.ERROR,
                path="/api/generate",
                model=self.model,
                status=response.status_code,
                body=response.text[:2000],
            )
            raise LLMError(
                f"Ollama HTTP {response.status_code}: {response.text[:400]}"
            )

        body = response.json()
        return parse_json_response(body.get("response", ""))

    def generate_text(
        self,
        prompt: str,
        *,
        temperature: float | None = None,
        timeout: int | None = None,
    ) -> str:
        log_event(
            "ollama_generate_text",
            logger=logger,
            level=logging.DEBUG,
            model=self.model,
            prompt_chars=len(prompt),
        )
        payload = self._base_payload(prompt, temperature)
        response = self._post("/api/generate", payload, timeout)
        if response.status_code >= 400:
            log_event(
                "ollama_http_error",
                logger=logger,
                level=logging.ERROR,
                path="/api/generate",
                model=self.model,
                status=response.status_code,
                body=response.text[:2000],
            )
            raise LLMError(
                f"Ollama HTTP {response.status_code}: {response.text[:400]}"
            )
        return response.json().get("response", "").strip()

    def stream_text(
        self,
        prompt: str,
        *,
        temperature: float | None = None,
    ) -> Iterator[str]:
        payload = self._base_payload(prompt, temperature)
        payload["stream"] = True
        try:
            with requests.post(
                f"{self.base_url}/api/generate",
                json=payload,
                stream=True,
                timeout=self.timeout,
            ) as response:
                if response.status_code >= 400:
                    log_event(
                        "ollama_http_error",
                        logger=logger,
                        level=logging.ERROR,
                        path="/api/generate",
                        model=self.model,
                        status=response.status_code,
                        body=response.text[:2000],
                    )
                    raise LLMError(
                        f"Ollama HTTP {response.status_code}: {response.text[:400]}"
                    )
                for line in response.iter_lines(decode_unicode=True):
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if event.get("response"):
                        yield event["response"]
                    if event.get("done"):
                        break
        except requests.RequestException as exc:
            raise LLMError(f"Cannot reach Ollama at {self.base_url}: {exc}") from exc

    def list_models(self) -> list[str]:
        try:
            response = requests.get(f"{self.base_url}/api/tags", timeout=5)
            response.raise_for_status()
        except requests.RequestException as exc:
            log_exception(
                "ollama_list_models_failed",
                exc,
                logger=logger,
                base_url=self.base_url,
            )
            raise LLMError(f"Cannot reach Ollama at {self.base_url}: {exc}") from exc
        models = [m["name"] for m in response.json().get("models", [])]
        log_event(
            "ollama_models",
            logger=logger,
            level=logging.DEBUG,
            count=len(models),
            models=models[:20],
        )
        return models

    def health(self) -> LLMHealth:
        try:
            models = self.list_models()
        except LLMError as exc:
            return LLMHealth(ok=False, detail=str(exc))
        return LLMHealth(ok=True, detail="ok", models=models)
