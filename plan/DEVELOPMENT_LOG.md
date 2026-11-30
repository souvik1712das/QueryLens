# QueryLens — Development Log

This log is the running record of what is built, why, and what comes next. It is maintained
alongside [`plan/querylens-v4-implementation-plan.md`](./querylens-v4-implementation-plan.md).

**Rules**

- Append a dated entry for every meaningful change. Do not rewrite history.
- Newest entries first.
- Record verification evidence (tests, smoke checks), not just intentions.
- Link decisions to the plan section they implement.

---

## Version map

| Version | Entry point | Status | Summary |
|---|---|---|---|
| **v1** | `app.py` | archived | First Streamlit form-based text→DSL generator: index/time-field/domain/mapping inputs, generate, download, live ES fetch |
| **v2** | `app_v2.py` | archived | Chat-style UI, editable generated JSON, `st.status` execution pipeline, ES result tabs |
| **v3** | `app_v3.py` | **stable baseline** | Single-file Streamlit chatbot, Ollama-only, DSL-only, manual context, CSV export, auto-charts |
| **v4** | `app_v4.py` + `querylens/` + `web/` | **in development** | Modular core, semantic model, validators, Evaluator loop, HITL approval card, ES|QL/DSL, Ollama only, FastAPI + React web client |

---

## v4 work log

### 2026-11-23 — Live Elasticsearch verification (DSL + ES|QL)

**Phase:** live verification complete; P6 is functionally done

**Setup:** local API on `127.0.0.1:8011`, Ollama `qwen2.5-coder:7b`, cluster ES 9.4.2
(ES|QL available), index `xp2p_logging_unique_txn`, time field `transaction_datetime`.
Credentials came from `querylens/env`, loaded into the API process only; that path is now in
`.gitignore`. The user explicitly authorized read-only DSL and ES|QL execution.

**HITL flow used for every execution**

1. `POST /api/settings` (index/time field), `POST /api/es/test`, `POST /api/schema/discover`.
2. `GET /api/freshness?refresh=true` → `fresh`, newest document ~15s old, ~151 docs/min.
3. `POST /api/plan` pinned to `dsl` / `esql` with a fixed `09:42–09:57Z` window.
4. Reviewed `query_text`, `validation`, `evaluator`, and `risk` in the plan response.
5. `POST /api/execute` with `approved: true` and the exact SHA-256 hash from that plan.

**Results**

- DSL: plan ready on attempt 1, validation OK, Evaluator `pass`, low risk. Executed in 1.2s
  (2ms server time) with **153** hits; query used `bool.filter` on `flag.keyword = Fail` plus
  the time range, `size: 0`, `track_total_hits`.
- ES|QL: first plan was ready per all gates but execution returned HTTP 400:
  `parsing_exception` at `line 1:153: mismatched input '='`, caused by
  `flag.keyword = "Fail"`. The failure was captured both in the API response and in
  `~/.querylens/logs/querylens.log` as `es_error_response`, and was audited as
  `executed=false`. This proved the deterministic validator and Evaluator had a false pass.
- Fix: `repair_esql` now rewrites a single `=` inside `WHERE` commands to `==` (skipping
  strings, backticks, `>=`/`<=`/`!=`/`==`, and STATS/EVAL aliases); `validate_esql` blocks any
  remaining case; generation and Evaluator prompts state the `==` rule.
- After restarting the API and re-planning, ES|QL used `flag.keyword == "Fail"`, passed all
  gates, and executed successfully with **176** as `COUNT(*)` (the count grew because the
  cluster kept ingesting documents into the same fixed window between the two runs).
- `GET /api/runs` shows all three attempts (DSL success, ES|QL 400, ES|QL success) with
  `approved=true`; failures are never silently dropped.

**Tests/docs**

- `tests/test_core.py`: repair single `=` in WHERE, retain STATS/EVAL aliases and comparison
  operators, and block an un-repaired `=` in `validate_esql`.
- `tests/test_eval.py`: the committed ES|QL baseline predates the fix; assert all baseline
  queries normalize to `==` and are idempotent under the repair.
- `.gitignore` now ignores `querylens/env`; README and `tests/eval/README.md` record the live
  results and the baseline caveat.

**Verification:** 208 tests pass, `compileall` clean, `npm run build` clean (262.30 KB /
80.17 KB gzipped). No live query re-runs were needed for docs-only edits.

**Next:** refresh the ES|QL baseline, decide Streamlit's fate, then add auth before any shared
deployment.

### 2026-11-23 — Web-client parity checks (golden questions + HITL)

**Phase:** parity audit complete

**Why:** the React client is now the primary surface, so it must stay contract-compatible
with the golden-question eval harness and the server-enforced HITL suite. An audit without a
cluster or Ollama can still catch drift in endpoint paths, response shapes, and error payloads
that would only otherwise show up at runtime.

**Gap found and fixed**

- `web/src/App.tsx`: on a 409 hash mismatch the API returns `expected_hash`, but the client
  looked for `query_hash` and silently kept (or could adopt) a server-supplied hash. The client
  now detects `expected_hash`, shows a regeneration prompt, and keeps the exact hash the user
  reviewed. It no longer copies any hash out of an error response, so approval stays bound to
  the displayed query.

**Parity checks added (`tests/test_web_parity.py`)**

- `WebApiSurfaceTests`: extracts every `/api` path from `web/src/api.ts` (including template
  literals) and asserts it exists on the FastAPI app; asserts the core endpoints are used;
  checks the `ExecuteRequest`/`PlanRequest`/`LookupRequest` fields; asserts the client consumes
  `expected_hash` and never reads a hash from an error detail.
- `GoldenQuestionParityTests`: replays all 11 golden questions through `POST /api/plan` with a
  fake pipeline and asserts every field declared by the TypeScript `PlanResponse` interface is
  present, pinned dialects reach the pipeline, windows fit the request bounds, and the
  `ExecuteResponse` fields match a real fake execute.
- `HITLErrorParityTests`: asserts denial (403), hash mismatch (409 with `expected_hash`), and
  not-ready (409 with `evaluator` + `validation`) payloads keep the keys the browser displays.

**Verification**

- `python -m unittest discover -s tests`: **204 tests pass** (13 new). No live cluster or
  Ollama calls.
- `python -m compileall -q querylens tests`: clean.
- `npm run build`: TypeScript check + Vite production build succeed (~262 KB / ~80 KB gzipped).
- Live ES execution and Docker remain unverified; no cluster queries were run.

**Next:** ask for clearance before any live Elasticsearch verification, then decide whether to
retire Streamlit or keep it as a developer client.

