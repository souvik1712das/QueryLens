"""QueryLens v4 Streamlit UI — HITL-first chat over live Elasticsearch data."""

from __future__ import annotations

import html
import json
from datetime import datetime, timedelta, timezone

import pandas as pd
import streamlit as st

from querylens.config import (
    AppConfig,
    ApprovalPolicy,
    Dialect,
    ESConfig,
    ProviderConfig,
)
from querylens.es.client import ESClient
from querylens.es.schema import SemanticModel, discover
from querylens.llm.factory import build_provider
from querylens.logging_config import (
    configure_logging,
    current_trace_id,
    get_logger,
    log_event,
    log_exception,
    log_path,
    read_log_bytes,
    tail_log,
    trace_context,
)
from querylens.presets import TRANSACTION_LOG_PRESET
from querylens.query.evaluator import run_evaluator
from querylens.query.normalizer import records_from_result, result_meta
from querylens.query.pipeline import PipelineError, PlanResult, QueryPipeline
from querylens.query.policy import assess_risk
from querylens.store.db import AuditStore
from querylens.ui.theme import CSS
from querylens.version import __version__

logger = get_logger("ui")

TIME_PRESETS = [
    "15 min",
    "1 hour",
    "6 hours",
    "12 hours",
    "24 hours",
    "Today",
    "Yesterday",
    "7 days",
    "15 days",
    "30 days",
    "Custom",
]

PRESET_DELTAS = {
    "15 min": timedelta(minutes=15),
    "1 hour": timedelta(hours=1),
    "6 hours": timedelta(hours=6),
    "12 hours": timedelta(hours=12),
    "24 hours": timedelta(hours=24),
    "7 days": timedelta(days=7),
    "15 days": timedelta(days=15),
    "30 days": timedelta(days=30),
}


# ── helpers ──────────────────────────────────────────────────────────────────

def iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def resolve_time_range(
    preset: str, custom_from: datetime | None = None, custom_to: datetime | None = None
) -> tuple[datetime, datetime]:
    now = datetime.now(timezone.utc)
    if preset in PRESET_DELTAS:
        return now - PRESET_DELTAS[preset], now
    if preset == "Today":
        return datetime(now.year, now.month, now.day, tzinfo=timezone.utc), now
    if preset == "Yesterday":
        start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc) - timedelta(days=1)
        end = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
        return start, end
    if preset == "Custom" and custom_from and custom_to:
        return custom_from, custom_to
    return now - timedelta(hours=24), now


@st.cache_data(ttl=20, show_spinner=False)
def _cached_models(base_url: str) -> list[str]:
    try:
        provider = build_provider(ProviderConfig(base_url=base_url, model=""))
        return provider.list_models()
    except Exception:
        return []


def _init_state() -> None:
    ss = st.session_state
    env = AppConfig.from_env()
    ss.setdefault("ql_chat", [])
    ss.setdefault("ql_ollama_url", env.provider.base_url or "http://localhost:11434")
    ss.setdefault("ql_model", env.provider.model)
    ss.setdefault("ql_model_select", env.provider.model)
    ss.setdefault("ql_es_host", env.es.host)
    ss.setdefault("ql_es_user", env.es.username or "elastic")
    ss.setdefault("ql_es_pass", env.es.password)
    ss.setdefault("ql_es_api_key", env.es.api_key)
    ss.setdefault("ql_es_auth", "api_key" if env.es.api_key else "basic")
    ss.setdefault("ql_es_verify", env.es.verify_tls)
    ss.setdefault("ql_es_connected", False)
    ss.setdefault("ql_es_connected_host", "")
    ss.setdefault("ql_es_info", {})
    ss.setdefault("ql_es_error", "")
    ss.setdefault("ql_esql_available", False)
    ss.setdefault("ql_index", TRANSACTION_LOG_PRESET.index)
    ss.setdefault("ql_time_field", TRANSACTION_LOG_PRESET.time_field)
    ss.setdefault("ql_domain", TRANSACTION_LOG_PRESET.domain)
    ss.setdefault("ql_mapping", TRANSACTION_LOG_PRESET.mapping)
    ss.setdefault("ql_dialect", env.dialect.value)
    ss.setdefault("ql_time_preset", "24 hours")
    ss.setdefault("ql_discovered_model", None)


def _build_provider():
    ss = st.session_state
    env = AppConfig.from_env().provider
    return build_provider(
        ProviderConfig(
            base_url=ss.ql_ollama_url,
            model=ss.get("ql_model", ""),
            timeout=env.timeout,
            temperature=env.temperature,
        )
    )


def _current_es_config() -> ESConfig:
    ss = st.session_state
    return ESConfig(
        host=ss.ql_es_host.strip(),
        username=ss.ql_es_user,
        password=ss.ql_es_pass,
        api_key=ss.ql_es_api_key,
        verify_tls=ss.ql_es_verify,
        environment="production",
    )


