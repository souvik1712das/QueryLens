"""Elasticsearch client wrapper (read-only by construction)."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import requests
from requests.auth import HTTPBasicAuth

from querylens.config import ESConfig
from querylens.logging_config import get_logger, log_event, log_exception

logger = get_logger("es.client")


class ESError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body


@dataclass
class ESCapabilities:
    version: str
    esql_available: bool


class ESClient:
    """Only exposes read/search APIs — no write endpoints exist here."""

    def __init__(
        self,
        host: str,
        *,
        username: str = "",
        password: str = "",
        api_key: str = "",
        verify_tls: bool = True,
        timeout: int = 60,
    ) -> None:
        self.base_url = host.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.verify = verify_tls
        self.session.headers.update({"Content-Type": "application/json"})
        if api_key:
            self.session.headers["Authorization"] = f"ApiKey {api_key}"
        elif username:
            self.session.auth = HTTPBasicAuth(username, password)
        self._esql_available: bool | None = None

    @classmethod
    def from_config(cls, config: ESConfig) -> "ESClient":
        return cls(
            config.host,
            username=config.username,
            password=config.password,
            api_key=config.api_key,
            verify_tls=config.verify_tls,
            timeout=config.timeout,
        )

    # ── internals ────────────────────────────────────────────────────────────

    def _request(self, method: str, path: str, **kwargs) -> dict:
        url = f"{self.base_url}{path}"
        if logger.isEnabledFor(logging.DEBUG) and "json" in kwargs:
            log_event(
                "es_request_body",
                logger=logger,
                level=logging.DEBUG,
                method=method,
                path=path,
                body=kwargs["json"],
            )
        started = time.perf_counter()
        try:
            response = self.session.request(
                method, url, timeout=self.timeout, **kwargs
            )
        except requests.RequestException as exc:
            log_exception(
                "es_request_failed",
                exc,
                logger=logger,
                method=method,
                path=path,
                base_url=self.base_url,
            )
            raise ESError(f"Cannot reach Elasticsearch at {self.base_url}: {exc}") from exc
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)

        if response.status_code >= 400:
            body = response.text[:4000]
            # The response body is the only way to diagnose a 400 from ES|QL
            # or DSL; log it and surface a concise excerpt in the exception.
            log_event(
                "es_error_response",
                logger=logger,
                level=logging.ERROR,
                method=method,
                path=path,
                status=response.status_code,
                elapsed_ms=elapsed_ms,
                body=body,
            )
            raise ESError(
                f"Elasticsearch HTTP {response.status_code} on {path}: {body[:800]}",
                status=response.status_code,
                body=body,
            )

        log_event(
            "es_request",
            logger=logger,
            level=logging.DEBUG,
            method=method,
            path=path,
            status=response.status_code,
            elapsed_ms=elapsed_ms,
        )
        try:
            return response.json()
        except ValueError as exc:
            log_event(
                "es_non_json_response",
                logger=logger,
                level=logging.ERROR,
                method=method,
                path=path,
                body=response.text[:1000],
            )
            raise ESError(f"Elasticsearch returned non-JSON: {response.text[:300]}") from exc

    # ── read-only API ────────────────────────────────────────────────────────

    def health(self) -> dict:
        return self._request("GET", "/")

    def cluster_health(self) -> dict:
        return self._request("GET", "/_cluster/health")

    def mapping(self, index: str) -> dict:
        return self._request("GET", f"/{index}/_mapping")

    def field_caps(self, index: str, fields: str = "*") -> dict:
        return self._request("GET", f"/{index}/_field_caps", params={"fields": fields})

    def search(self, index: str, body: dict) -> dict:
        return self._request("POST", f"/{index}/_search", json=body)

    def esql(self, query: str) -> dict:
        return self._request(
            "POST", "/_query", params={"format": "json"}, json={"query": query}
        )

    def capabilities(self) -> ESCapabilities:
        info = self.health()
        version = (info.get("version") or {}).get("number", "unknown")
        esql = self.esql_available()
        log_event("es_capabilities", logger=logger, version=version, esql_available=esql)
        return ESCapabilities(version=version, esql_available=esql)

    def esql_available(self) -> bool:
        if self._esql_available is not None:
            return self._esql_available
        try:
            self._request("POST", "/_query", params={"format": "json"}, json={"query": "ROW x = 1"})
            self._esql_available = True
        except ESError as exc:
            log_event(
                "esql_unavailable",
                logger=logger,
                level=logging.WARNING,
                status=exc.status,
                body=(exc.body or "")[:1000],
            )
            self._esql_available = False
        return self._esql_available