### 2026-11-23 — P6.5: persistent chat + canvas

**Phase:** P6.5 complete

**Why:** Answers should not vanish when the next question is asked. Analysts build up context
across a session; a persistent board lets them keep the useful KPIs and charts from approved
results alongside the durable chat thread, without re-running queries or persisting raw data.

**Backend**

- `store/canvas.py`: new `canvas_items` table in the shared SQLite DB, with a foreign key to
  conversations (cascade delete). `add`/`list`/`delete`/`clear`/`count` with a 12-card cap per
  chat. Only compact summaries are stored: title (120), subtitle (240), answer (600), headline
  (80), and up to 8 `{ label, value }` chart points (120 chars each). Non-scalar point values
  (e.g. a nested document) are dropped, so raw ES documents never reach storage.
- `api/schemas.py`: `CanvasItemCreate` and `CanvasPoint` validate bounds before the store.
- `api/service.py`: injects `CanvasStore`; `canvas_list`, `canvas_add`, `canvas_delete`, and
  `canvas_clear` all require an existing conversation (404 otherwise).
- `api/app.py`: `GET/POST /api/canvas`, `DELETE /api/canvas/{id}`, and `DELETE /api/canvas`.

**Frontend**

- `canvas.ts`: `buildCanvasCard()` derives a bounded card from an executed result — headline
  from `total_hits` or the first series value, a small label/value series from the first numeric
  and string columns, and a short answer. `kind` is `chart` when at least two points exist,
  otherwise `kpi`.
- `components/CanvasPanel.tsx`: collapsible side board with per-card unpin, clear-all, empty
  state, and a lightweight CSS bar chart (no chart dependency added).
- `components/ResultCard.tsx`: a **Pin to canvas** action on executed results.
- `App.tsx`: canvas state loaded on conversation select/create and cleared on new chat/delete;
  pin/unpin/clear handlers; feed and canvas laid out side by side.
- `styles.css`: workspace grid, sticky canvas panel, chart bars, and responsive stacking.

**Decisions**

- The canvas belongs to a conversation, so switching chats shows that chat's cards and deleting
  a chat removes them. Persistence is server-side SQLite, matching conversations.
- Pinning is metadata only. A card cannot trigger a query or execution, so HITL is untouched.
- No chart library was added; CSS bars keep the bundle small and the laptop build fast.

**Verification**

- `python -m unittest discover -s tests`: **191 tests pass** (19 new: 12 store tests and 7 API
  tests with a temporary DB). No live cluster or Ollama calls.
- `python -m compileall -q querylens tests`: clean.
- `npm run build`: TypeScript check + Vite production build succeed (~262 KB / ~80 KB gzipped).
- Local smoke (no ES/Ollama): health, SPA, conversation create, canvas empty/pin/list/unpin/
  clear, and missing conversation → 404. All passed.
- Live ES execution and Docker remain unverified; no cluster queries were run.

**Next:** ask for clearance before any live Elasticsearch verification, then web-client parity
checks against the golden-question and HITL suites.

### 2026-11-23 — P6.4: freshness and live mode

**Phase:** P6.4 complete

**Why:** Analysts need to trust that "current" data is actually current. A stale index silently
produces misleading answers, and manual refreshes are easy to forget. A cheap, pollable
freshness signal with a clear stale-data warning makes the recency of results visible without
re-running queries or weakening the approval gate.

**Backend**

- `es/freshness.py`: `compute_freshness()` issues one bounded `_search` (`size: 0`) with `max`
  and `min` on the configured time field plus `filter` aggregations for the last 5 minutes and
  last 60 minutes. It classifies the index as `fresh` / `aging` / `stale` / `unknown`, computes
  newest-document age and ingest rate, and degrades to `unavailable` (never raises) on ES errors.
  Thresholds default to 15 minutes (fresh) and 120 minutes (stale) via
  `QUERYLENS_FRESH_MINUTES` / `QUERYLENS_STALE_MINUTES`. `now` is injectable for deterministic
  tests.
- `api/service.py`: `freshness(refresh=False)` with a 15-second per-(host, index, time field)
  cache; disconnected state returns an `unavailable` snapshot at HTTP 200. The cache is cleared
  on settings changes and on a successful `/api/es/test`, so freshness is never reused across
  clusters or indices. `?refresh=true` bypasses the cache.
- `api/app.py`: `GET /api/freshness?refresh=false`.

**Frontend**

- `components/FreshnessBadge.tsx`: compact header badge with status, age, rate, and a tooltip
  carrying newest timestamp, recent counts, and the status message; Live and one-off refresh
  controls.
- `App.tsx`: freshness state, 30-second polling while Live is on, and an aging/stale warning
  banner. Live mode only calls the freshness endpoint — it never re-executes a query, so HITL
  approval cannot be bypassed by a background refresh.
- `styles.css`: badge/stale-banner styling with responsive rules.

**Decisions**

- One `size: 0` search keeps polling cheap; no documents are retrieved or persisted.
- Freshness is metadata only. It never touches the plan store and cannot trigger execution.
- Disconnected ES is a normal `unavailable` state (200), not an error, so the UI stays stable.

**Verification**

- `python -m unittest discover -s tests`: **172 tests pass** (11 new: 8 freshness unit tests and
  3 API/cache tests with a fake ES client). No live cluster or Ollama calls.
- `python -m compileall -q querylens tests`: clean.
- `npm run build`: TypeScript check + Vite production build succeed (~256.76 KB / ~78.68 KB
  gzipped).
- Local smoke (no ES/Ollama): health, freshness disconnected → 200 `unavailable`, freshness
  refresh → 200, SPA index → 200. All passed.
- Live ES execution and Docker remain unverified; no cluster queries were run.

**Next:** ask for clearance before any live Elasticsearch verification, then P6.5 persistent
chat + canvas.

### 2026-11-23 — P6.3: entity quick-lookup

**Phase:** P6.3 complete

**Why:** Support users often have only an identifier (transaction id, MSISDN, email, account
number). They need a fast, bounded document lookup that still passes the same validation,
Evaluator, and approval gate as any generated query — without an LLM guessing the field.

**Backend**

- `query/entity.py`: deterministic `detect_value_kind()` (email/UUID/phone/numeric id/code/text)
  and mapping-based `suggest_fields()`. Field ranking scores name tokens, exact-match keyword
  paths, and sampled value dictionaries from `SemanticModel`. Inputs are cleaned and bounded;
  explicit fields are validated against the mapping.