def _build_es_client() -> ESClient | None:
    ss = st.session_state
    if not ss.get("ql_es_connected"):
        return None
    current_host = ss.ql_es_host.strip().rstrip("/")
    connected_host = (ss.get("ql_es_connected_host") or "").rstrip("/")
    if connected_host and current_host != connected_host:
        # Never reuse capabilities (especially ES|QL availability) from a
        # different cluster.
        ss.ql_es_connected = False
        ss.ql_esql_available = False
        ss.ql_es_error = "Cluster URL changed — test the connection again."
        return None
    return ESClient.from_config(_current_es_config())


def _semantic_model() -> SemanticModel:
    ss = st.session_state
    discovered = ss.get("ql_discovered_model")
    if isinstance(discovered, SemanticModel) and discovered.index == ss.ql_index:
        return discovered
    return SemanticModel.from_context(
        ss.ql_index, ss.ql_time_field, ss.ql_domain, ss.ql_mapping
    )


def _semantic_model_for(entry: dict) -> SemanticModel:
    discovered = st.session_state.get("ql_discovered_model")
    if isinstance(discovered, SemanticModel) and discovered.index == entry["index"]:
        return discovered
    return SemanticModel.from_context(
        entry["index"], entry["time_field"], entry["domain"], entry["mapping"]
    )


def _chip(text: str, css_class: str = "ql-chip") -> str:
    return f"<span class='{css_class}'>{html.escape(str(text))}</span>"


def _risk_badge(level: str) -> str:
    css = {
        "high": "ql-badge-err",
        "medium": "ql-badge-warn",
        "low": "ql-badge-ok",
    }.get(level, "ql-badge-info")
    return _chip(f"risk: {level}", css)


# ── sidebar ──────────────────────────────────────────────────────────────────

