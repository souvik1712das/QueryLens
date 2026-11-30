# QueryLens — Self-Hosted Real-Time Elasticsearch Assistant

**v4 Implementation Plan — Self-hosted, HITL-enforced**

- Status: Active (v3 is the current stable build; v4 is in development)
- Date: 2026-11-09 (vision updated 2026-11-13)
- Scope: self-hosted only; local LLM (**Ollama only**); HITL required now, removable later via policy
- Development log: [`plan/DEVELOPMENT_LOG.md`](./DEVELOPMENT_LOG.md)
- Reference domain profile: [`plan/context/xp2p_logging_unique_txn.md`](./context/xp2p_logging_unique_txn.md)

> **Implementation status (2026-11-13):** P0 foundation complete; P1 semantic model +
> deterministic validators hardened (DSL `search_body` contract + coercion, ES|QL SQL-ism
> guards, intent coverage, deterministic repairs); P2 evaluator + HITL baseline; P3 evaluation
> foundation complete (golden-question harness with 11 xp2p questions, deterministic scoring,
> Markdown/JSON reports); P4 Auto ES|QL/DSL, rotating traceable logs, real-model smoke tests
> passing for DSL and ES|QL; P5 packaging authored (Docker Compose, seed, license, CI). The
> committed baseline is DSL 10/11 intent before the shape/Evaluator hardening; the targeted
> `retry_lookup` fix passes, and the full rerun was interrupted. See the development log for
> details and verification evidence.
>
> **Vision update (2026-11-13):** Ollama is the only supported inference runtime. llama.cpp
> and the provider bake-off are discarded for this version. The former Critic is now the
> **Evaluator**; it keeps the correctness checks and adds explicit data-granularity, cluster
> cost, 15-day timeframe, and question-resolvability checks with severity-based flags.

---

## 1. Summary

Evolve the current single-file Streamlit app (`app_v3.py`) into a modular, self-hosted,
open-source product that lets support/ops teams ask natural-language questions over
live Elasticsearch data. The release adds:

1. **Semantic model auto-discovery** — no more hand-typed mapping/domain context.
2. **Deterministic validators + LLM Evaluator loop** — generated queries are checked against
   the user's question, the query cost/granularity, the timeframe guardrail, and whether the
   data can answer the question at all.
3. **HITL approval gate** — every ES execution requires explicit human approval. The gate is
   driven by an **execution policy**, so it can be relaxed later without re-architecting.
4. **Switchable query dialects** — ES|QL (default for analytics) and DSL (escape hatch),
   with an Auto mode.
5. **Single local inference runtime** — Ollama only, behind a thin internal provider seam
   used for testing. No second runtime integration in this version.
6. **Self-hosted OSS packaging** — Docker Compose, demo dataset, docs, Apache-2.0.

The current `app_v3.py` stays runnable as a reference until feature parity is reached.

---

## 2. Goals and non-goals

### Goals

- Trustworthy answers over live data for non-technical support and ops users.
- Fully self-hosted: no cloud LLM dependency, no telemetry by default.
- Human approval before every production query in this release.
- Clean migration path to risk-based auto-execution later (policy flip, not rewrite).
- Switchable ES|QL / DSL with a shared pipeline.
- Guardrails against expensive queries: bounded retrieval, cost/granularity checks, and a
  15-day timeframe limit that the Evaluator flags.
- OSS-ready: one-command demo, clear docs, simple operations.

### Non-goals (this release)

- Multi-tenant SaaS, SSO/SAML, per-user accounts.
- Cloud LLM providers (OpenAI/Anthropic/Gemini).
- Additional local runtimes (llama.cpp, vLLM, TGI) — deferred to a later version.
- Auto-execution by default.
- React/FastAPI UI migration (planned after OSS validation).
- Full real-time tailing/streaming of new documents (Phase 6).
- Alert creation / ES Watcher integration (later release).

---

## 3. Current baseline (what exists)

- `app_v3.py`: 1,134-line Streamlit monolith.
- Ollama-only, `/api/generate` with `format: json`, temperature 0.1.
- Manual index/time-field/domain/mapping configuration.
- Two-step flow already exists: generate → editable JSON → Execute button. This is the
  embryo of HITL and should be formalized, not replaced.