- `build_lookup_body()`: a DSL `bool.filter` with an exact `term` on the resolved keyword field
  plus a `range` on the time field, newest-first sort, and `size` capped at 20. No scripts, no
  wildcards, no cluster calls.
- `query/pipeline.py`: `plan_lookup()` builds the deterministic question/intent/body, then runs
  the same `repair_dsl_body` → `validate_query` → `run_evaluator` → `assess_risk` path as
  generated plans. It returns a normal `PlanResult` with a `plan_id`/hash via the service, so
  execution still requires explicit approval.
- `api/schemas.py`: `LookupSuggestRequest` / `LookupRequest`.
- `api/service.py`: `suggest_lookup()` (no LLM, no ES) and `lookup()` (validated window, optional
  conversation, plan store + message/audit wiring). `EntityError` maps to HTTP 422; a missing
  model still returns 400 before any planning.
- `api/app.py`: `POST /api/lookup/suggest` and `POST /api/lookup`.

**Frontend**

- `components/LookupBar.tsx`: debounced field detection, ranked candidate picker with confidence
  and detection reason, and a "Look up documents" action that reuses the composer's time window.
- `App.tsx`: `submitLookup()` creates the chat if needed, creates the plan, and inserts it into
  the live feed as a normal plan card — so approval, editing, regeneration, and execution are
  identical to a generated query.
- `styles.css`: lookup bar styling plus responsive layout for narrow screens.

**Decisions**

- Detection is deterministic and mapping-driven; the Evaluator still calls Ollama, but no LLM
  generation is used for the lookup query itself. A 10-digit value is treated as an id and
  longer/formatted numbers as MSISDNs; the UI always lets the user override the field.
- Lookups never contact Elasticsearch during planning; only `/api/execute` after approval does.
- The lookup plan uses DSL only (exact keyword match), independent of the global dialect
  preference, because document retrieval is the DSL use case.

**Verification**

- `python -m unittest discover -s tests`: **161 tests pass** (28 new: 18 entity/lookup-plan unit
  tests and 10 API contract tests). No ES or Ollama calls.
- `python -m compileall -q querylens tests`: clean.
- `npm run build`: TypeScript check + Vite production build succeed (~254 KB / ~78 KB gzipped).
- Local smoke (no ES/Ollama): health, settings, SPA, lookup suggest (numeric id →
  `mfs_transaction_id`, email, phone), empty value → 422, and lookup plan without model → 400.
  All passed.
- Live ES execution and Docker remain unverified; no cluster queries were run.

**Next:** ask for clearance before any live Elasticsearch verification, then P6.4 freshness/live
mode and P6.5 canvas.

### 2026-11-23 — P6.2: multi-turn rewrite + durable conversations

**Phase:** P6.2 complete

**Why:** Follow-ups such as "break it down by partner" cannot be answered by stateless
planning. The web client needs durable chat state, and the rewrite must be gated so a local
model is not called on every self-contained question.

**Backend**

- `query/rewrite.py`: `needs_rewrite()` heuristic gate (pronouns/references, elliptical short
  questions, leading conjunctions) and `rewrite_question()`. Self-contained questions skip the
  LLM entirely; rewrites use `REWRITE_SCHEMA` and the last six turns, and provider errors or
  empty results fall back to the original question. Only stored conversation context is used.
- `query/prompts.py`: added `REWRITE_SCHEMA` and a multi-turn `build_rewrite_prompt()` that asks
  for one standalone question without inventing filters, values, metrics, or time ranges.
- `query/pipeline.py`: `plan(..., history=...)` runs the rewrite before intent extraction.
  `PlanResult` carries `original_question` and a `rewrite` audit dict.
- `store/conversations.py`: SQLite chats/messages in the same DB as the audit store. Titles,
  100-chat / 200-message caps, chronological `turns()`, and `delete_from()` tail truncation for
  regeneration. Only questions and plan/answer summaries are stored — never raw ES documents.
- `api/service.py`: `plan()` validates `conversation_id`, truncates on `replace_message_id`,
  loads history, and records user/plan/result messages. Audit rows add `conversation_id` and
  `original_question`. Conversation writes are best effort so a store failure cannot break HITL.
- `api/app.py` / `api/schemas.py`: `/api/conversations` CRUD routes and the new plan fields.
- `store/db.py`: forward migration adds the two audit columns.
- Fixed a latent `EvaluatorReport.blocker_count` / `warning_count` attribute error in the
  assistant summary message; the report exposes `blockers` / `warnings` lists.

**Frontend**

- Conversation bar: new chat, saved-chat switching, message counts, and delete. The first
  question creates the chat; selecting a chat loads its read-only transcript via `HistoryCard`.
- The live entry feed remains the interactive plan/result view for the current session.
  Switching chats clears it; regeneration mirrors the API tail truncation and sends
  `replace_message_id` from the plan's `user_message_id`.
- Plan cards call out when a follow-up was resolved from history, showing the interpreted
  question and the rewrite reason.
- History switching and conversation actions are disabled while a plan or execution is in
  flight.

**Decisions**

- Rewrite runs before intent extraction so validation and the Evaluator see the standalone
  question, while the audit keeps both the user's words and the resolved question.
- The rewrite gate is a latency optimisation, not a correctness gate: false positives are safe
  because the model returns self-contained questions unchanged. No history means no extra call.
- Stored result messages keep only the narrative answer and metadata; no raw documents.
- Regeneration truncates the turn tail instead of appending a duplicate question.

**Verification**

- `python -m unittest discover -s tests`: **133 tests pass** (26 new: 10 rewrite, 10 conversation
  store, 6 API conversation/multi-turn). No ES or Ollama calls. Timestamps can tie inside a
  tight create loop, so pruning/list ordering now uses `rowid` as a deterministic tie-breaker.
- `npm run build`: TypeScript check + Vite production build succeed (~251 KB / ~77 KB gzipped).
- Local smoke (no ES/Ollama): health, settings (secret flags only), SPA index, conversation
  create/list/get/rename/delete, and plan-without-model → HTTP 400. All passed.
- Live ES execution, Docker, and a real-model multi-turn smoke remain unverified.

**Next:** ask for clearance before any live Elasticsearch verification, then P6.3 entity
quick-lookup, P6.4 freshness/live mode, and P6.5 canvas.

### 2026-11-23 — P6.0: FastAPI service + React/Vite web shell

**Phase:** P6.0 complete

**Why:** Streamlit is fine for the prototype, but the next features (multi-turn, quick-lookup,
freshness, canvas) need durable conversation state, richer interactions, and a stable API.
Migrating before adding those features avoids building them twice. Personas are removed from
the roadmap; auth is deferred while QueryLens runs locally.

