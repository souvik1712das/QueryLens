"""Query pipeline: intent → generation → validation → evaluator → HITL → execute."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Iterator

from querylens.config import Dialect
from querylens.es.client import ESClient
from querylens.es.dialect import choose_dialect
from querylens.es.schema import SemanticModel
from querylens.llm.base import LLMProvider
from querylens.logging_config import (
    bind_trace_id,
    get_logger,
    log_event,
    log_exception,
)
from querylens.query.entity import (
    MAX_LOOKUP_ROWS,
    build_lookup_body,
    clean_value,
    resolve_field,
)
from querylens.query.evaluator import EvaluatorReport, run_evaluator
from querylens.query.intent import (
    IntentError,
    IntentSpec,
    apply_question_shape_hints,
)
from querylens.query.normalizer import result_meta, summarize_result
from querylens.query.policy import RiskAssessment, assess_risk
from querylens.query.rewrite import RewriteResult, rewrite_question
from querylens.query.prompts import (
    DSL_OUTPUT_SCHEMA,
    ESQL_OUTPUT_SCHEMA,
    INTENT_SCHEMA,
    build_generate_prompt,
    build_intent_prompt,
    build_interpret_prompt,
)
from querylens.query.validators import (
    ValidationResult,
    cap_document_size,
    cap_esql_limit,
    coerce_dsl_body,
    repair_dsl_body,
    repair_esql,
    validate_esql,
    validate_intent,
    validate_query,
)

logger = get_logger("query.pipeline")


class PipelineError(RuntimeError):
    """Raised when the pipeline cannot produce a usable plan or execute it."""


@dataclass
class PlanResult:
    question: str
    intent: IntentSpec
    dialect: Dialect
    dialect_reason: str
    query: dict | str | None
    query_text: str
    evaluator: EvaluatorReport
    validation: ValidationResult
    risk: RiskAssessment
    attempts: int
    elapsed_s: float
    trace_id: str = ""
    notes: str = ""
    error: str | None = None
    original_question: str = ""
    rewrite: dict[str, Any] | None = None

    @property
    def ready(self) -> bool:
        return (
            self.error is None
            and self.query is not None
            and self.validation.ok
            and self.evaluator.passed
        )


class QueryPipeline:
    def __init__(
        self,
        provider: LLMProvider,
        es_client: ESClient | None = None,
        *,
        max_evaluator_loops: int = 2,
        esql_available: bool = False,
    ) -> None:
        self.provider = provider
        self.es_client = es_client
        self.max_evaluator_loops = max(0, max_evaluator_loops)
        self.esql_available = esql_available

    # ── planning ─────────────────────────────────────────────────────────────

    def plan(
        self,
        question: str,
        *,
        index: str,
        time_field: str,
        from_ts: str,
        to_ts: str,
        domain: str,
        mapping: str,
        semantic_model: SemanticModel | None = None,
        dialect_preference: Dialect = Dialect.AUTO,
        feedback: str | None = None,
        history: list[dict] | None = None,
    ) -> PlanResult:
        started = time.time()
        trace_id = bind_trace_id()

        original_question = (question or "").strip()
        rewrite: RewriteResult = rewrite_question(self.provider, original_question, history)
        question = rewrite.question
        if rewrite.rewritten:
            log_event(
                "question_rewritten",
                logger=logger,
                turns=rewrite.history_turns,
                reason=rewrite.reason,
            )

        log_event(
            "plan_start",
            logger=logger,
            question=question,
            index=index,
            time_field=time_field,
            from_ts=from_ts,
            to_ts=to_ts,
            dialect_preference=dialect_preference.value,
            esql_available=self.esql_available,
        )
        model = semantic_model or SemanticModel.from_context(
            index, time_field, domain, mapping
        )
        dialect, dialect_reason = choose_dialect(
            question, dialect_preference, esql_available=self.esql_available
        )
        log_event(
            "dialect_selected",
            logger=logger,
            dialect=dialect.value,
            reason=dialect_reason,
        )

        intent = self._generate_intent(
            question,
            index=index,
            time_field=time_field,
            from_ts=from_ts,
            to_ts=to_ts,
            domain=domain,
            mapping=mapping,
            model=model,
        )

        evaluator = EvaluatorReport(
            verdict="revise", confidence=0.0, issues=[], error="evaluator did not run"
        )
        validation = ValidationResult()
        query: dict | str | None = None
        query_text = ""
        notes = ""
        attempts = 0
        feedback_text = feedback

        for attempt in range(self.max_evaluator_loops + 1):
            attempts = attempt + 1
            log_event(
                "generation_attempt",
                logger=logger,
                attempt=attempts,
                dialect=dialect.value,
            )
            output_schema = (
                ESQL_OUTPUT_SCHEMA if dialect is Dialect.ESQL else DSL_OUTPUT_SCHEMA
            )
            prompt = build_generate_prompt(
                question,
                intent,
                dialect=dialect,
                index=index,
                time_field=time_field,
                from_ts=from_ts,
                to_ts=to_ts,
                domain=domain,
                mapping=mapping,
                feedback=feedback_text,
            )
            payload = self.provider.generate_json(
                prompt, output_schema, temperature=0.1
            )
            notes = str(payload.get("notes") or "")
            log_event(
                "generation_payload",
                logger=logger,
                level=logging.DEBUG,
                attempt=attempts,
                payload=payload,
            )

            if dialect is Dialect.ESQL:
                query = payload.get("query")
                if not isinstance(query, str) or not query.strip():
                    log_event(
                        "generation_unusable",
                        logger=logger,
                        attempt=attempts,
                        reason="missing_esql_string",
                        payload_keys=sorted(payload),
                    )
                    feedback_text = "The 'query' field must be a non-empty ES|QL string."
                    continue
                query_text, repairs = repair_esql(query.strip())
                if intent.expected_shape == "documents":
                    query_text, limit_repairs = cap_esql_limit(query_text)
                    repairs.extend(limit_repairs)
                if repairs:
                    log_event(
                        "esql_repaired",
                        logger=logger,
                        attempt=attempts,
                        repairs=repairs,
                    )
                query = query_text
            else:
                # Accept the new "search_body" wrapper, the legacy "query"
                # wrapper, a flattened body, or a bare clause.
                query = coerce_dsl_body(payload)
                if query is None:
                    log_event(
                        "generation_unusable",
                        logger=logger,
                        attempt=attempts,
                        reason="no_search_body",
                        payload_keys=sorted(payload),
                    )
                    feedback_text = (
                        "Return a complete Elasticsearch search body under "
                        "'search_body' (with a top-level 'query' or 'aggs'), "
                        "not a bare query clause."
                    )
                    continue
                query, repairs = repair_dsl_body(query)
                if intent.expected_shape == "documents":
                    query, size_repairs = cap_document_size(query)
                    repairs.extend(size_repairs)
                if repairs:
                    log_event(
                        "dsl_repaired",
                        logger=logger,
                        attempt=attempts,
                        repairs=repairs,
                    )
                query_text = json.dumps(query, indent=2)

            validation = validate_query(
                query,
                dialect,
                model,
                expected_shape=intent.expected_shape,
                intent=intent,
            )
            if validation.blockers:
                log_event(
                    "validation_blocked",
                    logger=logger,
                    attempt=attempts,
                    dialect=dialect.value,
                    issues=validation.summary(),
                )
                feedback_text = (
                    "Fix these deterministic validation issues:\n"
                    + validation.summary()
                )
                continue

            evaluator = run_evaluator(
                self.provider,
                question,
                intent,
                query_text,
                dialect=dialect,
                domain=domain,
                mapping=mapping,
                model=model,
            )
            log_event(
                "evaluator_result",
                logger=logger,
                attempt=attempts,
                verdict=evaluator.verdict,
                confidence=evaluator.confidence,
                issues=len(evaluator.issues),
                blockers=len(evaluator.blockers),
                warnings=len(evaluator.warnings),
                error=evaluator.error,
            )
            if evaluator.passed:
                break

            feedback_text = (
                "The evaluator found these issues:\n" + evaluator.feedback_text()
            )

        if query is None:
            validation = ValidationResult(
                validation.issues
                + [
                    _no_query_issue()
                ]
            )

        risk = assess_risk(
            intent,
            query_text,
            dialect=dialect,
            model=model,
        )
        elapsed = round(time.time() - started, 2)
        log_event(
            "plan_complete",
            logger=logger,
            ready=(
                query is not None
                and validation.ok
                and evaluator.passed
                and query_text != ""
            ),
            dialect=dialect.value,
            attempts=attempts,
            elapsed_s=elapsed,
            validation_ok=validation.ok,
            evaluator_passed=evaluator.passed,
            evaluator_warnings=len(evaluator.warnings),
            risk=risk.level,
            query_chars=len(query_text),
        )
        return PlanResult(
            question=question,
            intent=intent,
            dialect=dialect,
            dialect_reason=dialect_reason,
            query=query,
            query_text=query_text,
            evaluator=evaluator,
            validation=validation,
            risk=risk,
            attempts=attempts,
            elapsed_s=elapsed,
            trace_id=trace_id,
            notes=notes,
            original_question=original_question,
            rewrite=rewrite.to_dict(),
        )

    def plan_lookup(
        self,
        value: str,
        *,
        field: str | None = None,
        index: str,
        time_field: str,
        from_ts: str,
        to_ts: str,
        domain: str,
        mapping: str,
        semantic_model: SemanticModel | None = None,
        size: int = MAX_LOOKUP_ROWS,
    ) -> PlanResult:
        """Build a bounded document lookup without an LLM generation call.

        Field detection and the DSL body are deterministic, but the plan still
        goes through deterministic validation, the Evaluator, risk scoring, and
        the same approval hash as any generated query.
        """
        started = time.time()
        trace_id = bind_trace_id()
        cleaned = clean_value(value)
        model = semantic_model or SemanticModel.from_context(
            index, time_field, domain, mapping
        )
        candidate = resolve_field(cleaned, model, field)
        question = (
            f"Find up to {MAX_LOOKUP_ROWS} documents where "
            f"{candidate.query_field} equals {cleaned}"
        )

        intent = IntentSpec.from_dict(
            {
                "metric": {"type": "none"},
                "filters": [
                    {"field": candidate.query_field, "op": "eq", "value": cleaned}
                ],
                "group_by": [],
                "time_range": {"from": from_ts, "to": to_ts},
                "expected_shape": "documents",
                "limit": MAX_LOOKUP_ROWS,
                "sort": {"field": time_field, "order": "desc"},
                "assumptions": [
                    f"Quick lookup resolved the value to {candidate.query_field}.",
                    "Document retrieval is capped at 20 newest records.",
                ],
            }
        )

        query = build_lookup_body(
            candidate,
            cleaned,
            time_field=time_field,
            from_ts=from_ts,
            to_ts=to_ts,
            size=size,
        )
        query, repairs = repair_dsl_body(query)
        if repairs:
            log_event("dsl_repaired", logger=logger, repairs=repairs)
        query_text = json.dumps(query, indent=2)

        validation = validate_query(
            query,
            Dialect.DSL,
            model,
            expected_shape="documents",
            intent=intent,
        )
        evaluator = run_evaluator(
            self.provider,
            question,
            intent,
            query_text,
            dialect=Dialect.DSL,
            domain=domain,
            mapping=mapping,
            model=model,
        )
        risk = assess_risk(intent, query_text, dialect=Dialect.DSL, model=model)
        elapsed = round(time.time() - started, 2)
        log_event(
            "lookup_plan_ready",
            logger=logger,
            field=candidate.query_field,
            kind=candidate.kind,
            confidence=candidate.confidence,
            validation_ok=validation.ok,
            evaluator_passed=evaluator.passed,
            elapsed_s=elapsed,
        )
        return PlanResult(
            question=question,
            intent=intent,
            dialect=Dialect.DSL,
            dialect_reason="Quick lookup uses exact-match DSL on a keyword field.",
            query=query,
            query_text=query_text,
            evaluator=evaluator,
            validation=validation,
            risk=risk,
            attempts=1,
            elapsed_s=elapsed,
            trace_id=trace_id,
            notes=f"Quick lookup on {candidate.query_field} ({candidate.reason}).",
            original_question=cleaned,
        )

    def _generate_intent(
        self,
        question: str,
        *,
        index: str,
        time_field: str,
        from_ts: str,
        to_ts: str,
        domain: str,
        mapping: str,
        model: SemanticModel,
    ) -> IntentSpec:
        feedback: str | None = None
        last_error: Exception | None = None
        for _ in range(2):
            prompt = build_intent_prompt(
                question,
                index=index,
                time_field=time_field,
                from_ts=from_ts,
                to_ts=to_ts,
                domain=domain,
                mapping=mapping,
            )
            if feedback:
                prompt += (
                    f"\n\nPrevious attempt was invalid: {feedback}\n"
                    "Return a corrected JSON object only."
                )
            data = self.provider.generate_json(prompt, INTENT_SCHEMA, temperature=0.0)
            try:
                intent = IntentSpec.from_dict(data)
            except IntentError as exc:
                last_error = exc
                feedback = str(exc)
                log_event(
                    "intent_invalid",
                    logger=logger,
                    level=logging.WARNING,
                    error=str(exc),
                )
                continue
            shape_hints = apply_question_shape_hints(intent, question)
            if shape_hints:
                log_event(
                    "intent_shape_hint",
                    logger=logger,
                    hints=shape_hints,
                    expected_shape=intent.expected_shape,
                    metric=intent.metric,
                )
            validation = validate_intent(intent, model)
            if validation.blockers:
                last_error = PipelineError(validation.summary())
                feedback = validation.summary()
                log_event(
                    "intent_invalid",
                    logger=logger,
                    level=logging.WARNING,
                    issues=validation.summary(),
                )
                continue
            log_event(
                "intent_ready",
                logger=logger,
                metric=intent.metric,
                filters=intent.filters,
                group_by=intent.group_by,
                expected_shape=intent.expected_shape,
            )
            return intent
        log_exception("intent_failed", last_error or PipelineError("unknown"), logger=logger)
        raise PipelineError(f"Could not produce a valid intent: {last_error}")

    # ── execution ────────────────────────────────────────────────────────────

    def execute(self, plan: PlanResult, *, index: str) -> dict:
        if plan.trace_id:
            bind_trace_id(plan.trace_id)
        if self.es_client is None:
            raise PipelineError("No Elasticsearch connection is configured.")
        if plan.query is None:
            raise PipelineError("No query is available to execute.")
        log_event(
            "execute_start",
            logger=logger,
            dialect=plan.dialect.value,
            index=index,
            query_chars=len(plan.query_text),
            risk=plan.risk.level,
        )
        try:
            if plan.dialect is Dialect.ESQL:
                if not isinstance(plan.query, str):
                    raise PipelineError("ES|QL plan does not contain a query string.")
                raw = self.es_client.esql(plan.query)
            else:
                if not isinstance(plan.query, dict):
                    raise PipelineError("DSL plan does not contain a search body.")
                raw = self.es_client.search(index, plan.query)
        except Exception as exc:
            log_exception(
                "execute_failed",
                exc,
                logger=logger,
                dialect=plan.dialect.value,
                index=index,
                query=plan.query_text,
            )
            raise
        log_event(
            "execute_complete",
            logger=logger,
            dialect=plan.dialect.value,
            index=index,
            meta=result_meta(raw, plan.dialect),
        )
        return raw

    def validate_edited(
        self,
        plan: PlanResult,
        edited_text: str,
        model: SemanticModel,
    ) -> tuple[dict | str | None, ValidationResult]:
        if plan.dialect is Dialect.ESQL:
            edited_text, repairs = repair_esql(edited_text.strip())
            if repairs:
                log_event(
                    "esql_repaired",
                    logger=logger,
                    dialect=plan.dialect.value,
                    repairs=repairs,
                )
            validation = validate_esql(
                edited_text,
                model,
                expected_shape=plan.intent.expected_shape,
            )
            log_event(
                "edited_validation",
                logger=logger,
                dialect=plan.dialect.value,
                ok=validation.ok,
                issues=validation.summary(),
            )
            return (edited_text, validation) if validation.ok else (None, validation)

        query = coerce_dsl_body(edited_text)
        if query is None:
            validation = ValidationResult(
                [
                    _syntax_issue(
                        "Edited query must be a complete Elasticsearch search body "
                        "JSON object (with a top-level 'query' or 'aggs')."
                    )
                ]
            )
        else:
            query, repairs = repair_dsl_body(query)
            if repairs:
                log_event(
                    "dsl_repaired",
                    logger=logger,
                    dialect=plan.dialect.value,
                    repairs=repairs,
                )
            validation = validate_query(
                query,
                Dialect.DSL,
                model,
                expected_shape=plan.intent.expected_shape,
                intent=plan.intent,
            )
        log_event(
            "edited_validation",
            logger=logger,
            dialect=plan.dialect.value,
            ok=validation.ok,
            issues=validation.summary(),
        )
        return (query, validation) if validation.ok and query is not None else (None, validation)

    # ── interpretation ───────────────────────────────────────────────────────

    def interpret(self, question: str, raw: dict, dialect: Dialect) -> str:
        log_event("interpret_start", logger=logger, dialect=dialect.value, question=question)
        prompt = build_interpret_prompt(question, summarize_result(raw, dialect))
        try:
            answer = self.provider.generate_text(prompt, temperature=0.2)
        except Exception as exc:
            log_exception("interpret_failed", exc, logger=logger, dialect=dialect.value)
            raise
        log_event("interpret_complete", logger=logger, answer_chars=len(answer))
        return answer

    def stream_interpret(
        self, question: str, raw: dict, dialect: Dialect
    ) -> Iterator[str]:
        log_event("interpret_stream_start", logger=logger, dialect=dialect.value, question=question)
        prompt = build_interpret_prompt(question, summarize_result(raw, dialect))
        chunks: list[str] = []
        try:
            for chunk in self.provider.stream_text(prompt, temperature=0.2):
                chunks.append(chunk)
                yield chunk
        except Exception as exc:
            log_exception("interpret_stream_failed", exc, logger=logger, dialect=dialect.value)
            raise
        log_event(
            "interpret_stream_complete",
            logger=logger,
            answer_chars=sum(len(chunk) for chunk in chunks),
        )


def _no_query_issue():
    from querylens.query.validators import ValidationIssue

    return ValidationIssue(
        "blocker",
        "invalid_syntax",
        "The model did not produce a usable query after the allowed attempts.",
    )


def _syntax_issue(message: str):
    from querylens.query.validators import ValidationIssue

    return ValidationIssue("blocker", "invalid_syntax", message)