- No query validation, no evaluator, no field-existence checks.
- DSL only; results rendered with basic auto-charts; CSV export exists.
- Session-state only; no audit trail, no persistence.
- `requirements.txt` is missing `pandas`.
- Not a git repository; versioning by filename.

---

## 4. Target architecture

```
┌────────────────────────────────────────────────────────────────┐
│  Streamlit UI (thin shell)                                     │
│  sidebar · chat · approval card · answer card · canvas (later) │
└──────────────────────────────┬─────────────────────────────────┘
                               │
┌──────────────────────────────▼─────────────────────────────────┐
│  Query pipeline (orchestrator)                                 │
│  rewrite → intent → generate → validate → evaluator → HITL →   │
│  execute → result sanity → interpret                           │
└───────┬───────────────┬───────────────┬───────────────┬────────┘
        │               │               │               │
┌───────▼──────┐ ┌──────▼──────┐ ┌──────▼──────┐ ┌──────▼──────┐
│ Semantic     │ │ LLM provider│ │ Dialect     │ │ Policy /    │
│ model svc    │ │ Ollama only │ │ DSL / ES|QL │ │ risk / audit│
│ (ES mapping) │ │             │ │ validators  │ │ (SQLite)    │
└───────┬──────┘ └─────────────┘ └─────────────┘ └─────────────┘
        │
┌───────▼────────────────────────────────────────────────────────┐
│  Elasticsearch client (read-only API key, TLS)                 │
└────────────────────────────────────────────────────────────────┘
```

### Design principles

1. **UI is a thin shell.** All logic lives in `querylens/` and is testable without Streamlit.
2. **Contracts at every LLM boundary.** Intent spec, evaluator report, query output are JSON
   schemas, not free text.
3. **Deterministic checks before LLM checks.** Cheap validation catches most errors; the
   Evaluator adds semantic judgment where rules are insufficient.
4. **Policy, not UI branches.** HITL is an `ApprovalPolicy`; auto-execution later is a config
   change.
5. **Local-first privacy.** Ollama only; no customer data leaves the host.
6. **Fail safe.** Read-only ES credentials, bounded queries, explicit approval.
7. **One runtime, done well.** Ollama is the only inference integration in this version;
   adding another runtime is a deliberate later decision, not a configuration toggle.

---

## 5. Component design

### 5.1 Configuration and secrets

- `config.yaml` (non-secret): index profiles, personas, default dialect, approval policy,
  provider settings, model names.
- `.env` / `st.secrets` (secrets): ES URL, API key, TLS CA path.
- Connection **profiles** carry an `environment` tag (`production`, `staging`, `dev`).
  Production profiles hard-pin `approval_policy: always` unless an explicit break-glass
  override is set.
- `.env.example` ships with safe defaults; no secrets in repo.

### 5.2 Elasticsearch client

- `es/client.py`: session factory, TLS verification (optional CA bundle), timeouts.
- **Read-only API key is mandatory.** Docs include role definition:
  `read` + `view_index_metadata` only.
- Capability probe on connect: cluster version, `/_query` availability (ES|QL),
  `/_field_caps`, `/_mapping`.
- Query execution wrapper enforces:
  - `timeout` per request,
  - `terminate_after` for document queries,
  - max `size`,
  - no write operations (defense in depth even with read-only key).

### 5.3 Semantic model service

Replaces manual Domain Context / Mapping Summary.

- Discover on connect (and on manual refresh):
  - `GET /{index}/_mapping` → field names, types, nested flags.
  - `GET /{index}/_field_caps` → searchable/aggregatable fields.
  - Sample 50 docs → realistic values.
  - Top-10 terms for keyword/boolean fields → value dictionaries (`flag: Success|Pending|Fail`).
  - Min/max timestamp → data range and freshness.
- Cache to SQLite keyed by `(index, mapping_hash)`, TTL configurable (default 24h).
- Produce two artifacts:
  - **Prompt schema** (compact, token-budgeted) injected into generation/evaluator prompts.
  - **Field dictionary** used by validators and the entity quick-lookup (later).