**Backend (`querylens/api/`)**

- `service.py` owns mutable runtime settings, provider/ES factories, schema discovery, the
  plan store, audit writes, feedback, and log tailing. It contains no prompt or query logic.
- `POST /api/plan` returns a `plan_id` and SHA-256 `query_hash`. The hash canonicalizes DSL
  JSON so formatting-only edits do not invalidate an approval, while semantic edits do.
- `POST /api/execute` requires `approved: true` and the matching hash. Plans expire after 30
  minutes and are capped in memory. A host change resets ES capabilities so ES|QL support is
  never reused across clusters.
- Edited queries are revalidated with `validate_edited`, re-evaluated by the Evaluator, and
  risk-scored before execution. Failed validation or evaluation is audited as
  `approved=true, executed=false`.
- Secrets are accepted by `PUT /api/settings` but never returned; the public payload exposes
  only `es_password_set` / `es_api_key_set`.
- `app.py` exposes health, settings, models, provider/ES tests, schema discovery, plan,
  execute, feedback, runs, logs, and presets, plus SPA static serving when `web/dist` exists.
  CORS defaults to the Vite dev origins.
- `python -m querylens.api` binds `127.0.0.1:8000` by default and warns when asked to bind
  beyond loopback because there is no auth yet.
- Fixed `AuditStore` to close SQLite connections; the previous context manager committed but
  left handles open, which locked the DB file on Windows.

**Frontend (`web/`)**

- React 19 + TypeScript + Vite 8, no UI framework dependency. Production bundle is ~248 KB
  (~76 KB gzipped), so it stays light beside Ollama on the laptop.
- Settings drawer: Ollama URL/model, ES basic/API-key auth, TLS verification, index/time
  field/dialect, preset loading, schema discovery, and advanced domain/mapping context.
- Chat flow: time-window presets or custom range, plan card with intent, Evaluator and
  deterministic findings by severity, risk, editable query, regeneration feedback, and
  approve/regenerate/reject actions.
- Result card: narrative answer, meta chips, tabular rows, raw response, executed query,
  trace id, copy-answer, and thumbs feedback.
- The UI treats the backend hash as the approval token and updates it when an edited query
  is accepted; it never executes without `approved: true`.

**Verification**

- `python -m unittest discover -s tests`: **107 tests pass** (22 new API/service tests).
- `npm run build`: TypeScript check + Vite production build succeed.
- Local smoke test: API health returns `ok`, settings returns the xp2p preset, and `/`
  serves the built app with HTTP 200. No Elasticsearch or Ollama request was made.
- Live ES execution and Docker remain unverified in this environment.

**Next:** P6.2 multi-turn rewrite + conversation store, then P6.3 quick-lookup, P6.4
freshness/live mode, and P6.5 canvas. Ask the operator before running anything against a
real cluster.

### 2026-11-13 — Ollama-only, Evaluator rename, Evaluator v2, DSL re-baseline

**Phase:** P2.5 complete · P3 re-baseline

**Built**

- **Ollama-only runtime.** Deleted `querylens/llm/llamacpp.py`; `ProviderKind` now has
  only `OLLAMA`; the factory has one path; the UI provider radio is gone; the eval CLI
  accepts `--provider ollama` only; `.env.example`, Compose, README, and eval docs were
  updated. `LLMProvider` remains an internal protocol/test seam.
- **Critic → Evaluator.** `querylens/query/evaluator.py` replaces `critic.py`, with
  `run_evaluator`, `EvaluatorReport`, `EvaluatorIssue`, `EVALUATOR_SCHEMA`, and
  `build_evaluator_prompt`. `PlanResult.evaluator`, the pipeline loop
  (`max_evaluator_loops` / `QUERYLENS_MAX_EVALUATOR_LOOPS`), UI badges/findings, logs
  (`evaluator_result`), eval metrics, and tests were renamed. The audit schema uses
  `evaluator_json` and migrates legacy `critic_json` rows.
- **Evaluator v2 (deterministic + LLM).**
  - No bounded time range on the primary time field → blocker.
  - Resolved range beyond **15 days** → warning.
  - 7–15 days combined with document retrieval or sub-day buckets → warning.
  - Document retrieval above 20 rows → blocker (generation also hard-caps to 20).
  - Terms size above 100 or a high-cardinality terms field → warning.
  - More than ~1,000 time buckets → warning.
  - Leading wildcard/regexp → warning.
  - The LLM rubric adds resolvability (missing fields/entities, cross-index joins, writes,
    dialect limits, ambiguity) and explicit severity semantics. Blockers trigger
    regeneration (max 2); warnings are shown in the approval card and do not regenerate.
  - Corroboration drops hallucinated `missing_filter` and timeframe issues that
    deterministic checks contradict.
- **Risk policy** now uses the 15-day high threshold and adds document-size and
  high-cardinality terms signals.
- **Eval harness** reports Evaluator pass/first-pass/warning-free plus wide-timeframe,
  cost/granularity, and resolvability signals.
- **Tests:** new `tests/test_evaluator.py` (14 tests) plus the renamed core suite → **85
  tests**.

**Verification**

- `python -m unittest discover -s tests` → **85 tests, all pass**.
- `python -m compileall -q app_v4.py querylens tests scripts` → OK.
- Full 11-question DSL baseline, plan-only (`--model qwen2.5-coder:7b --dialect dsl`):
  - 11/11 ready, deterministic validation, Evaluator pass, first-attempt pass,
    warning-free, required fields, required values, and forbidden tokens.
  - 10/11 intent match. The miss is `amount_sum_by_partner`: the generated query is the
    correct `terms` + `sum` aggregation, but the intent labeled the shape `time_series`,
    which also produced a spurious time-series validation warning. This is an
    intent-shape coherence gap, recorded as a follow-up.
  - Latency p50 172.28s, p95/max 286.63s.
  - Saved to `tests/eval/baselines/ollama-qwen2.5-coder-7b-dsl.*`.
- Full 11-question ES|QL baseline, plan-only (`--model qwen2.5-coder:7b --dialect esql`):
  - 11/11 ready, deterministic validation, Evaluator pass, warning-free, required fields,
    required values, and forbidden tokens.
  - 10/11 Evaluator pass on the first attempt: `failed_count_scalar` regenerated once
    before passing.
  - 10/11 intent match. `amount_sum_by_partner` has the same intent-shape miss as the DSL
    run; the generated ES|QL query is the correct `STATS total_send_amount =
    SUM(send_amount) BY sending_partner.keyword | SORT ... | LIMIT 20`.
  - Latency p50 254.58s, p95/max 623.20s.
  - Saved to `tests/eval/baselines/ollama-qwen2.5-coder-7b-esql.*`.