def _render_sidebar() -> None:
    ss = st.session_state
    with st.sidebar:
        st.markdown(
            "<div style='font-size:1rem;font-weight:700;color:#a78bfa;'>⚙️ Configuration</div>",
            unsafe_allow_html=True,
        )
        st.caption(f"QueryLens {__version__} · self-hosted · HITL enforced")

        if st.button("📦 Load Transaction Log preset", key="ql_btn_preset", use_container_width=True):
            ss.ql_index = TRANSACTION_LOG_PRESET.index
            ss.ql_time_field = TRANSACTION_LOG_PRESET.time_field
            ss.ql_domain = TRANSACTION_LOG_PRESET.domain
            ss.ql_mapping = TRANSACTION_LOG_PRESET.mapping
            ss.ql_discovered_model = None
            st.rerun()

        with st.expander("🤖 Local LLM (Ollama)", expanded=True):
            url = st.text_input("Ollama URL", key="ql_ollama_url")

            models = _cached_models(url)
            if models:
                if ss.get("ql_model_select") not in models:
                    ss.ql_model_select = models[0]
                model = st.selectbox("Model", options=models, key="ql_model_select")
                ss.ql_model = model
            else:
                st.warning("Provider not reachable — start it or enter a model manually.")
                manual = st.text_input(
                    "Model (manual)",
                    key="ql_model_manual",
                    value=ss.get("ql_model", ""),
                )
                ss.ql_model = manual.strip()

        with st.expander("🔌 Elasticsearch (read-only)", expanded=True):
            st.text_input(
                "Cluster URL",
                key="ql_es_host",
                placeholder="https://my-cluster.example.com:9200",
            )
            auth = st.radio(
                "Authentication",
                options=["basic", "api_key"],
                horizontal=True,
                key="ql_es_auth",
                format_func=lambda value: "User/password" if value == "basic" else "API key",
            )
            if auth == "basic":
                st.text_input("Username", key="ql_es_user")
                st.text_input("Password", type="password", key="ql_es_pass")
            else:
                st.text_input("API key", type="password", key="ql_es_api_key")
            st.checkbox("Verify TLS certificate", key="ql_es_verify")

            if st.button("🔌 Test connection", key="ql_btn_connect", use_container_width=True):
                config = _current_es_config()
                if not config.host:
                    st.error("Enter a cluster URL first.")
                else:
                    with st.spinner("Connecting…"):
                        try:
                            client = ESClient.from_config(config)
                            health = client.cluster_health()
                            capabilities = client.capabilities()
                            ss.ql_es_connected = True
                            ss.ql_es_connected_host = config.host.strip().rstrip("/")
                            ss.ql_es_error = ""
                            ss.ql_es_info = {
                                "cluster": health.get("cluster_name", "?"),
                                "status": health.get("status", "?"),
                                "nodes": health.get("number_of_nodes", "?"),
                                "version": capabilities.version,
                                "esql": capabilities.esql_available,
                            }
                            ss.ql_esql_available = capabilities.esql_available
                            log_event(
                                "es_connection_ok",
                                logger=logger,
                                host=config.host,
                                cluster=health.get("cluster_name"),
                                version=capabilities.version,
                                esql_available=capabilities.esql_available,
                            )
                        except Exception as exc:
                            ss.ql_es_connected = False
                            ss.ql_es_connected_host = ""
                            ss.ql_esql_available = False
                            ss.ql_es_error = str(exc)
                            log_exception(
                                "es_connection_failed",
                                exc,
                                logger=logger,
                                host=config.host,
                            )

            if ss.ql_es_connected:
                info = ss.ql_es_info
                st.markdown(
                    _chip(
                        f"✅ {info.get('cluster')} · {info.get('status')} · {info.get('version')}",
                        "ql-badge-ok",
                    ),
                    unsafe_allow_html=True,
                )
                st.caption(
                    f"ES|QL: {'available' if info.get('esql') else 'unavailable'}"
                )
            elif ss.ql_es_error:
                st.markdown(
                    _chip(f"❌ {ss.ql_es_error[:120]}", "ql-badge-err"),
                    unsafe_allow_html=True,
                )
            else:
                st.markdown(
                    _chip("⚫ Not connected", "ql-badge-info"),
                    unsafe_allow_html=True,
                )

            if st.button(
                "🧠 Auto-discover schema",
                key="ql_btn_discover",
                use_container_width=True,
                disabled=not ss.ql_es_connected,
            ):
                client = _build_es_client()
                if client is None:
                    st.error("Connect Elasticsearch first.")
                else:
                    with st.spinner("Reading mapping and sampling documents…"):
                        try:
                            model = discover(client, ss.ql_index, ss.ql_time_field)
                            model.domain = ss.ql_domain
                            ss.ql_discovered_model = model
                            ss.ql_mapping = model.mapping_summary
                            if model.time_field:
                                ss.ql_time_field = model.time_field
                            st.rerun()
                        except Exception as exc:
                            st.error(f"Discovery failed: {exc}")

        with st.expander("📑 Index & context", expanded=True):
            st.text_input("Index name", key="ql_index")
            st.text_input("Primary time field", key="ql_time_field")
            st.text_area("Domain context", key="ql_domain", height=150)
            st.text_area("Mapping summary", key="ql_mapping", height=200)

        with st.expander("🧭 Dialect & safety", expanded=False):
            st.selectbox(
                "Query dialect",
                options=[dialect.value for dialect in Dialect],
                key="ql_dialect",
                format_func=lambda value: {
                    "auto": "Auto (recommended)",
                    "esql": "ES|QL",
                    "dsl": "DSL",
                }.get(value, value),
            )
            st.markdown(
                _chip("HITL: approval required for every execution", "ql-badge-warn"),
                unsafe_allow_html=True,
            )
            st.caption(
                "v4 is local-LLM only. Production profiles stay pinned to manual "
                "approval even if the policy is relaxed in a future release."
            )

        with st.expander("🧾 Logs", expanded=False):
            path = log_path()
            st.caption(f"Rotating log: `{path}`")
            log_text = tail_log(150)
            if log_text:
                st.code(log_text, language="text")
            else:
                st.caption("No log entries yet.")
            st.download_button(
                "⬇️ Download log",
                data=read_log_bytes(),
                file_name="querylens.log",
                mime="text/plain",
                key="ql_dl_log",
                use_container_width=True,
            )
            st.caption(
                "Secrets are redacted. Set QUERYLENS_LOG_LEVEL=DEBUG for request "
                "detail, or QUERYLENS_LOG_DIR to relocate the file."
            )

        if st.button("🔄 Reset session", key="ql_reset", use_container_width=True):
            for key in list(ss.keys()):
                del ss[key]
            st.rerun()

        st.markdown("---")
        st.caption("Self-hosted · Apache-2.0 (planned) · no telemetry")


# ── header / time controls ───────────────────────────────────────────────────