- Allow manual overrides (curated descriptions/value aliases) stored in config.

### 5.4 Local LLM provider (Ollama only)

`llm/base.py` keeps a small protocol as an internal testing seam:

```python
class LLMProvider(Protocol):
    def generate_json(self, prompt: str, schema: dict, **kw) -> dict: ...
    def generate_text(self, prompt: str, **kw) -> str: ...
    def stream_text(self, prompt: str, **kw) -> Iterator[str]: ...
    def health(self) -> ProviderHealth: ...
```

The only production implementation is **OllamaProvider**:

- `/api/chat` with structured outputs via `format` JSON schema, streaming, model list, and
  `keep_alive` to avoid reloading the model between questions.
- Model selection stays in the UI/sidebar; the operator installs the model with `ollama pull`.
- The protocol remains so tests can use a fake provider and so a future runtime can be added
  behind it without rewriting the pipeline.

**Not in this version:** llama.cpp, GBNF/grammar-constrained decoding, OpenAI-compatible
provider shims, and the provider bake-off. The previous llama.cpp implementation and its
docs/flags are removed during the Evaluator refactor; the decision can be revisited after
the Ollama baseline is stable.

**Model guidance:** default to a coder-tuned 7B model (`qwen2.5-coder:7b` in the current
baseline). Smaller models can be evaluated with the harness, but the default should be the
smallest model that clears the golden-question gates on the reference hardware.

### 5.5 Query pipeline

```
User question
  → (optional) multi-turn rewrite        [Phase 6]
  → Intent spec (LLM, JSON schema)
  → Query generation (dialect-specific)
  → Deterministic validation             [always]
  → LLM Evaluator (correctness + cost)   [Phase 2]
      ↳ blocker → regenerate with feedback (max 2) → back to validation
      ↳ warning → keep query, show flag in HITL approval card
  → HITL approval gate                   [policy-driven]
  → ES execution
  → Result sanity check (shape vs intent)
  → Interpretation (streamed)
  → Answer card + audit entry
```

Failure behavior:

- Max 2 Evaluator-driven regenerations; then show "not confident" with a clarifying question.
- Warnings do not regenerate: the query is still shown, with the cost/granularity/timeframe
  flag and the Evaluator's reasoning in the approval card.
- ES execution errors → one automatic repair attempt, then surface a human-readable error.
- All stage timings, verdicts, and flags recorded in the audit log.

### 5.6 Intent spec contract

```json
{
  "metric": {"type": "count|sum|avg|min|max|cardinality|none", "field": null},
  "filters": [{"field": "flag.keyword", "op": "eq", "value": "Fail"}],
  "group_by": [{"field": "@timestamp", "bucket": "15m"}],
  "time_range": {"from": "2026-11-09T13:00:00Z", "to": "2026-11-09T13:15:00Z"},
  "sort": null,
  "limit": 0,
  "expected_shape": "scalar|time_series|terms|documents",
  "assumptions": ["interpreted 'failed' as flag=Fail"]
}
```

The intent spec is shown to the user in the approval card (plain English rendering) and is
the reference for the Evaluator.

### 5.7 Evaluator contract and rubric

The **Evaluator** (formerly "Critic") receives: question, intent spec, generated query,
semantic model, dialect, and resolved time range. It does not execute anything. It keeps the
correctness/coverage checks and adds explicit cost, granularity, timeframe, and
resolvability checks.

Rubric:

1. **Coverage & correctness** — every user constraint appears in the query (filters, metrics,
   dimensions, time range, sort/limit); fields exist and have compatible types; `.keyword`
   used where required; status/domain values valid; dialect syntax is correct.
2. **Data granularity & query cost** — is the query asking for too much data, or data at too
   fine a grain?
   - Document retrieval must be bounded (≤ 20 rows) and should not pull raw transactions
     across a long window.
   - Transaction-level aggregations over long windows (for example, last 7 days) are flagged
     as too granular; suggest a narrower window or a coarser bucket.
   - High-cardinality `terms` aggregations (transaction IDs, MSISDN, bank accounts), large
     `terms.size`, nested aggregations that multiply buckets, and bucket explosions
     (range ÷ bucket interval) are flagged.
   - Leading wildcards, regexp, scripts, and unbounded aggregations are flagged as
     cluster-heavy.