- No Elasticsearch execution was performed; both baselines are plan-only.

**Not built / follow-ups**

- Intent-shape coherence: a `time_series` intent with no time-based grouping or bucket
  should deterministically become `terms`/`scalar`. The golden report's Failures section
  also lists only hard failures, not intent mismatches.
- Live Elasticsearch execution remains unverified (no cluster/credentials); Docker Compose
  remains authored but not runtime-tested.
- Next: P6 (multi-turn rewrite, entity quick-lookup, live mode, chat + canvas, personas).

---

### 2026-11-13 — vision update: Ollama-only, Critic becomes Evaluator

**Phase:** P2.5 planning · scope simplification

**Decisions**

- **Ollama is the only supported inference runtime.** The llama.cpp provider, its
  configuration/UI/eval paths, and the provider bake-off are discarded for this version.
  `LLMProvider` remains as an internal test seam only; adding another runtime is a deliberate
  later decision, not a configuration toggle.
- **The Critic is renamed the Evaluator.** It keeps the correctness/coverage checks and adds
  four explicit dimensions:
  - **Data granularity / query cost** — too much data fetched, cluster-heavy queries,
    transaction-level aggregation over long windows, high-cardinality terms, bucket
    explosions.
  - **Timeframe guardrail** — no time bound is a blocker; anything beyond **15 days** is
    flagged as a warning (configurable to a blocker later).
  - **Resolvability** — can the configured index/mapping/dialect answer the question?
    Missing fields/entities, joins across indices, writes, dialect limitations, and
    unresolvable ambiguity are blockers.
  - **Severity-based highlighting** — `blocker` issues trigger regeneration (max 2);
    `warning` issues are shown in the HITL approval card and do not force regeneration.
- The plan document (`plan/querylens-v4-implementation-plan.md`) was updated to match:
  Ollama-only architecture, Evaluator contract/rubric, cost/timeframe/resolvability checks,
  revised risk thresholds, roadmap (new P2.5), eval metrics, risks, and decisions.

**Verification**

- No application code was changed in this step. The last full run was **71 tests, all pass**.
- The full DSL baseline rerun and ES|QL baseline were interrupted by a server restart; the
  committed DSL baseline remains the earlier 10/11-intent run, and the targeted
  `retry_lookup` fix is verified separately (all gates pass, `size: 20`, newest-first).

**Follow-ups (active sequence)**

1. Restart Ollama; refresh the full DSL baseline and run the ES|QL baseline; commit the
   P0–P5 baseline.
2. Remove llama.cpp from code, config, UI, eval CLI, and docs.
3. Rename Critic → Evaluator across modules, prompts, audit fields, UI, logs, and tests.
4. Implement Evaluator v2 (cost, granularity, 15-day timeframe, resolvability) with a seeded
   test set and eval metrics.
5. Re-baseline both dialects, update this log, and commit the change set.
6. Then start P6 (multi-turn rewrite, entity lookup, live mode, canvas, personas).

---

### 2026-11-10 (night) — DSL baseline, intent-shape and document-size hardening

**Phase:** P3 hardening · evaluation baseline

**Built**

- Deterministic `apply_question_shape_hints()` in `query/intent.py`, wired into the pipeline.
  A request that says *show/find/list/display transactions* with no aggregation cue
  (count, total, per, top, breakdown, …) is corrected to `expected_shape = documents`,
  metric `none`, and a 20-row limit, with the correction recorded in `intent.assumptions`.
  This fixes the local model reading "show failed transactions that were retried" as a count.
- Document retrieval is hard-capped at 20 rows:
  - `cap_document_size()` rewrites a DSL `size` above 20.
  - `cap_esql_limit()` rewrites an ES|QL `LIMIT` above 20.
  - Both are applied only when the intent shape is `documents`, and every cap is logged as a
    repair. The shape hint keeps `intent.limit` in sync so the critic does not report a
    spurious limit mismatch.
- Critic corroboration: `run_critic()` now cross-checks `missing_filter` claims against the
  deterministic intent-coverage result. If every intent filter field/value is already in the
  query, a hallucinated `missing_filter` blocker is dropped instead of forcing a regeneration.
  This was observed on `retry_lookup`, where the critic missed an existing `exists` clause.
- Prompt guidance: document retrieval sorts by the primary time field descending (newest
  first); critic prompt explains the 20-row cap and that `exists` satisfies an `exists` intent
  filter.
- Full 11-question DSL baseline recorded:
  - All gates 11/11 (JSON, intent schema, validation, critic, first-attempt critic, required
    fields, required values, forbidden tokens, ready).
  - Intent match 10/11 before the shape hint; the only miss was `retry_lookup` (scalar count
    instead of documents).
  - Latency p50 162.52s, p95/max 258.96s on `qwen2.5-coder:7b` / Ollama.
  - Saved as `tests/eval/baselines/ollama-qwen2.5-coder-7b-dsl.md` and `.json`.

**Verification**

- `python -m unittest discover -s tests` → **71 tests, all pass**.
- Targeted `retry_lookup` rerun after the hint, cap, and critic fixes: ready/valid/critic/
  intent all **Y**, 1 attempt, 155.47s, DSL body `size: 20` with `sort` on
  `transaction_datetime` descending. This verifies the size cap end to end.
- Ollama was restarted after an unrelated Windows socket error (`wsarecv`); a direct
  `/api/generate` smoke call returned 200 before the rerun.

**Not built / follow-ups**

- Refresh the full DSL baseline with the fixed code, then run the full ES|QL baseline.
- Live Elasticsearch execution is still unverified (no cluster/credentials on this machine).
- Docker Compose and llama.cpp remain authored-but-untested.

---

### 2026-11-10 (late evening) — time-series checks, Docker demo stack, license

**Phase:** P3 hardening + P5 packaging

**Built**

- Deterministic time-series quality warnings in `query/validators.py`:
  - ES|QL: warns when a `time_series` query has no `BUCKET`/`DATE_TRUNC`, or when a
    `SORT` clause orders by a metric instead of the time field/time alias.
  - DSL: warns when a `time_series` query has no `date_histogram`/`auto_date_histogram`,
    or when a `terms` aggregation on the time field is ordered by `_count`.
  - These are warnings, not blockers, so valid queries are not regenerated; they surface in
    the validation summary and the UI.
- Prompt guidance for both dialects: keep time buckets chronological and never sort a time
  series by the metric.