def _render_header() -> None:
    ss = st.session_state
    es_ok = ss.ql_es_connected
    index = html.escape(ss.ql_index or "not set")
    time_field = html.escape(ss.ql_time_field or "not set")
    model = html.escape(ss.ql_model or "no model")
    provider = "Ollama"
    dialect = ss.ql_dialect.upper()
    es_text = "ES connected" if es_ok else "ES not connected"
    es_class = "ql-badge-ok" if es_ok else "ql-badge-info"

    st.markdown(
        f"""
        <div class='ql-header'>
          <span style='font-size:1.5rem'>🔍</span>
          <div>
            <div class='ql-title'>QueryLens {__version__}</div>
            <div class='ql-sub'>
              {_chip(f"📑 {index}")}
              {_chip(f"🕐 {time_field}")}
              {_chip(f"🤖 {provider} · {model}")}
              {_chip(f"🧭 {dialect}")}
              {_chip(es_text, es_class)}
            </div>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_time_controls() -> tuple[str, str, float, bool]:
    ss = st.session_state
    columns = st.columns(len(TIME_PRESETS), gap="small")
    for index, preset in enumerate(TIME_PRESETS):
        with columns[index]:
            active = ss.ql_time_preset == preset
            label = ("✓ " if active else "") + preset
            if st.button(
                label,
                key=f"ql_tp_{index}",
                type="primary" if active else "secondary",
                use_container_width=True,
            ):
                ss.ql_time_preset = preset
                st.rerun()

    custom_from = custom_to = None
    now = datetime.now(timezone.utc)
    if ss.ql_time_preset == "Custom":
        col1, col2, col3, col4 = st.columns(4)
        default_from = now - timedelta(hours=24)
        with col1:
            date_from = st.date_input("From date", value=default_from.date(), key="ql_cfd")
        with col2:
            time_from = st.time_input("From time (UTC)", value=default_from.time(), key="ql_cft", step=300)
        with col3:
            date_to = st.date_input("To date", value=now.date(), key="ql_ctd")
        with col4:
            time_to = st.time_input("To time (UTC)", value=now.time(), key="ql_ctt", step=300)
        custom_from = datetime.combine(date_from, time_from, tzinfo=timezone.utc)
        custom_to = datetime.combine(date_to, time_to, tzinfo=timezone.utc)

    from_dt, to_dt = resolve_time_range(ss.ql_time_preset, custom_from, custom_to)
    from_ts, to_ts = iso(from_dt), iso(to_dt)
    delta_days = (to_dt - from_dt).total_seconds() / 86400.0
    range_ok = from_dt < to_dt

    if not range_ok:
        st.markdown(
            "<div class='ql-badge-err'>⚠️ Invalid range — 'From' must be earlier than 'To'.</div>",
            unsafe_allow_html=True,
        )
    elif delta_days > 15:
        st.markdown(
            _chip(
                f"⚠️ Wide range ({delta_days:.1f} days) — beyond the 15-day guardrail.",
                "ql-badge-warn",
            ),
            unsafe_allow_html=True,
        )
    elif delta_days >= 7:
        st.markdown(
            _chip(
                f"⚠️ Long range ({delta_days:.1f} days) — fine-grained queries may be expensive.",
                "ql-badge-warn",
            ),
            unsafe_allow_html=True,
        )

    st.markdown(
        f"<div class='ql-small'>📅 <b>{html.escape(from_ts)}</b> → <b>{html.escape(to_ts)}</b></div>",
        unsafe_allow_html=True,
    )
    return from_ts, to_ts, delta_days, range_ok


# ── plan card (HITL gate) ────────────────────────────────────────────────────

def _render_plan_card(index: int, entry: dict) -> None:
    plan: PlanResult = entry["plan"]
    st.markdown("#### ✅ Query planned — human approval required")

    st.markdown(
        f"<div class='ql-card'><div class='ql-card-title'>What I understood</div>"
        f"<div class='ql-intent'>{html.escape(plan.intent.plain_english())}</div></div>",
        unsafe_allow_html=True,
    )

    evaluator = plan.evaluator
    if evaluator.blockers:
        evaluator_class = "ql-badge-err"
        evaluator_text = f"evaluator blocked ({len(evaluator.blockers)})"
    elif evaluator.warnings:
        evaluator_class = "ql-badge-warn"
        evaluator_text = f"evaluator {len(evaluator.warnings)} warning(s)"
    else:
        evaluator_class = "ql-badge-ok"
        evaluator_text = "evaluator passed"
    meta_items = [
        _chip(f"🧭 {plan.dialect.value.upper()}"),
        _chip(f"🔁 {plan.attempts} attempt(s)"),
        _chip(f"⏱️ {plan.elapsed_s}s"),
        _chip(evaluator_text, evaluator_class),
        _risk_badge(plan.risk.level),
    ]
    if plan.trace_id:
        meta_items.append(_chip(f"🧾 {plan.trace_id}"))
    meta = "".join(meta_items)
    st.markdown(f"<div class='ql-meta'>{meta}</div>", unsafe_allow_html=True)
    st.caption(plan.dialect_reason)

    if plan.risk.reasons:
        st.warning("Risk signals: " + "; ".join(plan.risk.reasons))
    if evaluator.error:
        st.info(evaluator.error)
    if plan.validation.blockers:
        st.error("Deterministic checks failed:\n\n" + plan.validation.summary())
    elif plan.validation.warnings:
        with st.expander("Validation warnings", expanded=False):
            st.text(plan.validation.summary())

    if evaluator.blockers:
        st.error(
            "Evaluator blocked this query:\n\n"
            + "\n".join(f"- {issue.fix}" for issue in evaluator.blockers)
        )
    elif evaluator.warnings:
        st.warning(
            "Evaluator flags — review before approving:\n\n"
            + "\n".join(
                f"- `{issue.category}`: {issue.fix}" for issue in evaluator.warnings
            )
        )

    if evaluator.issues or evaluator.clarification_needed:
        with st.expander(
            "🛡️ Evaluator findings",
            expanded=bool(evaluator.blockers or evaluator.warnings),
        ):
            for issue in evaluator.issues:
                icon = "⛔" if issue.severity == "blocker" else "⚠️"
                st.markdown(
                    f"- {icon} **{issue.severity}** · `{issue.category}` — {issue.fix}"
                )
                st.caption(
                    f"Question evidence: {issue.evidence_question} · "
                    f"Query path: {issue.evidence_query_path}"
                )
            if evaluator.clarification_needed:
                st.info(evaluator.clarification_needed)

    st.markdown(
        "<div class='ql-card-title'>Query — edit before approving if needed</div>",
        unsafe_allow_html=True,
    )
    edited = st.text_area(
        "Query",
        value=plan.query_text,
        height=250,
        key=f"ql_edit_{index}_{entry.get('revision', 0)}",
        label_visibility="collapsed",
    )
    feedback = st.text_input(
        "Regeneration feedback (optional)",
        key=f"ql_regen_feedback_{index}",
        placeholder="e.g. break this down by receiving_partner",
    )

    col1, col2, col3 = st.columns([2, 1.4, 1.2])
    with col1:
        if st.button(
            "▶ Approve & execute",
            key=f"ql_approve_{index}",
            type="primary",
            use_container_width=True,
            disabled=not st.session_state.ql_es_connected,
        ):
            _approve(index, entry, edited)
    with col2:
        if st.button(
            "🔁 Regenerate",
            key=f"ql_regen_{index}",
            use_container_width=True,
        ):
            _regenerate(index, entry, feedback)
    with col3:
        if st.button("✖ Reject", key=f"ql_reject_{index}", use_container_width=True):
            entry["status"] = "rejected"
            st.rerun()

    if not st.session_state.ql_es_connected:
        st.caption("Connect Elasticsearch in the sidebar to execute. Planning uses the configured mapping.")
    if entry.get("exec_error"):
        st.error(entry["exec_error"])


def _audit_run(
    entry: dict,
    *,
    plan: PlanResult | None,
    approved: bool,
    executed: bool,
    error: str | None = None,
    result_meta: dict | None = None,
    timings: dict | None = None,
    trace_id: str | None = None,
) -> int | None:
    """Write an audit row for both successful and failed runs."""
    try:
        return AuditStore().log_run(
            question=entry["question"],
            intent=plan.intent.to_dict() if plan else {},
            query_text=plan.query_text if plan else "",
            dialect=plan.dialect.value if plan else st.session_state.get("ql_dialect", "unknown"),
            evaluator=plan.evaluator.to_dict() if plan else {},
            risk=plan.risk.to_dict() if plan else {},
            policy=ApprovalPolicy.ALWAYS.value,
            approved=approved,
            executed=executed,
            result_meta=result_meta or {},
            timings=timings or {},
            error=error,
            trace_id=trace_id or (plan.trace_id if plan else entry.get("trace_id")),
        )
    except Exception as exc:
        entry["audit_error"] = str(exc)
        log_exception("audit_run_failed", exc, logger=logger, trace_id=trace_id)
        return None


def _approve(index: int, entry: dict, edited_text: str) -> None:
    ss = st.session_state
    plan: PlanResult = entry["plan"]
    model = _semantic_model_for(entry)
    rerun = False
    trace_id = plan.trace_id or current_trace_id()
    with trace_context(plan.trace_id or None):
        try:
            log_event(
                "approval_received",
                logger=logger,
                question=plan.question,
                dialect=plan.dialect.value,
                edited=edited_text.strip() != plan.query_text.strip(),
                es_connected=ss.ql_es_connected,
            )
            provider = _build_provider()
            client = _build_es_client()
            if client is None:
                raise PipelineError("Connect Elasticsearch before executing.")
            pipeline = QueryPipeline(
                provider,
                client,
                max_evaluator_loops=2,
                esql_available=ss.get("ql_esql_available", False),
            )

            query, validation = pipeline.validate_edited(plan, edited_text, model)
            if not validation.ok:
                message = "Edited query failed validation:\n\n" + validation.summary()
                st.error(message)
                _audit_run(
                    entry,
                    plan=plan,
                    approved=True,
                    executed=False,
                    error=message,
                    trace_id=trace_id,
                )
                return

            changed = edited_text.strip() != plan.query_text.strip()
            if changed or not plan.evaluator.passed:
                with st.status("Evaluating query…", expanded=True) as status:
                    evaluator = run_evaluator(
                        provider,
                        plan.question,
                        plan.intent,
                        edited_text,
                        dialect=plan.dialect,
                        domain=entry["domain"],
                        mapping=entry["mapping"],
                        model=model,
                    )
                    status.update(
                        label="Evaluation complete", state="complete", expanded=False
                    )
                if not evaluator.passed:
                    plan.evaluator = evaluator
                    entry["plan"] = plan
                    message = (
                        "The evaluator rejected the edited query:\n\n"
                        + evaluator.feedback_text()
                    )
                    st.error(message)
                    _audit_run(
                        entry,
                        plan=plan,
                        approved=True,
                        executed=False,
                        error=message,
                        trace_id=trace_id,
                    )
                    return
                plan.evaluator = evaluator

            plan.query = query
            plan.query_text = (
                edited_text
                if plan.dialect is Dialect.ESQL
                else json.dumps(query, indent=2)
            )
            plan.validation = validation
            plan.risk = assess_risk(
                plan.intent, plan.query_text, dialect=plan.dialect, model=model
            )

            with st.status("Executing in Elasticsearch…", expanded=True) as status:
                status.write("Running read-only query…")
                raw = pipeline.execute(plan, index=entry["index"])
                status.write("Generating plain-English answer…")
                answer = st.write_stream(
                    pipeline.stream_interpret(plan.question, raw, plan.dialect)
                )
                status.update(label="Complete", state="complete", expanded=False)

            entry["plan"] = plan
            entry["raw_result"] = raw
            entry["human_response"] = answer
            entry["status"] = "executed"
            entry["executed_at"] = datetime.now(timezone.utc).isoformat()
            entry["exec_error"] = None
            entry["trace_id"] = trace_id
            entry["run_id"] = _audit_run(
                entry,
                plan=plan,
                approved=True,
                executed=True,
                result_meta=result_meta(raw, plan.dialect),
                timings={"plan_s": plan.elapsed_s, "attempts": plan.attempts},
                trace_id=trace_id,
            )
            log_event(
                "approval_complete",
                logger=logger,
                run_id=entry.get("run_id"),
                dialect=plan.dialect.value,
            )
            rerun = True
        except Exception as exc:
            message = f"Execution failed: {exc} (trace {trace_id})"
            entry["exec_error"] = message
            entry["trace_id"] = trace_id
            log_exception(
                "approval_failed",
                exc,
                logger=logger,
                question=plan.question,
                dialect=plan.dialect.value,
                index=entry["index"],
            )
            _audit_run(
                entry,
                plan=plan,
                approved=True,
                executed=False,
                error=message,
                trace_id=trace_id,
            )
            st.error(message)

    if rerun:
        st.rerun()


def _regenerate(index: int, entry: dict, feedback: str) -> None:
    ss = st.session_state
    rerun = False
    with trace_context() as trace_id:
        try:
            log_event(
                "regenerate_start",
                logger=logger,
                question=entry["question"],
                feedback=feedback.strip(),
            )
            provider = _build_provider()
            client = _build_es_client()
            pipeline = QueryPipeline(
                provider,
                client,
                max_evaluator_loops=2,
                esql_available=ss.get("ql_esql_available", False),
            )
            with st.spinner("Regenerating query…"):
                new_plan = pipeline.plan(
                    entry["question"],
                    index=entry["index"],
                    time_field=entry["time_field"],
                    from_ts=entry["from_ts"],
                    to_ts=entry["to_ts"],
                    domain=entry["domain"],
                    mapping=entry["mapping"],
                    semantic_model=_semantic_model_for(entry),
                    dialect_preference=Dialect(ss.ql_dialect),
                    feedback=feedback.strip() or None,
                )
            entry["plan"] = new_plan
            entry["trace_id"] = new_plan.trace_id
            entry["revision"] = entry.get("revision", 0) + 1
            entry["exec_error"] = None
            log_event(
                "regenerate_complete",
                logger=logger,
                trace_id=new_plan.trace_id,
                dialect=new_plan.dialect.value,
                attempts=new_plan.attempts,
            )
            rerun = True
        except Exception as exc:
            active_trace = current_trace_id()
            log_exception(
                "regenerate_failed",
                exc,
                logger=logger,
                question=entry["question"],
            )
            st.error(f"Regeneration failed: {exc} (trace {active_trace})")
    if rerun:
        st.rerun()


# ── executed answer ──────────────────────────────────────────────────────────

def _render_charts(raw: dict, dialect: Dialect) -> None:
    if dialect is Dialect.ESQL:
        columns = raw.get("columns") or []
        if len(columns) < 2:
            return
        first_name = columns[0].get("name", "")
        second_name = columns[1].get("name", "")
        first_type = str(columns[0].get("type", "")).lower()
        second_type = str(columns[1].get("type", "")).lower()
        if first_type in {"date", "datetime"} and second_type in {
            "long",
            "integer",
            "double",
            "float",
        }:
            frame = pd.DataFrame(records_from_result(raw, dialect))
            if first_name in frame and second_name in frame:
                frame[first_name] = pd.to_datetime(frame[first_name], errors="coerce")
                frame = frame.dropna(subset=[first_name])
                if not frame.empty:
                    st.line_chart(frame.set_index(first_name)[second_name])
        return

    aggregations = raw.get("aggregations") or {}
    for name, data in aggregations.items():
        if not isinstance(data, dict):
            continue
        buckets = data.get("buckets")
        if not isinstance(buckets, list) or not buckets:
            continue
        rows = []
        for bucket in buckets[:50]:
            if not isinstance(bucket, dict):
                continue
            rows.append(
                {
                    "key": bucket.get("key_as_string", bucket.get("key")),
                    "doc_count": bucket.get("doc_count", 0),
                    "is_date": "key_as_string" in bucket,
                }
            )
        if not rows:
            continue
        frame = pd.DataFrame(rows)
        st.markdown(f"**{name}**")
        if frame["is_date"].any():
            frame["date"] = pd.to_datetime(frame["key"], errors="coerce")
            frame = frame.dropna(subset=["date"])
            if not frame.empty:
                st.line_chart(frame.set_index("date")[["doc_count"]])
        else:
            st.bar_chart(frame.set_index("key")[["doc_count"]])


def _render_executed(index: int, entry: dict) -> None:
    plan: PlanResult = entry["plan"]
    st.markdown(entry.get("human_response") or "No answer was generated.")

    meta_items = [
        _chip(f"🧭 {plan.dialect.value.upper()}"),
        _chip(f"🛡️ {plan.evaluator.verdict}"),
        _risk_badge(plan.risk.level),
    ]
    trace_id = entry.get("trace_id") or plan.trace_id
    if trace_id:
        meta_items.append(_chip(f"🧾 {trace_id}"))
    meta = "".join(meta_items)
    st.markdown(f"<div class='ql-meta'>{meta}</div>", unsafe_allow_html=True)
    if entry.get("audit_error"):
        st.caption(f"Audit log unavailable: {entry['audit_error']}")

    with st.expander("🔍 Query", expanded=False):
        language = "json" if plan.dialect is Dialect.DSL else "text"
        st.code(plan.query_text, language=language)
        st.download_button(
            "⬇️ Download query",
            data=plan.query_text,
            file_name=f"querylens_query_{index}.{'json' if plan.dialect is Dialect.DSL else 'esql'}",
            mime="application/json" if plan.dialect is Dialect.DSL else "text/plain",
            key=f"ql_dlq_{index}",
        )

    with st.expander("🛡️ Evaluation", expanded=False):
        st.markdown(f"**Dialect:** {plan.dialect.value.upper()}")
        st.markdown(f"**Attempts:** {plan.attempts} · **Planning time:** {plan.elapsed_s}s")
        st.markdown(
            f"**Evaluator:** {plan.evaluator.verdict} "
            f"(confidence {plan.evaluator.confidence:.2f})"
        )
        if plan.evaluator.issues:
            for issue in plan.evaluator.issues:
                icon = "⛔" if issue.severity == "blocker" else "⚠️"
                st.markdown(
                    f"- {icon} **{issue.severity}** · `{issue.category}` — {issue.fix}"
                )
        else:
            st.caption("No evaluator issues.")
        if plan.validation.issues:
            st.text(plan.validation.summary())
        if plan.risk.reasons:
            st.markdown("**Risk signals:** " + "; ".join(plan.risk.reasons))

    with st.expander("📊 Results", expanded=True):
        raw = entry.get("raw_result") or {}
        records = records_from_result(raw, plan.dialect)
        if records:
            frame = pd.DataFrame(records)
            st.dataframe(frame, use_container_width=True)
            st.download_button(
                "📥 Download CSV",
                data=frame.to_csv(index=False).encode("utf-8"),
                file_name=f"querylens_results_{index}.csv",
                mime="text/csv",
                key=f"ql_csv_{index}",
            )
        else:
            st.info("No rows returned.")

        _render_charts(raw, plan.dialect)

        with st.expander("Raw JSON", expanded=False):
            st.json(raw)

    feedback = st.feedback("thumbs", key=f"ql_fb_{index}")
    if feedback is not None and entry.get("feedback") != feedback:
        entry["feedback"] = feedback
        try:
            AuditStore().log_feedback(
                entry.get("run_id"), 1 if feedback == 1 else -1
            )
        except Exception:
            pass


# ── chat ─────────────────────────────────────────────────────────────────────

def _render_chat() -> None:
    ss = st.session_state
    if not ss.ql_chat:
        st.markdown(
            """
            <div class='ql-welcome'>
              <div class='ql-welcome-icon'>💬</div>
              <div class='ql-welcome-text'>
                Ask about your live transaction data in plain English.<br>
                Every query is planned, verified, and shown to you for approval before it runs.<br><br>
                <b>Try:</b> “How many failed transactions in the last 15 minutes?” ·
                “Break down successful volume by receiving partner today” ·
                “Show the latest trans_com responses for MTN Uganda”
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        return

    for index, entry in enumerate(ss.ql_chat):
        with st.chat_message("user"):
            st.markdown(entry["question"])
        with st.chat_message("assistant", avatar="🤖"):
            status = entry.get("status")
            if status == "planned":
                _render_plan_card(index, entry)
            elif status == "executed":
                _render_executed(index, entry)
            elif status == "rejected":
                st.info("Query rejected. Nothing was executed.")
            elif status == "error":
                st.error(entry.get("error") or "Planning failed.")
            else:
                st.info("Planning…")


def _handle_question(
    question: str,
    from_ts: str,
    to_ts: str,
    delta_days: float,
    range_ok: bool,
) -> None:
    ss = st.session_state
    errors = []
    if not ss.ql_index.strip():
        errors.append("Set an index name in the sidebar.")
    if not ss.ql_time_field.strip():
        errors.append("Set a primary time field in the sidebar.")
    if not ss.get("ql_model"):
        errors.append("Select or enter a local model in the sidebar.")
    if not range_ok:
        errors.append("Fix the time range before asking a question.")
    if errors:
        for error in errors:
            st.error(error)
        st.stop()

    if (
        ss.ql_dialect == Dialect.ESQL.value
        and ss.ql_es_connected
        and not ss.ql_esql_available
    ):
        st.error(
            "ES|QL is not available on this cluster. Select Auto or DSL in "
            "Dialect & safety, then test the connection again."
        )
        st.stop()

    entry = {
        "question": question.strip(),
        "status": "planning",
        "revision": 0,
        "ts": datetime.now(timezone.utc).isoformat(),
        "index": ss.ql_index,
        "time_field": ss.ql_time_field,
        "domain": ss.ql_domain,
        "mapping": ss.ql_mapping,
        "from_ts": from_ts,
        "to_ts": to_ts,
        "delta_days": round(delta_days, 2),
        "plan": None,
        "raw_result": None,
        "human_response": None,
        "run_id": None,
        "exec_error": None,
        "feedback": None,
        "trace_id": None,
        "dialect": ss.ql_dialect,
    }

    with trace_context() as outer_trace:
        entry["trace_id"] = outer_trace
        log_event(
            "question_received",
            logger=logger,
            question=entry["question"],
            index=entry["index"],
            time_field=entry["time_field"],
            from_ts=from_ts,
            to_ts=to_ts,
            dialect_preference=ss.ql_dialect,
            es_connected=ss.ql_es_connected,
            esql_available=ss.ql_esql_available,
        )
        with st.spinner("Planning: intent → query → verification…"):
            try:
                provider = _build_provider()
                client = _build_es_client()
                pipeline = QueryPipeline(
                    provider,
                    client,
                    max_evaluator_loops=2,
                    esql_available=ss.get("ql_esql_available", False),
                )
                plan = pipeline.plan(
                    entry["question"],
                    index=entry["index"],
                    time_field=entry["time_field"],
                    from_ts=from_ts,
                    to_ts=to_ts,
                    domain=entry["domain"],
                    mapping=entry["mapping"],
                    semantic_model=_semantic_model(),
                    dialect_preference=Dialect(ss.ql_dialect),
                )
                entry["plan"] = plan
                entry["trace_id"] = plan.trace_id or outer_trace
                entry["status"] = "planned"
                log_event(
                    "question_planned",
                    logger=logger,
                    trace_id=entry["trace_id"],
                    dialect=plan.dialect.value,
                    attempts=plan.attempts,
                    ready=plan.ready,
                )
            except Exception as exc:
                active_trace = current_trace_id()
                entry["status"] = "error"
                entry["trace_id"] = active_trace
                entry["error"] = f"{exc} (trace {active_trace})"
                log_exception(
                    "planning_failed",
                    exc,
                    logger=logger,
                    question=entry["question"],
                    index=entry["index"],
                )
                _audit_run(
                    entry,
                    plan=None,
                    approved=False,
                    executed=False,
                    error=entry["error"],
                    trace_id=active_trace,
                )

    ss.ql_chat.append(entry)
    st.rerun()


# ── entry point ──────────────────────────────────────────────────────────────

def main() -> None:
    configure_logging()
    log_event("app_start", logger=logger, version=__version__)
    st.set_page_config(
        page_title=f"QueryLens {__version__}",
        page_icon="🔍",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    st.markdown(CSS, unsafe_allow_html=True)
    _init_state()
    _render_sidebar()
    _render_header()
    from_ts, to_ts, delta_days, range_ok = _render_time_controls()
    _render_chat()

    question = st.chat_input(
        "Ask a question about your data… e.g. How many failed transactions in this period?"
    )
    if question:
        _handle_question(question, from_ts, to_ts, delta_days, range_ok)