3. **Timeframe guardrail** — the query must have an explicit, ordered time range.
   - No time bound, or an unbounded range → **blocker**.
   - Anything **beyond 15 days** → **warning** with a prominent "wide timeframe" flag.
     The default is a warning because the human approval gate is the control; the threshold
     can be promoted to a blocker by configuration later.
   - 7–15 days combined with document retrieval or transaction-level aggregation → warning.
4. **Resolvability** — can the configured index/mapping/dialect actually answer the question?
   - The question needs fields or entities that are not in the mapping → **blocker**
     ("cannot resolve with this index").
   - The question needs a join across indices, a write operation, or an unsupported feature
     → **blocker** with an explanation and, where possible, a suggested alternative.
   - The chosen dialect cannot express the requested operation → **blocker**, with a
     suggestion to switch to the other dialect or a clarification.
   - The question is too ambiguous to resolve without guessing → **blocker** plus
     `clarification_needed`.

Example checks and default severity:

| Check | Example | Default severity |
|---|---|---|
| No time bound | Query has no range on the primary time field | blocker |
| Wide timeframe | "Last 30 days" | warning (15-day guardrail) |
| Long-window transaction-level aggregation | "Last 7 days" with raw transactions or per-transaction buckets | warning |
| Excessive document retrieval | `size: 1000` or no `LIMIT` on a document request | blocker (capped to 20) |
| Bucket explosion | 1-minute buckets over 7 days (~10k buckets) | warning |
| High-cardinality terms | `terms` on `mfs_transaction_id`, `receiving_msisdn`, or `bank_account` | warning |
| Cluster-heavy construct | Leading wildcard, regexp, script, unbounded aggregation | warning or blocker |
| Unresolvable question | Asks for a customer name that is not in the mapping | blocker |
| Cross-index join | Needs data from two indices in one answer | blocker |
| Dialect limitation | ES|QL cannot express the requested operation | blocker, suggest DSL |

Severity model:

- **`blocker`** — the query cannot be safely or meaningfully executed: unresolvable question,
  missing/incorrect filter, unsafe construct, no time bound, unbounded document retrieval, or
  dialect-invalid query. Blockers trigger regeneration (max 2).
- **`warning`** — the query is executable but costly, broad, or over-granular. The query is
  kept, and the warning is highlighted in the HITL approval card so the human can decide.
- **`info`** (optional, later) — optimization suggestion that does not affect the gate.

Output contract:

```json
{
  "verdict": "pass|revise",
  "confidence": 0.92,
  "issues": [{
    "category": "missing_filter|wrong_field|wrong_value|wrong_metric|wrong_shape|unsafe|invalid_syntax|excessive_granularity|heavy_query|timeframe_too_wide|unresolvable_question",
    "severity": "blocker|warning",
    "evidence_question": "user asked for the last 7 days",
    "evidence_query_path": "query.aggs.over_time.date_histogram",
    "fix": "narrow to 24 hours or bucket by 1 day"
  }],
  "clarification_needed": null
}
```

Rules:

- **No citable evidence → verdict passes.** Prevents hallucinated evaluations.
- Only `blocker` issues trigger regeneration; `warning` issues are surfaced in the approval
  card and audit row.
- Deterministic cross-checks run before the LLM verdict: intent filter/grouping/metric
  coverage, time bounds, document-size caps, and the timeframe threshold. A hallucinated
  `missing_filter` is dropped when coverage already passes.
- Evaluator temperature 0; separate prompt from the generator; optionally a different model.
- The Evaluator judges from the query text, mapping, and intent; it never executes queries.
- Post-execution **result sanity check** (separate from the pre-execution Evaluator): verify
  the result shape matches `expected_shape` (for example, a scalar question must not return
  terms buckets).

### 5.8 Deterministic validators and risk scorer

Validators (no LLM):

