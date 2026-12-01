"""Runtime service backing the QueryLens HTTP API.

The service owns the mutable runtime settings, Elasticsearch connectivity, the
short-lived plan store that enforces HITL approval, and audit writes. It holds
no prompt or query logic: everything that shapes a query lives in
``querylens.query``.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from querylens.api.schemas import (
    CanvasItemCreate,
    ConversationCreate,
    ConversationPatch,
    ExecuteRequest,
    FeedbackRequest,
    LookupRequest,
    LookupSuggestRequest,
    PlanRequest,
    SettingsUpdate,
)
from querylens.config import (
    AppConfig,
    ApprovalPolicy,
    Dialect,
    ESConfig,
    ProviderConfig,
)
from querylens.es.client import ESClient, ESError
from querylens.es.freshness import compute_freshness
from querylens.es.schema import SemanticModel, discover
from querylens.llm.base import LLMError, LLMProvider
from querylens.llm.factory import build_provider
from querylens.logging_config import (
    bind_trace_id,
    get_logger,
    log_event,
    log_exception,
    log_path,
    tail_log,
)
from querylens.presets import PRESETS, TRANSACTION_LOG_PRESET
from querylens.query.entity import EntityError, clean_value, detect_value_kind, suggest_fields
from querylens.query.evaluator import run_evaluator
from querylens.query.normalizer import records_from_result, result_meta
from querylens.query.pipeline import PipelineError, PlanResult, QueryPipeline
from querylens.query.policy import assess_risk
from querylens.query.validators import ValidationResult
from querylens.store.canvas import CanvasStore
from querylens.store.conversations import ConversationStore, Message
from querylens.store.db import AuditStore

logger = get_logger("api.service")

DEFAULT_PLAN_TTL_S = 30 * 60
DEFAULT_MAX_PLANS = 200
FRESHNESS_CACHE_S = 15


class ApiError(Exception):
    """Domain error that maps directly to an HTTP response."""

    def __init__(self, status_code: int, message: str, **details: Any) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.details = details


@dataclass
class RuntimeSettings:
    """Editable runtime settings. Secrets stay in process memory only."""

    provider_url: str = "http://localhost:11434"
    model: str = ""
    es_host: str = ""
    es_user: str = ""
    es_password: str = ""
    es_api_key: str = ""
    es_verify_tls: bool = True
    index: str = TRANSACTION_LOG_PRESET.index
    time_field: str = TRANSACTION_LOG_PRESET.time_field
    domain: str = TRANSACTION_LOG_PRESET.domain
    mapping: str = TRANSACTION_LOG_PRESET.mapping
    dialect: Dialect = Dialect.AUTO

    @classmethod
    def from_env(cls, config: AppConfig | None = None) -> "RuntimeSettings":
        config = config or AppConfig.from_env()
        return cls(
            provider_url=config.provider.base_url or "http://localhost:11434",
            model=config.provider.model,
            es_host=config.es.host,
            es_user=config.es.username or "elastic",
            es_password=config.es.password,
            es_api_key=config.es.api_key,
            es_verify_tls=config.es.verify_tls,
            index=TRANSACTION_LOG_PRESET.index,
            time_field=TRANSACTION_LOG_PRESET.time_field,
            domain=TRANSACTION_LOG_PRESET.domain,
            mapping=TRANSACTION_LOG_PRESET.mapping,
            dialect=config.dialect,
        )

    def provider_config(self) -> ProviderConfig:
        env = AppConfig.from_env().provider
        return ProviderConfig(
            base_url=self.provider_url.strip(),
            model=self.model.strip(),
            timeout=env.timeout,
            temperature=env.temperature,
        )

    def es_config(self) -> ESConfig:
        return ESConfig(
            host=self.es_host.strip(),
            username=self.es_user,
            password=self.es_password,
            api_key=self.es_api_key,
            verify_tls=self.es_verify_tls,
            environment="production",
        )

    def public_dict(self) -> dict[str, Any]:
        return {
            "provider_url": self.provider_url,
            "model": self.model,
            "es_host": self.es_host,
            "es_user": self.es_user,
            "es_password_set": bool(self.es_password),
            "es_api_key_set": bool(self.es_api_key),
            "es_verify_tls": self.es_verify_tls,
            "index": self.index,
            "time_field": self.time_field,
            "domain": self.domain,
            "mapping": self.mapping,
            "dialect": self.dialect.value,
        }


@dataclass
class PlanRecord:
    plan_id: str
    query_hash: str
    plan: PlanResult
    settings: RuntimeSettings
    requested_from: str
    requested_to: str
    created_at: str
    expires_at: str
    expires_at_mono: float
    conversation_id: str | None = None
    user_message_id: int | None = None
    assistant_message_id: int | None = None
    run_id: int | None = None


@dataclass
class _ESState:
    connected: bool = False
    host: str = ""
    version: str = ""
    esql_available: bool = False


def hash_query(dialect: Dialect, query_text: str) -> str:
    """Stable approval hash for a query.

    DSL bodies are canonicalized so formatting-only edits do not silently
    invalidate an approval, while any semantic change does.
    """
    normalized = (query_text or "").strip()
    if dialect is Dialect.DSL:
        try:
            normalized = json.dumps(
                json.loads(normalized), sort_keys=True, separators=(",", ":")
            )
        except (TypeError, ValueError):
            pass
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _parse_timestamp(value: str, name: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise ApiError(
            422, f"{name} must be an ISO-8601 timestamp.", value=value
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _validation_payload(result: ValidationResult) -> dict[str, Any]:
    return {
        "ok": result.ok,
        "summary": result.summary(),
        "issues": [
            {
                "severity": issue.severity,
                "category": issue.category,
                "message": issue.message,
                "path": issue.path,
            }
            for issue in result.issues
        ],
    }


class QueryLensService:
    """Stateful service shared by all API requests.

    The plan store is intentionally in-memory: a plan is an approval token for
    one question and one query, not durable data. Audit rows are durable.
    """

    def __init__(
        self,
        config: AppConfig | None = None,
        *,
        provider_factory: Callable[[ProviderConfig], LLMProvider] = build_provider,
        es_factory: Callable[[ESConfig], ESClient] = ESClient.from_config,
        pipeline_factory: Callable[..., QueryPipeline] = QueryPipeline,
        audit_store: AuditStore | None = None,
        conversation_store: ConversationStore | None = None,
        canvas_store: CanvasStore | None = None,
        clock: Callable[[], float] = time.monotonic,
        plan_ttl_s: int = DEFAULT_PLAN_TTL_S,
        max_plans: int = DEFAULT_MAX_PLANS,
    ) -> None:
        self._config = config or AppConfig.from_env()
        self._settings = RuntimeSettings.from_env(self._config)
        self._provider_factory = provider_factory
        self._es_factory = es_factory
        self._pipeline_factory = pipeline_factory
        self._audit_store = audit_store or AuditStore(self._config.db_path)
        self._conversations = conversation_store or ConversationStore(self._config.db_path)
        self._canvas = canvas_store or CanvasStore(self._config.db_path)
        self._clock = clock
        self._plan_ttl_s = max(30, int(plan_ttl_s))
        self._max_plans = max(10, int(max_plans))
        self._lock = threading.RLock()
        self._plans: dict[str, PlanRecord] = {}
        self._es_state = _ESState()
        self._discovered_model: SemanticModel | None = None
        self._freshness_cache: dict[str, tuple[float, dict]] = {}

    # ── settings ─────────────────────────────────────────────────────────────

    @property
    def settings(self) -> RuntimeSettings:
        with self._lock:
            return RuntimeSettings(**vars(self._settings))

    @property
    def es_connected(self) -> bool:
        with self._lock:
            return bool(
                self._es_state.connected
                and self._es_state.host
                and self._es_state.host == self._normalized_host(self._settings.es_host)
            )

    def _es_snapshot(self) -> _ESState:
        with self._lock:
            return _ESState(
                connected=self._es_state.connected,
                host=self._es_state.host,
                version=self._es_state.version,
                esql_available=self._es_state.esql_available,
            )

    @staticmethod
    def _normalized_host(host: str) -> str:
        return (host or "").strip().rstrip("/")

    def update_settings(self, update: SettingsUpdate) -> dict[str, Any]:
        values = update.model_dump(exclude_unset=True)
        with self._lock:
            previous = self._settings
            old_index = previous.index
            old_time_field = previous.time_field
            for key, value in values.items():
                if value is None:
                    continue
                if key == "dialect":
                    setattr(previous, key, Dialect(value))
                else:
                    setattr(previous, key, value)

            if self._normalized_host(previous.es_host) != self._es_state.host:
                # Never reuse capabilities from a different cluster.
                self._es_state = _ESState()
            if previous.index != old_index or previous.time_field != old_time_field:
                self._discovered_model = None
            self._freshness_cache.clear()
            log_event(
                "api_settings_updated",
                logger=logger,
                fields=sorted(values),
                index=previous.index,
                dialect=previous.dialect.value,
            )
        return self.public_settings()

    def public_settings(self) -> dict[str, Any]:
        with self._lock:
            payload = self._settings.public_dict()
            connected = bool(
                self._es_state.connected
                and self._es_state.host
                and self._es_state.host == self._normalized_host(self._settings.es_host)
            )
            payload.update(
                {
                    "es_connected": connected,
                    "es_version": self._es_state.version if connected else "",
                    "esql_available": self._es_state.esql_available if connected else False,
                    "db_path": str(self._config.db_path),
                    "plan_ttl_s": self._plan_ttl_s,
                }
            )
            return payload

    # ── providers and Elasticsearch ──────────────────────────────────────────

    def _build_provider(self, settings: RuntimeSettings) -> LLMProvider:
        if not settings.model.strip():
            raise ApiError(
                400,
                "No Ollama model is selected. Choose a model in settings first.",
            )
        return self._provider_factory(settings.provider_config())

    def _build_es(self, settings: RuntimeSettings) -> ESClient:
        if not settings.es_host.strip():
            raise ApiError(400, "Elasticsearch host is not configured.")
        return self._es_factory(settings.es_config())

    def _build_pipeline(
        self,
        provider: LLMProvider,
        client: ESClient | None,
        *,
        esql_available: bool,
    ) -> QueryPipeline:
        return self._pipeline_factory(
            provider,
            client,
            max_evaluator_loops=self._config.max_evaluator_loops,
            esql_available=esql_available,
        )

    def test_provider(self) -> dict[str, Any]:
        settings = self.settings
        try:
            provider = self._build_provider(settings)
            health = provider.health()
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001 - surface provider errors
            log_exception("api_provider_test_failed", exc, logger=logger)
            raise ApiError(502, f"Cannot reach Ollama: {exc}") from exc
        log_event(
            "api_provider_test",
            logger=logger,
            ok=health.ok,
            models=len(health.models),
        )
        return {
            "ok": health.ok,
            "detail": health.detail,
            "models": health.models,
            "model": settings.model,
            "provider_url": settings.provider_url,
        }

    def list_models(self) -> list[str]:
        settings = self.settings
        provider = self._provider_factory(
            ProviderConfig(base_url=settings.provider_url.strip(), model="")
        )
        try:
            return provider.list_models()
        except Exception as exc:  # noqa: BLE001
            log_exception("api_model_list_failed", exc, logger=logger)
            raise ApiError(502, f"Cannot list Ollama models: {exc}") from exc

    def test_es(self) -> dict[str, Any]:
        settings = self.settings
        client = self._build_es(settings)
        try:
            capabilities = client.capabilities()
        except ESError as exc:
            with self._lock:
                self._es_state = _ESState()
            log_exception("api_es_test_failed", exc, logger=logger)
            raise ApiError(
                502,
                str(exc),
                body=(exc.body or "")[:800],
                status=exc.status,
            ) from exc
        host = self._normalized_host(settings.es_host)
        with self._lock:
            self._es_state = _ESState(
                connected=True,
                host=host,
                version=capabilities.version,
                esql_available=capabilities.esql_available,
            )
            self._freshness_cache.clear()
        log_event(
            "api_es_connected",
            logger=logger,
            version=capabilities.version,
            esql_available=capabilities.esql_available,
        )
        return {
            "connected": True,
            "host": host,
            "version": capabilities.version,
            "esql_available": capabilities.esql_available,
        }

    def schema_discover(self) -> dict[str, Any]:
        settings = self.settings
        if not self.es_connected:
            raise ApiError(
                409, "Connect to Elasticsearch before discovering the schema."
            )
        client = self._build_es(settings)
        try:
            model = discover(client, settings.index, settings.time_field)
        except ESError as exc:
            log_exception("api_schema_discover_failed", exc, logger=logger)
            raise ApiError(502, str(exc), body=(exc.body or "")[:800]) from exc
        with self._lock:
            self._discovered_model = model
        log_event(
            "api_schema_discovered",
            logger=logger,
            index=model.index,
            fields=len(model.all_fields),
            mapping_hash=model.mapping_hash,
        )
        return {
            "index": model.index,
            "time_field": model.time_field,
            "source": model.source,
            "mapping_hash": model.mapping_hash,
            "counts": {
                "date": len(model.date_fields),
                "keyword": len(model.keyword_fields),
                "numeric": len(model.numeric_fields),
                "text": len(model.text_fields),
                "boolean": len(model.boolean_fields),
            },
            "fields": {
                "date": model.date_fields,
                "keyword": model.keyword_fields,
                "numeric": model.numeric_fields,
                "text": model.text_fields,
                "boolean": model.boolean_fields,
            },
            "prompt_context": model.prompt_context(),
        }

    def freshness(self, *, refresh: bool = False) -> dict[str, Any]:
        """Return a cached freshness snapshot; ``refresh`` bypasses the cache.

        A short cache keeps UI polling cheap. Settings/host changes clear it so
        freshness can never be reused across clusters or indices.
        """
        settings = self.settings
        cache_key = f"{self._normalized_host(settings.es_host)}|{settings.index}|{settings.time_field}"
        now = self._clock()
        with self._lock:
            cached = self._freshness_cache.get(cache_key)
            if (
                not refresh
                and cached is not None
                and now - cached[0] < FRESHNESS_CACHE_S
            ):
                return cached[1]

        if not self.es_connected:
            payload = {
                "status": "unavailable",
                "index": settings.index,
                "time_field": settings.time_field,
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "newest_at": None,
                "oldest_at": None,
                "age_seconds": None,
                "docs_total": 0,
                "docs_last_5m": 0,
                "docs_last_1h": 0,
                "rate_per_minute": 0.0,
                "message": "Connect to Elasticsearch to check data freshness.",
            }
            return payload

        client = self._build_es(settings)
        try:
            snapshot = compute_freshness(client, settings.index, settings.time_field)
        except Exception as exc:  # noqa: BLE001 - polling must not break the API
            log_exception("api_freshness_failed", exc, logger=logger)
            raise ApiError(502, f"Freshness check failed: {exc}") from exc
        payload = snapshot.to_dict()
        with self._lock:
            self._freshness_cache[cache_key] = (self._clock(), payload)
            if len(self._freshness_cache) > 20:
                oldest = min(
                    self._freshness_cache,
                    key=lambda key: self._freshness_cache[key][0],
                )
                self._freshness_cache.pop(oldest, None)
        return payload

    # ── planning ─────────────────────────────────────────────────────────────

    def _semantic_model(self, settings: RuntimeSettings) -> SemanticModel:
        with self._lock:
            discovered = self._discovered_model
        if discovered is not None and discovered.index == settings.index:
            return discovered
        return SemanticModel.from_context(
            settings.index, settings.time_field, settings.domain, settings.mapping
        )

    def plan(self, request: PlanRequest) -> dict[str, Any]:
        settings = self.settings
        question = request.question.strip()
        if not question:
            raise ApiError(422, "Question must not be empty.")
        from_ts, to_ts = self._validated_window(request.from_ts, request.to_ts)
        dialect_preference = (
            Dialect(request.dialect) if request.dialect else settings.dialect
        )

        conversation_id = request.conversation_id or None
        if conversation_id and self._conversations.get(conversation_id) is None:
            raise ApiError(404, "Conversation not found.", conversation_id=conversation_id)
        if request.replace_message_id is not None:
            if not conversation_id:
                raise ApiError(
                    422,
                    "replace_message_id requires a conversation_id.",
                )
            if not self._conversations.delete_from(
                conversation_id, request.replace_message_id
            ):
                raise ApiError(
                    404,
                    "Message to replace was not found in this conversation.",
                    conversation_id=conversation_id,
                    message_id=request.replace_message_id,
                )

        history = (
            self._conversations.turns(conversation_id, limit=6)
            if conversation_id
            else []
        )
        provider = self._build_provider(settings)
        client = self._build_es(settings) if self.es_connected else None
        esql_available = self._es_snapshot().esql_available if client else False
        pipeline = self._build_pipeline(
            provider, client, esql_available=esql_available
        )
        model = self._semantic_model(settings)

        try:
            plan = pipeline.plan(
                question,
                index=settings.index,
                time_field=settings.time_field,
                from_ts=from_ts,
                to_ts=to_ts,
                domain=settings.domain,
                mapping=settings.mapping,
                semantic_model=model,
                dialect_preference=dialect_preference,
                feedback=(request.feedback or None),
                history=history,
            )
        except (PipelineError, LLMError, ESError) as exc:
            log_exception("api_plan_failed", exc, logger=logger, index=settings.index)
            raise ApiError(502, f"Planning failed: {exc}") from exc

        record = self._store_plan(
            plan,
            settings,
            requested_from=from_ts,
            requested_to=to_ts,
            conversation_id=conversation_id,
        )
        self._record_plan_messages(record, request.feedback or "")
        log_event(
            "api_plan_ready",
            logger=logger,
            plan_id=record.plan_id,
            ready=plan.ready,
            dialect=plan.dialect.value,
            attempts=plan.attempts,
            conversation_id=conversation_id,
        )
        return self._plan_payload(record)

    def _safe_message(
        self,
        conversation_id: str | None,
        role: str,
        content: str,
        metadata: dict[str, Any],
    ) -> Message | None:
        if not conversation_id:
            return None
        try:
            return self._conversations.add_message(
                conversation_id, role, content, metadata
            )
        except Exception as exc:  # noqa: BLE001 - conversation writes are best effort
            log_exception(
                "conversation_write_failed",
                exc,
                logger=logger,
                conversation_id=conversation_id,
            )
            return None

    def _record_plan_messages(
        self, record: PlanRecord, feedback: str
    ) -> None:
        plan = record.plan
        original = plan.original_question or plan.question
        user_message = self._safe_message(
            record.conversation_id,
            "user",
            original,
            {
                "plan_id": record.plan_id,
                "original_question": original,
                "standalone_question": plan.question,
                "rewritten": bool(plan.rewrite and plan.rewrite.get("rewritten")),
                "feedback": feedback,
                "from_ts": record.requested_from,
                "to_ts": record.requested_to,
            },
        )
        prefix = "Planned" if plan.ready else "Needs review"
        assistant_message = self._safe_message(
            record.conversation_id,
            "assistant",
            f"{prefix} {plan.dialect.value.upper()} query — {plan.intent.plain_english()}",
            {
                "plan_id": record.plan_id,
                "ready": plan.ready,
                "dialect": plan.dialect.value,
                "intent_summary": plan.intent.plain_english(),
                "query_text": plan.query_text,
                "evaluator_verdict": plan.evaluator.verdict,
                "blocker_count": len(plan.evaluator.blockers),
                "warning_count": len(plan.evaluator.warnings),
                "trace_id": plan.trace_id,
            },
        )
        record.user_message_id = user_message.id if user_message else None
        record.assistant_message_id = assistant_message.id if assistant_message else None

    @staticmethod
    def _validated_window(from_ts: str, to_ts: str) -> tuple[str, str]:
        start = _parse_timestamp(from_ts, "from_ts")
        end = _parse_timestamp(to_ts, "to_ts")
        if start >= end:
            raise ApiError(422, "from_ts must be earlier than to_ts.")
        return (
            start.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            end.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        )

    def _store_plan(
        self,
        plan: PlanResult,
        settings: RuntimeSettings,
        *,
        requested_from: str,
        requested_to: str,
        conversation_id: str | None = None,
    ) -> PlanRecord:
        now = self._clock()
        with self._lock:
            self._prune_plans(now)
            record = PlanRecord(
                plan_id=f"pln_{secrets.token_hex(8)}",
                query_hash=hash_query(plan.dialect, plan.query_text),
                plan=plan,
                settings=RuntimeSettings(**vars(settings)),
                requested_from=requested_from,
                requested_to=requested_to,
                created_at=datetime.now(timezone.utc).isoformat(),
                expires_at=(
                    datetime.now(timezone.utc) + timedelta(seconds=self._plan_ttl_s)
                ).isoformat(),
                expires_at_mono=now + self._plan_ttl_s,
                conversation_id=conversation_id,
            )
            self._plans[record.plan_id] = record
            if len(self._plans) > self._max_plans:
                oldest = min(
                    self._plans.values(), key=lambda item: item.expires_at_mono
                )
                self._plans.pop(oldest.plan_id, None)
        return record

    def _prune_plans(self, now: float) -> None:
        expired = [
            key
            for key, record in self._plans.items()
            if record.expires_at_mono <= now
        ]
        for key in expired:
            self._plans.pop(key, None)

    def _require_plan(self, plan_id: str) -> PlanRecord:
        now = self._clock()
        with self._lock:
            record = self._plans.get(plan_id)
            if record is None:
                raise ApiError(
                    404, "Unknown plan. Generate the query again before executing."
                )
            if record.expires_at_mono <= now:
                self._plans.pop(plan_id, None)
                raise ApiError(
                    410, "This plan expired. Generate the query again before executing."
                )
            return record

    def _plan_payload(self, record: PlanRecord) -> dict[str, Any]:
        plan = record.plan
        return {
            "plan_id": record.plan_id,
            "query_hash": record.query_hash,
            "question": plan.question,
            "original_question": plan.original_question or plan.question,
            "rewrite": plan.rewrite,
            "conversation_id": record.conversation_id,
            "user_message_id": record.user_message_id,
            "assistant_message_id": record.assistant_message_id,
            "index": record.settings.index,
            "time_field": record.settings.time_field,
            "from_ts": record.requested_from,
            "to_ts": record.requested_to,
            "dialect": plan.dialect.value,
            "dialect_reason": plan.dialect_reason,
            "intent": plan.intent.to_dict(),
            "intent_summary": plan.intent.plain_english(),
            "query_text": plan.query_text,
            "evaluator": plan.evaluator.to_dict(),
            "validation": _validation_payload(plan.validation),
            "risk": plan.risk.to_dict(),
            "attempts": plan.attempts,
            "elapsed_s": plan.elapsed_s,
            "trace_id": plan.trace_id,
            "notes": plan.notes,
            "ready": plan.ready,
            "error": plan.error,
            "created_at": record.created_at,
            "expires_at": record.expires_at,
        }

    # ── execution ────────────────────────────────────────────────────────────

    def execute(self, request: ExecuteRequest) -> dict[str, Any]:
        record = self._require_plan(request.plan_id)
        if not request.approved:
            raise ApiError(
                403,
                "Explicit human approval is required before execution.",
                plan_id=request.plan_id,
            )
        if not secrets.compare_digest(request.query_hash, record.query_hash):
            raise ApiError(
                409,
                "The approved query does not match this plan. Review and approve "
                "the current query again.",
                expected_hash=record.query_hash,
            )

        settings = record.settings
        if not (
            self.es_connected
            and self._normalized_host(settings.es_host) == self._es_snapshot().host
        ):
            raise ApiError(
                409,
                "Elasticsearch is not connected for this plan. Connect and "
                "generate the plan again.",
            )

        provider = self._build_provider(settings)
        client = self._build_es(settings)
        pipeline = self._build_pipeline(
            provider, client, esql_available=self._es_snapshot().esql_available
        )
        plan = record.plan
        model = self._semantic_model(settings)

        edited = request.edited_query
        if edited is not None and edited.strip() != plan.query_text.strip():
            query, validation = pipeline.validate_edited(plan, edited, model)
            if query is None or not validation.ok:
                error = "Edited query failed validation:\n" + validation.summary()
                run_id = self._audit(
                    record, approved=True, executed=False, error=error
                )
                raise ApiError(
                    422,
                    "Edited query failed validation.",
                    validation=_validation_payload(validation),
                    run_id=run_id,
                )
            evaluator = run_evaluator(
                provider,
                plan.question,
                plan.intent,
                edited,
                dialect=plan.dialect,
                domain=settings.domain,
                mapping=settings.mapping,
                model=model,
            )
            if not evaluator.passed:
                plan.evaluator = evaluator
                error = "The Evaluator rejected the edited query:\n" + evaluator.feedback_text()
                run_id = self._audit(
                    record, approved=True, executed=False, error=error
                )
                raise ApiError(
                    422,
                    "The Evaluator rejected the edited query.",
                    evaluator=evaluator.to_dict(),
                    run_id=run_id,
                )
            plan.evaluator = evaluator
            plan.query = query
            plan.query_text = (
                edited
                if plan.dialect is Dialect.ESQL
                else json.dumps(query, indent=2)
            )
            plan.validation = validation
            plan.risk = assess_risk(
                plan.intent, plan.query_text, dialect=plan.dialect, model=model
            )
            with self._lock:
                record.query_hash = hash_query(plan.dialect, plan.query_text)
            log_event(
                "api_edited_query_approved",
                logger=logger,
                plan_id=record.plan_id,
                dialect=plan.dialect.value,
            )
        elif not plan.ready:
            raise ApiError(
                409,
                "This plan is not ready to execute. Regenerate it or edit the query.",
                evaluator=plan.evaluator.to_dict(),
                validation=_validation_payload(plan.validation),
            )

        trace_id = plan.trace_id or bind_trace_id()
        execute_started = time.perf_counter()
        try:
            raw = pipeline.execute(plan, index=settings.index)
        except Exception as exc:  # noqa: BLE001 - audit every failure
            execute_s = round(time.perf_counter() - execute_started, 2)
            error = f"Execution failed: {exc}"
            log_exception(
                "api_execute_failed", exc, logger=logger, plan_id=record.plan_id
            )
            run_id = self._audit(
                record,
                approved=True,
                executed=False,
                error=error,
                timings={
                    "plan_s": plan.elapsed_s,
                    "attempts": plan.attempts,
                    "execute_s": execute_s,
                },
            )
            raise ApiError(
                502,
                error,
                run_id=run_id,
                trace_id=trace_id,
                query_hash=record.query_hash,
            ) from exc
        execute_s = round(time.perf_counter() - execute_started, 2)

        answer = ""
        interpret_error: str | None = None
        interpret_started = time.perf_counter()
        if request.interpret:
            try:
                answer = pipeline.interpret(plan.question, raw, plan.dialect)
            except Exception as exc:  # noqa: BLE001 - results are still useful
                interpret_error = str(exc)
                log_exception(
                    "api_interpret_failed", exc, logger=logger, plan_id=record.plan_id
                )
        interpret_s = round(time.perf_counter() - interpret_started, 2)

        meta = result_meta(raw, plan.dialect)
        records = records_from_result(raw, plan.dialect)
        timings = {
            "plan_s": plan.elapsed_s,
            "attempts": plan.attempts,
            "execute_s": execute_s,
            "interpret_s": interpret_s,
        }
        run_id = self._audit(
            record,
            approved=True,
            executed=True,
            result_meta=meta,
            timings=timings,
        )
        with self._lock:
            record.run_id = run_id
        self._safe_message(
            record.conversation_id,
            "assistant",
            answer or "Query executed; no narrative answer was generated.",
            {
                "plan_id": record.plan_id,
                "run_id": run_id,
                "kind": "result",
                "result_meta": meta,
                "trace_id": trace_id,
            },
        )
        log_event(
            "api_execute_complete",
            logger=logger,
            plan_id=record.plan_id,
            run_id=run_id,
            dialect=plan.dialect.value,
            rows=len(records),
            execute_s=execute_s,
            interpret_s=interpret_s,
        )
        return {
            "plan_id": record.plan_id,
            "run_id": run_id,
            "question": plan.question,
            "dialect": plan.dialect.value,
            "query_text": plan.query_text,
            "query_hash": record.query_hash,
            "intent_summary": plan.intent.plain_english(),
            "evaluator": plan.evaluator.to_dict(),
            "risk": plan.risk.to_dict(),
            "result_meta": meta,
            "records": records,
            "raw": raw,
            "answer": answer,
            "interpret_error": interpret_error,
            "trace_id": trace_id,
            "executed_at": datetime.now(timezone.utc).isoformat(),
            "timings": timings,
        }

    def _audit(
        self,
        record: PlanRecord,
        *,
        approved: bool,
        executed: bool,
        error: str | None = None,
        result_meta: dict | None = None,
        timings: dict | None = None,
    ) -> int | None:
        plan = record.plan
        try:
            return self._audit_store.log_run(
                question=plan.question,
                intent=plan.intent.to_dict(),
                query_text=plan.query_text,
                dialect=plan.dialect.value,
                evaluator=plan.evaluator.to_dict(),
                risk=plan.risk.to_dict(),
                policy=ApprovalPolicy.ALWAYS.value,
                approved=approved,
                executed=executed,
                result_meta=result_meta or {},
                timings=timings or {},
                error=error,
                trace_id=plan.trace_id or None,
                conversation_id=record.conversation_id,
                original_question=(
                    plan.original_question or None
                    if (plan.original_question or "").casefold()
                    != plan.question.casefold()
                    else None
                ),
            )
        except Exception as exc:  # noqa: BLE001 - audit failures are logged
            log_exception(
                "api_audit_failed",
                exc,
                logger=logger,
                plan_id=record.plan_id,
                executed=executed,
            )
            return None

    # ── entity quick lookup ──────────────────────────────────────────────────

    def suggest_lookup(self, request: LookupSuggestRequest) -> dict[str, Any]:
        settings = self.settings
        model = self._semantic_model(settings)
        try:
            value = clean_value(request.value)
            kind = detect_value_kind(value)
            candidates = suggest_fields(value, model)
        except EntityError as exc:
            raise ApiError(422, str(exc)) from exc
        return {
            "value": value,
            "kind": kind,
            "candidates": [candidate.to_dict() for candidate in candidates],
        }

    def lookup(self, request: LookupRequest) -> dict[str, Any]:
        settings = self.settings
        from_ts, to_ts = self._validated_window(request.from_ts, request.to_ts)
        conversation_id = request.conversation_id or None
        if conversation_id and self._conversations.get(conversation_id) is None:
            raise ApiError(
                404, "Conversation not found.", conversation_id=conversation_id
            )

        provider = self._build_provider(settings)
        client = self._build_es(settings) if self.es_connected else None
        esql_available = self._es_snapshot().esql_available if client else False
        pipeline = self._build_pipeline(
            provider, client, esql_available=esql_available
        )
        model = self._semantic_model(settings)

        try:
            plan = pipeline.plan_lookup(
                request.value,
                field=request.field,
                index=settings.index,
                time_field=settings.time_field,
                from_ts=from_ts,
                to_ts=to_ts,
                domain=settings.domain,
                mapping=settings.mapping,
                semantic_model=model,
            )
        except EntityError as exc:
            raise ApiError(422, str(exc)) from exc
        except (PipelineError, LLMError, ESError) as exc:
            log_exception(
                "api_lookup_failed", exc, logger=logger, index=settings.index
            )
            raise ApiError(502, f"Lookup planning failed: {exc}") from exc

        record = self._store_plan(
            plan,
            settings,
            requested_from=from_ts,
            requested_to=to_ts,
            conversation_id=conversation_id,
        )
        self._record_plan_messages(record, "")
        log_event(
            "api_lookup_ready",
            logger=logger,
            plan_id=record.plan_id,
            dialect=plan.dialect.value,
            conversation_id=conversation_id,
        )
        return self._plan_payload(record)

    # ── conversations ────────────────────────────────────────────────────────

    def create_conversation(self, request: ConversationCreate) -> dict[str, Any]:
        conversation = self._conversations.create(request.title)
        return {"conversation": conversation.to_dict()}

    def list_conversations(self, limit: int = 50) -> dict[str, Any]:
        items = [item.to_dict() for item in self._conversations.list(limit)]
        return {"conversations": items}

    def get_conversation(self, conversation_id: str) -> dict[str, Any]:
        conversation = self._conversations.get(conversation_id)
        if conversation is None:
            raise ApiError(404, "Conversation not found.", conversation_id=conversation_id)
        messages = self._conversations.messages(conversation_id, limit=100)
        return {
            "conversation": conversation.to_dict(),
            "messages": [message.to_dict() for message in messages],
        }

    def rename_conversation(
        self, conversation_id: str, request: ConversationPatch
    ) -> dict[str, Any]:
        conversation = self._conversations.rename(conversation_id, request.title)
        if conversation is None:
            raise ApiError(404, "Conversation not found.", conversation_id=conversation_id)
        return {"conversation": conversation.to_dict()}

    def delete_conversation(self, conversation_id: str) -> dict[str, Any]:
        if not self._conversations.delete(conversation_id):
            raise ApiError(404, "Conversation not found.", conversation_id=conversation_id)
        return {"ok": True, "conversation_id": conversation_id}

    # ── persistent canvas ────────────────────────────────────────────────────

    def _require_conversation(self, conversation_id: str) -> None:
        if self._conversations.get(conversation_id) is None:
            raise ApiError(
                404, "Conversation not found.", conversation_id=conversation_id
            )

    def canvas_list(self, conversation_id: str) -> dict[str, Any]:
        self._require_conversation(conversation_id)
        items = [item.to_dict() for item in self._canvas.list(conversation_id)]
        return {"items": items, "conversation_id": conversation_id}

    def canvas_add(self, request: CanvasItemCreate) -> dict[str, Any]:
        self._require_conversation(request.conversation_id)
        item = self._canvas.add(
            request.conversation_id,
            kind=request.kind,
            title=request.title,
            subtitle=request.subtitle,
            answer=request.answer,
            headline=request.headline,
            series=[point.model_dump() for point in request.series],
            source_run_id=request.source_run_id,
        )
        if item is None:
            raise ApiError(422, "Canvas card title must not be empty.")
        return {"item": item.to_dict()}

    def canvas_delete(self, conversation_id: str, item_id: str) -> dict[str, Any]:
        self._require_conversation(conversation_id)
        if not self._canvas.delete(conversation_id, item_id):
            raise ApiError(404, "Canvas card not found.", item_id=item_id)
        return {"ok": True, "item_id": item_id}

    def canvas_clear(self, conversation_id: str) -> dict[str, Any]:
        self._require_conversation(conversation_id)
        count = self._canvas.clear(conversation_id)
        return {"ok": True, "cleared": count}

    # ── audit, feedback, logs, presets ───────────────────────────────────────

    def feedback(self, request: FeedbackRequest) -> dict[str, Any]:
        self._audit_store.log_feedback(
            request.run_id, request.rating, request.comment
        )
        return {"ok": True, "run_id": request.run_id}

    def recent_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 100))
        return self._audit_store.recent_runs(limit)

    def logs(self, lines: int = 200) -> dict[str, Any]:
        lines = max(1, min(int(lines), 2000))
        return {"path": str(log_path()), "text": tail_log(lines)}

    @staticmethod
    def presets() -> list[dict[str, Any]]:
        return [
            {
                "key": preset.key,
                "label": preset.label,
                "index": preset.index,
                "time_field": preset.time_field,
                "domain": preset.domain,
                "mapping": preset.mapping,
            }
            for preset in PRESETS.values()
        ]