- `Dockerfile`, `.dockerignore`, and `docker-compose.yml`: Elasticsearch 8.14.3 (security
  disabled for demo), Ollama, a one-shot `qwen2.5-coder:7b` pull, a one-shot demo seed, and
  the QueryLens Streamlit app on port 8501.
- `scripts/seed_demo.py`: creates `xp2p_logging_unique_txn` with the preset's mapping shape
  (text + `.keyword`, primary `transaction_datetime`) and indexes 480 deterministic synthetic
  transactions across the last 24 hours, including events in the last 15 minutes and the
  lookup id `1234567890`. `--reset` recreates the index so demo windows stay fresh.
- The Streamlit sidebar now seeds its initial provider URL, model, Elasticsearch host, and
  credentials from `AppConfig.from_env()`, so the Compose stack is prefilled.
- Added the Apache-2.0 `LICENSE` and documented the Docker demo in `README.md`.

**Verification**

- `python -m unittest discover -s tests` → **60 tests, all pass** (7 new time-series tests,
  5 new seed-script tests).
- Compose YAML parses with PyYAML and exposes the five expected services.
- `scripts/seed_demo.py` imports cleanly and generates 12 sample documents with the expected
  statuses, lookup id, recent timestamps, and 39 mapped fields.
- Docker is not installed on this machine, so the Compose stack and image build are
  **authored but not runtime-tested**. The seed script has also not yet run against a live
  Elasticsearch.

**Not built / follow-ups**

- Runtime-verify `docker compose up --build` once Docker is available.
- Full 11-question DSL baseline is running; record it and then run ES|QL/Auto.
- llama.cpp bake-off and live-cluster validation remain open.

---

### 2026-11-10 (evening) — golden-question evaluation harness

**Phase:** P3 · evaluation foundation

**Built**

- `tests/eval/golden_questions.yaml` — 11 xp2p questions covering scalar, terms, time-series,
  and document lookups across support, operations, and monitoring personas. Each question
  declares its expected shape/metric/filters/grouping, required fields and values, forbidden
  tokens, and an optional pinned dialect.
- `tests/eval/run_eval.py` — plan-only CLI by default. It runs the real pipeline (intent →
  generation → deterministic validation → critic) and scores JSON validity, intent-schema
  validity, validation, critic pass (overall and first attempt), intent match, required
  fields/values, forbidden tokens, optional execution success, and p50/p95/max latency. It uses
  a fixed reference timestamp for comparability and writes `report.md`, `report.json`, and a
  timestamped history JSON. Flags: `--provider ollama|llamacpp`, `--dialect auto|dsl|esql`,
  `--only`, `--tag`, `--limit`, `--execute`.
- `tests/test_eval.py` — tests for the scoring helpers: keyword/base field matching,
  prefix-safe value matching (`Fail` must not match `failed`, `RW` must not match `RWF`), and
  intent matching.
- `requirements.txt` now lists `PyYAML>=6.0`; `.gitignore` excludes eval logs and history.
- Confirmed against the Elasticsearch 8.14 docs that ES|QL supports `.keyword` multi-fields and
  recommends them for exact matches and aggregations. Text fields without a keyword subfield
  behave as `keyword` when no full-text function is used. This closes the open `.keyword` risk
  for ES|QL.

**Verification**

- `python -m unittest discover -s tests -v` → **48 tests, all pass**.
- Harness smoke, Ollama `qwen2.5-coder:7b`, two-question mixed run: `failed_by_flag` (DSL) and
  `volume_by_hour` (ES|QL) both ready in 1 attempt, 84 s and 104 s; every gate passed. The
  ES|QL query was
  `FROM ... | WHERE ... | STATS count = COUNT(*) BY BUCKET(transaction_datetime, 1h)`.
- The first `volume_by_hour` run exposed an ambiguous golden spec — "transaction volume" was
  read as `SUM(send_amount)` while the expectation was `COUNT(*)` — so the question was made
  explicit ("number of transactions per hour") and the expectation corrected. The corrected
  query used `COUNT(*)` and a time bucket with no metric sort.
- Earlier single-question smoke runs were 254 s (DSL) and 220 s (ES|QL) on a cold model; the
  warm mixed run was 84/104 s.
- The first ES|QL attempt also showed a quality gap: the critic accepted a time-bucketed query
  sorted by volume instead of time. It is not a correctness blocker, but it is a candidate
  deterministic check for time-series questions.

**Not built / follow-ups**

- The full 11-question bake-off on both dialects/providers is still pending; a local 7B model
  takes roughly 2–4 minutes per question on this machine.
- llama.cpp bake-off, Docker Compose, and the P6 items remain open.
- Live Elasticsearch execution is still unverified; there is no cluster in the workspace.

**Next**

1. Run the full golden set on `qwen2.5-coder:7b` for DSL and ES|QL, then record the baseline
   report.
2. Run the same set through llama.cpp and compare.
3. Then Docker Compose + seeded demo data.

---

### 2026-11-10 (later) — real-model validation, intent coverage, deterministic repairs

**Phase:** P2/P3 hardening · live-model smoke testing

**Built**

- `check_intent_coverage()` in `query/validators.py`: verifies that every intent filter
  field/literal, grouping field, and metric field appears in the generated DSL/ES|QL. It is
  wired into `validate_query(..., intent=...)` for both initial generation and edited queries.
  This catches dropped filters that the LLM critic missed in live testing.
- Deterministic repairs, applied before validation and logged:
  - `repair_dsl_body()` moves a nested `track_total_hits` to the top level (observed inside a
    `terms` aggregation).
  - `repair_esql()` converts simple single-quoted ES|QL literals to double quotes, ignoring
    apostrophes inside double-quoted strings.
- Logging fixes:
  - `configure_logging(log_dir=...)` now appends `querylens.log` when given a directory;
    previously it wrote a file named `logs`.
  - Redaction now splits keys on separators/camelCase, so `critic_passed`,
    `validation_passed`, `bypass`, and `author` are not redacted, while `db_password`,
    `apiKey`, and `access_key` are.
- Critic prompt: explicit dialect rules — ES|QL `STATS ... BY` is a valid terms breakdown,
  `SORT`/`LIMIT` after `STATS` are valid, and the critic must not demand DSL `aggs` for ES|QL.
- Generation prompt: every intent filter must be applied even when grouping by the same
  field; `track_total_hits` must be top-level; `STATS` aliases use `name = expression`.

**Verification**