- JSON parse + JSON schema.
- Field existence/type against semantic model; auto-fix `.keyword` where unambiguous.
- Time bounds present and ordered; range duration computed.
- Read-only constructs; forbidden operations (script, delete, update, bulk).
- Size/agg limits (`size`, `terms.size`, `max_buckets` awareness).
- Document-size caps and ES|QL `LIMIT` caps.
- Timeframe threshold (> 15 days) and bucket-count estimate for time series.
- Dialect-specific syntax checks (DSL structure; ES|QL parse via probe/repair).

Risk scorer → `low | medium | high`:

| Signal | Risk |
|---|---|
| Range > 15 days, or no time filter | high |
| Script / regexp / leading wildcard | high |
| Unbounded document retrieval | high |
| Terms agg size > 100, or high-cardinality field (IDs, MSISDN, account) | medium/high |
| Range 7–15 days, document retrieval, or transaction-level aggregation | medium |
| Bucket count > ~1,000 (range ÷ interval) | medium/high |
| Range 1–7 days, multiple aggs | medium |
| Bounded window, `size: 0`, keyword filters | low |
| PII fields selected/returned | flagged separately |

The deterministic checks and the Evaluator share the same thresholds so the UI does not
show contradictory signals. Risk level is displayed in the approval card and used by future
`risky_only` policy.

### 5.9 Execution policy and HITL gate (centerpiece)

```python
class ApprovalPolicy(Enum):
    ALWAYS = "always"          # default for this release
    RISKY_ONLY = "risky_only"  # future
    NEVER = "never"            # future, production guardrails required
```

- Policy is configured **per connection profile**.
- Production profiles force `ALWAYS` regardless of global policy; relaxing requires an
  explicit `allow_production_auto_execute: true` + confirmation.
- Approval card contents:
  - Plain-English intent summary + assumptions.
  - Dialect badge (ES|QL / DSL) and Evaluator verdict with revision count.
  - Risk flags (time range, agg size, scripts, PII).
  - Editable query (syntax highlighted); edits are re-validated and re-critiqued.
  - Buttons: **Approve & execute**, **Regenerate** (with feedback box), **Reject**.
  - Audit notice: "This execution will be logged."
- Approval metadata (`approved_by`, timestamp, risk, policy) is persisted.
- Future auto mode reuses the same pipeline: policy returns "approved" automatically for
  low-risk queries; the gate component is bypassed, not removed.

### 5.10 Dialect layer (DSL + ES|QL)

- `Dialect` enum: `AUTO | ESQL | DSL`.
- **Auto heuristic**: analytics/aggregations/time-series → ES|QL; document retrieval and
  unsupported features → DSL. Badge always visible.
- Capability detection at connect: hide/disable ES|QL if `/_query` is unavailable
  (ES|QL GA from Elasticsearch 8.14).
- Separate generator prompts and validators per dialect; shared intent spec and semantic
  model.
- ES|QL limits documented: not all DSL features (some aggs, nested handling, scroll);
  use DSL as escape hatch. No automatic translation between dialects — regenerate instead.
- Results normalized to a single `QueryResult` model:

```python
@dataclass
class QueryResult:
    dialect: Dialect
    took_ms: int
    total_hits: int | None
    columns: list[Column] | None      # ES|QL
    buckets: list[Bucket] | None
    hits: list[dict] | None
    aggregations: dict | None
    raw: dict
```

### 5.11 Result normalization and rendering

- Shape detection → KPI card / line / bar / table / documents.
- Provenance line: docs scanned, window, cluster, took.
- CSV export; PNG chart export (later); copy-as-markdown (support use case).
- Interpretation prompt receives a **structured summary** (top-N buckets, sample hits),
  never raw truncated JSON (fixes the current 5,000-char cut).

### 5.12 Audit and persistence

SQLite (stdlib `sqlite3`, no external service):

- `conversations`, `messages`
- `query_runs`: question, intent spec, query, dialect, evaluator report, risk, policy,
  approved_by, executed_at, result metadata, timings, error
- `feedback`: thumbs up/down + comment
- `schema_cache`: index, mapping hash, semantic model, refreshed_at

JSONL export for compliance. Raw result documents are not stored by default (privacy).

### 5.13 UI plan (Streamlit now, React later)

- **Persona presets**: Support / Ops / Monitoring. Changes default time window, suggested
  prompts, result density, and interpretation tone. Permissions stay in the backend.
- **Approval card** as described in 5.9 — the core HITL experience.
- **Answer card**: headline answer → chart/table → provenance → actions (copy, export,
  details).
- **Evaluation badge**: "✓ Evaluated (1 revision)" expandable to Evaluator findings,
  severity flags (cost/granularity/timeframe/resolvability), and a v1→v2 query diff.
- **Entity quick-lookup bar** (Phase 6): paste txn ID/email/phone → auto-detect field.
- **Chat + persistent canvas** (Phase 6): pinned charts/KPIs survive across questions.
- **Live mode** (Phase 6): auto-refresh with freshness badge and deltas.
- Baseline: dark/light theme, WCAG AA, keyboard-first, timezone toggle (local/UTC),
  externalized strings.

### 5.14 OSS packaging

- License: **Apache-2.0** (patent grant, enterprise-friendly).
- `docker compose up` with:
  - `querylens` app,
  - `ollama` (optional profile),
  - `elasticsearch` demo node + seeded synthetic fintech transactions,
  - optional `kibana` for deep links.
- `.env.example`, healthchecks, volumes for models and SQLite.
- Docs: quickstart, architecture, security hardening, evaluation guide, contributing.
- CI: ruff + pytest + contract tests; eval harness runs manually or nightly against Ollama.
- No telemetry by default.

---

## 6. Target repository structure

```
querylens/
  pyproject.toml
  requirements.txt
  .env.example
  docker/
    docker-compose.yml
    seed/                     # demo index + synthetic data
  querylens/
    __init__.py
    config.py
    logging.py
    es/
      client.py
      schema.py               # semantic model discovery + cache
      validator.py            # deterministic checks
      dialect.py              # DSL / ES|QL adapters
    llm/
      base.py
      ollama.py
      prompts/
        intent.txt
        generate_dsl.txt
        generate_esql.txt
        evaluator.txt
        interpret.txt
    query/
      intent.py               # pydantic contracts
      evaluator.py            # evaluator contracts + loop
      pipeline.py             # orchestrator
      policy.py               # approval policy
      risk.py                 # risk scorer
      normalizer.py           # QueryResult
    store/
      db.py                   # sqlite3 repository
      models.py
    ui/
      app.py                  # thin Streamlit entry
      state.py
      components/
        sidebar.py
        chat.py
        approval_card.py
        answer_card.py
        charts.py
  tests/
    unit/
      test_validators.py
      test_schema.py
      test_evaluator_contract.py
      test_policy.py
    eval/
      golden_questions.yaml
      run_eval.py
      report.md
  docs/
    quickstart.md
    architecture.md
    security.md
    evaluation.md
  README.md
  LICENSE
```

Keep `app_v3.py` at the repo root as `legacy/app_v3.py` (or untouched) until parity; new
entry point is `querylens/ui/app.py`.

---

## 7. Phased roadmap

| Phase | Estimate | Deliverables | Acceptance criteria |
|---|---|---|---|
| **P0 — Foundation** | 2–3 days | git init + `.gitignore`; package skeleton; config loader; provider wrapper around current Ollama call; SQLite audit skeleton; fix `requirements.txt` (pandas, pyyaml, pydantic); pytest setup | App behavior identical; tests pass; no secrets in repo |
| **P1 — Semantic model + validators** | 4–5 days | Mapping/field-caps discovery; value dictionaries; cache; field/type/safety validators; prompt schema builder | Demo index works with zero manual mapping input; unknown fields caught 100% on test set |
| **P2 — Evaluator + HITL v2** | 5–7 days | Intent spec; Evaluator contract + loop; risk scorer; approval card (intent summary, risk flags, Evaluator badge, regenerate/reject); audit rows | Seeded divergence test set: Evaluator recall ≥ 90%, false-block ≤ 10%; every execution audited; max 2 loops enforced |
| **P2.5 — Evaluator v2: cost, granularity, timeframe, resolvability** | 3–4 days | Deterministic cost heuristics (window, size, bucket count, cardinality) + semantic resolvability check; severity flags in the approval card; 15-day guardrail; seeded test set | > 15-day window flagged; transaction-level aggregation over long windows flagged; unresolvable question blocked with a clear reason; warnings do not force regeneration |
| **P3 — Ollama integration + evaluation harness** | 2–3 days | OllamaProvider only; structured output; model list/`keep_alive`; eval harness and committed baseline | JSON valid 100%; golden-question baseline recorded; no second runtime in the codebase |
| **P4 — ES|QL dialect layer** | 4–5 days | ES|QL generator/validator; Auto mode; capability probe; result normalization; dialect badge | Auto picks correctly on 30-question set; graceful DSL fallback; normalized rendering identical |
| **P5 — OSS packaging** | 3–4 days | Docker Compose + demo ES + seed data; docs; CI; Apache-2.0; README rewrite | `docker compose up` → working app with demo data in < 5 min on a clean machine |
| **P6 — Real-time & conversation** | 1–2 weeks | Multi-turn rewrite; live mode + freshness badge; entity quick-lookup; chat + canvas; persona presets | Follow-up resolution ≥ 90%; live refresh stable; freshness accurate |
| **P7 — Later** | — | Auto-execution policy (`risky_only`/`never`); React/FastAPI migration; alerts/Watchers; optional additional runtimes (revisit after Ollama baseline) | Policy flip requires no code changes; production guardrails verified |