- `python -m unittest discover -s tests -v` → **39 tests, all pass**.
- Streamlit `AppTest.from_file("app_v4.py").run()` → no exceptions/errors, sidebar renders.
- Real Ollama `qwen2.5-coder:7b` planning smoke (no Elasticsearch required):
  - DSL: ready in 1 attempt, 118 s; validation and critic pass; `track_total_hits` repaired to
    the top level.
  - ES|QL: ready in 1 attempt, 112 s; validation and critic pass; query includes the time
    range, `operation.keyword`, `flag.keyword`, `STATS total = COUNT(*) BY flag.keyword`,
    `SORT`, and `LIMIT`.
  - Earlier runs reproduced the model dropping filters and placing `track_total_hits` inside
    the `terms` aggregation; the new coverage checks and repairs caught/fixed both. The
    critic initially rejected valid ES|QL `STATS ... BY` as missing DSL `aggs`; the dialect
    rules fixed that.
- Ollama `qwen2.5:7b` ES|QL: ready in 1 attempt, 263 s; validation and critic pass. Its intent
  included the `flag` filter but not the coder model's extra `operation` assumption, so the
  query matched its own intent. This is early bake-off evidence, not a full comparison.

**Not built / follow-ups**

- Still no live Elasticsearch cluster in the workspace, so execution against ES is unverified.
- llama.cpp bake-off, golden-question eval harness, Docker Compose, and the P6 items remain
  open.

**Next**

1. Run the same DSL and ES|QL plans against a real cluster; inspect `es_error_response` if a
   query is rejected.
2. Use the 39-test baseline as the regression gate for the eval harness.

---

### 2026-11-10 — DSL contract fix + traceable rotating logs

**Phase:** P1/P2 hardening · observability foundation

**Built**

- `querylens/logging_config.py` — rotating file handler (`RotatingFileHandler`,
  5 MB × 5 by default), trace-id context (`ql-YYYYMMDDTHHMMSS-xxxxxxxx`), structured
  one-line events, recursive secret redaction (passwords, API keys, bearer tokens,
  credentials in URLs), `tail_log()`/`read_log_bytes()` for the UI, and env configuration
  (`QUERYLENS_LOG_*`).
- DSL output contract: `DSL_OUTPUT_SCHEMA` now uses the wrapper key `search_body` instead of
  `query`. Added `coerce_dsl_body()` in `query/validators.py`, which accepts the new wrapper,
  the legacy `{"query": <body>}` wrapper, a wrapper around a bare clause, a flattened body,
  and a bare clause. Wrapper-only keys such as `notes` are stripped before execution.
- `QueryPipeline` now coerces DSL output before validation, uses coercion for edited queries,
  and records a trace id on every `PlanResult`.
- Stronger deterministic DSL checks: `terms`/`time_series` shapes require an aggregation,
  `size` must be a non-negative integer, missing `size` for scalar/aggregation questions is a
  warning, and unknown top-level keys are flagged.
- ES|QL hardening: prompt explicitly bans SQL syntax; validator blocks `SELECT`,
  `GROUP BY`, `ORDER BY`, `HAVING`, SQL `JOIN`, single-quoted strings,
  `COUNT(DISTINCT ...)`, and `STATS ... AS ...` before execution. The prompt and tests now
  use the documented `STATS total = COUNT(*)` form (Elastic docs confirm `name = expression`,
  not `expression AS name`).
- `ESError` now includes a concise response-body excerpt in its message, and the full body is
  logged as `es_error_response` with method/path/status/trace id.
- UI: trace chips on plan/answer cards, sidebar **🧾 Logs** expander with download, failed
  planning and failed execution audited with `executed=False`, `error`, and `trace_id`.
  Human-approved runs blocked by validation or the verifier keep `approved=True` but are
  recorded as not executed. Capability state is reset when the cluster URL changes, and
  forced ES|QL is blocked when the connected cluster reports it unavailable.
- Audit store: forward migration adds `trace_id` to existing SQLite databases; audit writes
  log success/failure. `README.md` documents logging, the DSL contract, and ES|QL 400
  troubleshooting.

**Decisions**

- **`search_body` is the contract, coercion is the safety net.** The old `query` wrapper
  collided with the search body's own `query` key, which caused the v4 blocker. The schema is
  now unambiguous, but the pipeline still accepts legacy shapes so existing model prompts and
  saved examples keep working.
- **Failures are first-class audit events.** A run that fails validation, planning, or ES
  execution is written with `executed=False` and the trace id, so support can correlate the
  UI error with the log file.
- **Logs are redacted and local.** No telemetry; secrets never reach the log file. Trace ids
  are the join key between UI, logs, and SQLite.
- **ES|QL errors must be diagnosable.** The HTTP body is surfaced in the exception and logged;
  the next live 400 can be fixed from the log without guessing.

**Verification**

- `python -m compileall querylens app_v4.py tests` → OK.
- `python -m unittest discover -s tests -v` → **29 tests, all pass** (DSL coercion, wrapper
  key stripping, shape/size validation, ES|QL SQL-ism blocking, trace/redaction logging,
  legacy-clause pipeline recovery, edited-query coercion).
- Streamlit `AppTest.from_file("app_v4.py").run()` → no exceptions, no error elements,
  sidebar renders.
- Mocked ES 400 smoke test: `ESError` message included
  `line 1:12: mismatched input GROUP BY`; log contained `es_error_response` with the body and
  trace id `ql-test-es`; SQLite audit row stored the same trace id and `executed=0`.

**Not built / follow-ups**

- The real ES|QL `/_query` 400 still needs one live run to capture the exact parse reason.
  The new log and error surfacing are the diagnostic path; the SQL-ism validator removes the
  most likely causes before execution.
- No live test against a real Ollama/llama.cpp model or a real Elasticsearch cluster in this
  entry.
- Docker Compose/demo data and the provider bake-off remain open.

**Next**

1. Run one ES|QL question against the real cluster, read `es_error_response` in the log, and
   fix the remaining prompt/validator gap (if any).
2. Run the same question through DSL to confirm the `search_body` contract end-to-end.
3. Build the golden-question eval harness and Ollama vs llama.cpp bake-off.

---

### 2026-11-09 — v4 foundation: modular core, critic, HITL, dialects

**Phase:** P0 complete · P1 baseline · P2 baseline · P3 partial · P4 baseline

**Planning artifacts**

- Added [`plan/querylens-v4-implementation-plan.md`](./querylens-v4-implementation-plan.md)
  (self-hosted scope, Ollama/llama.cpp, HITL policy, ES|QL switchable, phased roadmap).