Total to OSS-ready (P0–P5): roughly **5–6 weeks** for one developer.

---

## 8. Evaluation harness

Golden questions per demo index (`tests/eval/golden_questions.yaml`). The implemented xp2p set
has 11 questions covering scalar, terms, time-series, and document lookups:

```yaml
- id: failed_count_scalar
  question: "How many transactions failed in the last 15 minutes?"
  window_minutes: 15
  tags: [support, scalar]
  expected:
    shape: scalar
    metric: count
    filters: [{field: flag.keyword, op: eq, value: Fail}]
    must_contain_fields: ["transaction_datetime", "flag.keyword"]
    must_contain_values: ["Fail"]
    forbidden: ["script"]
```

Metrics and targets:

| Metric | Target |
|---|---|
| JSON validity | 100% |
| Schema validity | 100% |
| Field validity | ≥ 98% |
| Evaluator pass on first attempt | ≥ 85% |
| Cost/granularity flag recall (seeded set) | ≥ 90% |
| False-block rate (legitimate broad queries) | ≤ 10% |
| > 15-day queries flagged | 100% |
| Seeded unresolvable questions blocked | 100% |
| Execution success | ≥ 95% |
| Intent match (deterministic + LLM judge) | ≥ 90% |
| Unapproved execution in tests | 0 |
| p50 generation latency (7B, reference hardware) | < 90 s (current CPU baseline ≈ 160 s) |

Usage:

```bash
python -m tests.eval.run_eval --provider ollama --model qwen2.5-coder:7b --dialect dsl
python -m tests.eval.run_eval --provider ollama --model qwen2.5-coder:7b --dialect esql
python -m tests.eval.run_eval --only failed_by_flag,volume_by_hour
python -m tests.eval.run_eval --execute   # requires QUERYLENS_ES_*
```

The harness uses a fixed reference timestamp (default `2026-11-10T08:15:00Z`) so runs are
comparable. Reports are written to `tests/eval/report.md` and `tests/eval/report.json`; a
timestamped copy is kept under `tests/eval/history/` (gitignored).

---

## 9. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Small local models produce weak queries | Constrained JSON via Ollama schema, best-of-N where needed, Evaluator loop, model tier guidance |
| Evaluator oscillation or rubber-stamping | Evidence-required verdicts, deterministic cross-checks, max 2 loops, seeded divergence tests |
| Evaluator over-flags legitimate broad queries | Cost/granularity issues are warnings, not blockers; thresholds configurable; human approval remains the final gate |
| Evaluator misses expensive-but-valid queries | Deterministic cost heuristics (window, size, bucket count, cardinality) run before the LLM verdict and are logged |
| HITL fatigue slows users | Risk-based policy later; batch/auto-approve low-risk; keep approval card fast and keyboard-friendly |
| Streamlit limits polish/multi-user | Thin shell now; modular core enables React/FastAPI migration without logic rewrite |
| ES|QL unavailable on older clusters | Capability probe; Auto falls back to DSL; explicit UI state |
| PII leakage | Local inference only; mask PII in prompts/logs; no raw results stored by default |
| Production cluster overload | Read-only key, timeouts, `terminate_after`, size caps, 15-day flag, risk flags, production policy pinned to ALWAYS |
| OneDrive/git conflicts | Move repo out of OneDrive or add strict `.gitignore` (`.venv`, `__pycache__`, `*.db`, secrets); use git from P0 |
| Prompt injection via document content | Interpretation prompt treats data as untrusted; no tool execution from data; local-only models |

---

## 10. Decisions and open questions

Defaults proposed in this plan (confirm or override):

1. **Default provider**: Ollama only. No llama.cpp, no provider bake-off, no multi-runtime
   configuration in this version. A thin internal provider protocol remains for testability
   and a possible later runtime.
2. **Evaluator severity policy**: `blocker` issues trigger regeneration (max 2); `warning`
   issues are surfaced in the HITL approval card and do not force regeneration.
3. **Evaluator thresholds (defaults, configurable later)**:
   - timeframe > 15 days → warning;
   - no time bound / unbounded range → blocker;
   - document retrieval > 20 rows → capped/blocker;
   - time-series bucket count > ~1,000 → warning;
   - high-cardinality `terms` or `terms.size` > 100 → warning.
4. **Approval policy scope**: per connection profile; production always requires approval.
5. **Persistence**: SQLite (no external service).
6. **License**: Apache-2.0.
7. **Dialect default**: Auto (ES|QL for analytics, DSL fallback).
8. **Demo dataset**: synthetic fintech transactions (matches the current domain).

Open questions:

- Reference hardware (GPU/VRAM) — determines default model size and latency targets.
- Is a fully offline install (air-gapped) required? Affects Docker image/model distribution.
- Should manual semantic-model overrides be editable in the UI or config-only in v1?
- Expected number of concurrent users — affects whether Streamlit is sufficient for v1.
- Should the 15-day threshold be a hard blocker for certain personas/connections, or stay a
  warning with human approval? (Default: warning.)
- Should the Evaluator expose a per-query "estimated cost" (buckets/docs scanned) in the
  approval card, in addition to the severity flags? (Proposed: yes, later.)

---

## 11. Immediate next steps (P0)

1. `git init`, add `.gitignore` (`.venv/`, `__pycache__/`, `*.db`, `.env`,
   `.streamlit/secrets.toml`); consider moving the working copy out of OneDrive.
2. Fix `requirements.txt`: add `pandas`, `pyyaml`, `pydantic`; pin sensible minimums.
3. Extract `es/client.py`, `llm/ollama.py`, `llm/prompts/`, and a pipeline skeleton from
   `app_v3.py` with **no behavior change**.
4. Add `store/db.py` + audit schema; wire a no-op audit call into the current execute path.
5. Add pytest with tests for validators and contracts.
6. Stand up `docker/docker-compose.yml` skeleton (app + optional Ollama + demo ES).
7. Re-run the app and confirm parity with `app_v3.py`.

---

## 12. Current next steps (2026-11-13)

The P0 list above is historical. The active sequence is:

1. **Baselines and first commit (in progress)**
   - Refresh the full 11-question DSL baseline and run the full ES|QL baseline, both
     plan-only against Ollama.
   - Save both under `tests/eval/baselines/`, update `tests/eval/report.*` and the
     development log, run the full suite, and make the first commit.

2. **P6 — conversational and live features**
   - Multi-turn rewrite (resolve pronouns and follow-ups against chat history).
   - Entity quick-lookup: detect an ID/MSISDN and offer a bounded document lookup.
   - Live mode: freshness/ingest-rate badges, optional polling, and a clear stale-data warning.
   - Chat + canvas: keep the conversation thread while pinning the current plan/result.
   - Persona presets for support, operations, and monitoring.

3. **Live verification**
   - Run one DSL and one ES|QL question against a real 8.14+ cluster (with explicit user
     approval before execution), inspect `es_error_response` on failure, and record the result.

4. **Packaging verification**
   - Build and run the Compose stack once Docker is available; verify seed freshness and the
     prefilled sidebar.