- Added [`plan/context/xp2p_logging_unique_txn.md`](./context/xp2p_logging_unique_txn.md)
  with the canonical `DOMAIN_CONTEXT` and `MAPPING_SUMMARY` for
  `xp2p_logging_unique_txn`. This is now the built-in preset and the acceptance reference
  for schema auto-discovery.
- Added this development log.

**Built — core package**

- `querylens/config.py` — provider/dialect/approval enums, `ProviderConfig`, `ESConfig`,
  `AppConfig`, env loading.
- `querylens/presets.py` — embedded `xp2p` preset (domain + mapping + time field).
- `querylens/llm/` — provider protocol (`base.py`), `OllamaProvider`, `LlamaCppProvider`
  (OpenAI-compatible, structured-output fallback), provider factory, JSON response parser.
- `querylens/es/` — read-only `ESClient` (search + ES|QL only, capability probe),
  `SemanticModel` with mapping-summary parser and live discovery (mapping + sampled
  documents + value dictionaries), Auto dialect heuristic.
- `querylens/query/` — `IntentSpec` contract, prompt builders and JSON schemas,
  deterministic validators (field existence, `.keyword` usage, time range, scripts,
  size/agg limits), LLM critic with evidence-required verdicts, risk scorer,
  `ApprovalPolicy`/HITL decision, result normalizer, and the orchestration pipeline.
- `querylens/store/db.py` — SQLite audit store (`query_runs`, `feedback`), local file only.
- `querylens/ui/` — Streamlit v4 UI with sidebar configuration, preset loading, schema
  discovery, dialect selector, time presets, chat, **approval card**, streaming
  interpretation, query/verification/results expanders, CSV export, auto-charts, feedback.

**Built — app shell and tests**

- `app_v4.py` — v4 entry point (`streamlit run app_v4.py`).
- `tests/test_core.py` — 13 unit tests covering mapping parsing, field lookups, DSL/ES|QL
  validators, intent validation, risk/policy decisions, critic evidence rule, and the full
  pipeline with a fake provider.
- `.gitignore`, updated `requirements.txt` (added `pandas`).

**Key decisions**

- **HITL is a policy, not a UI branch.** v4 always uses `ApprovalPolicy.ALWAYS`; production
  profiles are pinned to manual approval. `RISKY_ONLY`/`NEVER` are implemented in the policy
  layer but not exposed in the v4 UI.
- **Intent spec first.** Generation and criticism both operate on a structured intent
  (metric, filters, group-by, time range, expected shape), which makes verification far more
  reliable than comparing English to DSL directly.
- **Evidence rule for the critic.** An issue is only actionable if it cites both question
  evidence and a query path; otherwise it is dropped. This prevents hallucinated critiques.
- **Deterministic checks run before the LLM critic** and block execution on field, time, and
  safety violations.
- **Dialect switchable.** Auto selects ES|QL for analytics when the cluster supports it
  (capability probe) and DSL for document/support lookups. ES|QL is not forced; DSL remains
  the escape hatch.
- **Provider abstraction from day one.** Ollama is the default; llama.cpp is available for
  grammar-constrained decoding and can become the default after the bake-off.
- **Audit locally.** SQLite at `~/.querylens/querylens.db` by default; no external service,
  no telemetry.
- **v3 is untouched.** `app_v3.py` remains the stable reference build while v4 evolves.

**Verification**

- `python -m compileall querylens app_v4.py tests` → OK.
- `python -m unittest discover -s tests -v` → 13 tests, all pass.
- `streamlit run app_v4.py --server.headless true` → HTTP 200 on a test port.
- Streamlit `AppTest.from_file("app_v4.py").run()` → no exceptions; widgets render.

**Not built yet**

- Docker Compose + seeded demo Elasticsearch (P5).
- Ollama vs llama.cpp evaluation harness and bake-off report (P3 remainder).
- ES|QL result chart polish and broader dialect tests (P4 remainder).
- Live mode, freshness/ingest-rate indicators, multi-turn rewrite, entity lookup,
  chat + canvas, persona presets (P6).
- Git repository initialization and first commit (recommended; `.gitignore` is ready).
- Docs site/quickstart beyond the README.

**Next**

1. Build the golden-question eval harness and run the Ollama/llama.cpp bake-off (P3).
2. Add Docker Compose with demo data and a 5-minute quickstart (P5).
3. Start P6 with live mode + freshness, then multi-turn rewrite.
4. Add ES|QL-specific tests against a real 8.14+ cluster.

---

## v3 baseline (stable reference)

**Entry point:** `streamlit run app_v3.py`

**What v3 does**

- Streamlit chatbot UI with dark theme and custom CSS.
- Sidebar: Ollama URL/model auto-detection, lockable index/time-field/domain/mapping
  configuration, ES basic-auth connection with cluster-health check, reset.
- Main: time presets (15 min → 7 days / Custom) with >7-day warning, chat history.
- Two-step flow: Ollama generates ES DSL JSON → user reviews/edits → user clicks
  **Execute in Elasticsearch** → query runs → Ollama interprets the result in plain English.
- Results: table view, documents, aggregations, CSV download, auto line/bar charts from
  aggregation buckets, raw JSON.
- Generation time / interpretation time / ES took / range chips.

**Known limitations (why v4 exists)**

- Single 1,134-line file; no separation of concerns.
- Ollama-only; no provider abstraction.
- DSL only; no ES|QL.
- Manual domain/mapping context; no schema discovery.
- No deterministic validation of fields, time bounds, or query safety.
- No critic/verifier between generation and execution.
- No risk scoring or execution policy (HITL exists only as a button).
- No audit trail, no persistence, no feedback loop.
- `requirements.txt` was missing `pandas` (fixed in v4).
- Not a git repository; versions tracked by filename only.

---

## v2 summary (archived)

`app_v2.py` — chat-style UI using native `st.chat_message`, editable JSON query before
execution, `st.status` pipeline display, ES result tabs, and the "senior ELK analyst"
interpretation prompt. Still Ollama-only, DSL-only, no validation/critic.

## v1 summary (archived)

`app.py` — first version. Form-based two-panel layout (index/time/domain/mapping on the
left; time range + question on the right), generated JSON with syntax highlighting,
download, and a live `Fetch from Cluster` view. The README was written for this version.

---

## Entry template

```markdown
### YYYY-MM-DD — <short title>

**Phase:** <P0..P6 or ad-hoc>
**Built:** <files/components>
**Changed:** <behavior or architecture changes>
**Decisions:** <why>
**Verification:** <commands/results>
**Not built / follow-ups:** <gaps>
**Next:** <one to three concrete next steps>
```
