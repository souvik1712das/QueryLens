---
title: QueryLens — Overview
date: 2026-11-30
owner: Souvik Das
status: Current
tags:
  - querylens
  - ai
  - elasticsearch
  - context-aware-ai
  - local-first
application version: v4
---

# QueryLens  — Overview

---

## Installation

### Prerequisites

- Python 3.12 or newer
- Node.js and npm
- Ollama running locally with the `qwen2.5-coder:7b` model (or any suitable model)
- Access to an Elasticsearch cluster with an appropriate index and time field

### Local setup

```powershell
# From the repository root
python -m venv ..\.venv
..\ .venv\Scripts\python.exe -m pip install -r requirements.txt
cd web
npm install
npm run build
cd ..
```

Create `querylens/env` locally with your Elasticsearch credentials. This file is
gitignored and must never be committed:

```text
QUERYLENS_ES_HOST : your-elasticsearch-host
QUERYLENS_ES_USER : your-username
QUERYLENS_ES_PASSWORD : your-password
```

Start the app:

```powershell
start_querylens.bat
```

Open `http://127.0.0.1:8000`.

> [!warning] Local use only
> QueryLens has no authentication yet. Keep it bound to `127.0.0.1` and do not
> expose it to a shared network without an authenticating reverse proxy.

---

## Executive summary

QueryLens is a **self-hosted AI assistant** that lets support and operations teams ask questions about live Elasticsearch data in plain English, without writing database queries.

The key design choice is that **nothing touches the data until a human approves it**. Every question becomes a readable plan showing what the system intends to do, which query it will run, what risks or cost concerns were found, and why. Only after explicit approval does a read-only query run against Elasticsearch.

Today the web application is working end to end: chat, approval, results, follow-up questions, quick lookups, data-freshness indicators, and a persistent results board. It has been verified against a live Elasticsearch 9.4.2 cluster using both supported query languages.

> [!success] Why this matters
> - Faster answers for support and operations teams.
> - Less dependence on specialists to write queries.
> - Customer data stays inside our environment — no external AI service is used.
> - Every execution is reviewed, traceable, and recorded locally.

---

## 1. Solution objective

### The problem

Useful transaction data already sits in Elasticsearch, but asking a question normally requires someone who knows the index fields and the query language. That creates delays, key-person dependency, and a risk that informal reports are produced without a clear audit trail.

### What QueryLens is intended to do

1. **Make data questions conversational.** Users ask in ordinary English, for example: *“How many transactions failed in the last 15 minutes?”*
2. **Translate, but do not act silently.** The system turns the question into a structured intent and then a query, and shows both for review.
3. **Keep humans in control.** Execution requires explicit approval of the exact query shown.
4. **Keep the deployment private.** Ollama runs locally; no customer data is sent to a third-party model provider.
5. **Make the result usable.** Answers include a short interpretation, tables and simple charts, export options, and the option to pin a compact summary to a working board.
6. **Make the activity auditable.** Each attempt — successful or failed — is recorded locally with a trace id.

### Design principles

| Principle | How it shows up in the product |
|---|---|
| **Human approval before execution** | Every query is shown with an intent summary, risk level, and reviewer findings before it can run. |
| **Read-only by construction** | The Elasticsearch connection only supports search and analytics calls. There are no write or delete operations. |
| **Bounded and cost-aware** | Time ranges, result sizes, and document retrieval are capped; broad or expensive questions are flagged. |
| **Local-first and private** | Self-hosted Ollama model; no telemetry; local SQLite audit and logs. |
| **Explainable** | The user sees what the system understood, what it will run, and any warnings before approving. |

---

## 2. Current capabilities

| Capability                       | What it means for a user                                                                                                                                                                        |
| -------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Plain-English questions**      | Users ask about transaction volumes, failures, partners, countries, currencies, error codes, and time windows without knowing query syntax.                                                     |
| **Two query languages**          | ES\|QL is used for analytics; DSL is used for document-style lookups. An automatic mode chooses where possible.                                                                                 |
| **Human-in-the-loop approval**   | The approval card shows the plain-English intent, the actual query, risk level, and reviewer findings. Approval is bound to the exact query text.                                               |
| **Automatic checks and review**  | Deterministic checks verify fields, time bounds, filters, and result limits. A second AI “Evaluator” reviews the question, intent, and query for coverage, cost, time range, and resolvability. |
| **Regeneration on blockers**     | If a check fails, the system retries with specific feedback. Warnings are displayed but do not automatically block approval.                                                                    |
| **Multi-turn conversations**     | Follow-ups such as *“break it down by partner”* are resolved against the previous turn. Chats are saved and can be resumed or deleted.                                                          |
| **Quick lookup**                 | Pasting an ID, Phone Number, email, or account value suggests the best-matching field and creates a bounded lookup plan through the same approval flow.                                         |
| **Data freshness and live mode** | A badge shows how recent the data is and the recent ingest rate. Optional polling keeps the badge current; it never re-runs a query.                                                            |
| **Persistent canvas**            | Users can pin a headline, short answer, or small chart to a side board that stays with the chat across reloads. Only compact summaries are stored.                                              |
| **User-friendly results**        | Short interpretation, expandable query and result sections, simple charts, CSV export, raw JSON, and feedback buttons.                                                                          |
| **Audit trail and traceability** | Every execution attempt is written to a local audit database with a trace id; logs rotate and are redacted.                                                                                     |
| **One-step local launch**        | A Windows launcher loads settings, builds the web client if needed, and opens the app on the local machine.                                                                                     |

---

## 3. High-level flow

```mermaid
flowchart TD
    A["User asks a question in plain English"] --> B["Web app sends it to the local QueryLens service"]
    B --> C{"Is this a follow-up?"}
    C -- Yes --> D["Use saved chat context to clarify the question"]
    C -- No --> E["Use the question as written"]
    D --> F["AI model drafts an intent:<br/>metric, filters, time window, grouping"]
    E --> F
    F --> G["Generate a query:<br/>ES|QL or DSL"]
    G --> H["Automatic checks:<br/>fields, time bounds, size, safety, cost"]
    H --> I["AI Evaluator reviews<br/>question, intent and query"]
    I --> J{"Any blocking issues?"}
    J -- Yes --> F
    J -- No --> K["Approval card:<br/>intent, query, risk, findings"]
    K --> L{"Human approves the exact query?"}
    L -- No --> M["Nothing runs"]
    L -- Yes --> N["Read-only query sent to Elasticsearch"]
    N --> O["Results summarized and displayed"]
    O --> P["Optionally pin a compact summary to the canvas"]
    O --> Q["Audit row and trace id written locally"]
```

> [!note] The important gate
> The approval step is enforced by the server, not just by the browser. If the query differs from the one reviewed, execution is rejected. The system never adopts a new query hash from an error response.

---

## 4. Screenshot placeholders

---

## 5. Technology used

| Layer               | What we use                                     | Why it matters                                                                                                        |
| ------------------- | ----------------------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| **User interface**  | React + Vite                                    | A responsive browser app that runs on a laptop without a heavy client install.                                        |
| **Local service**   | FastAPI                                         | A small backend that owns settings, approval enforcement, and the audit trail. It contains no query-generation logic. |
| **AI runtime**      | Ollama, locally hosted                          | Runs the model inside our environment. The current model is `qwen2.5-coder:7b`. No external AI provider is used.      |
| **Query languages** | Elasticsearch DSL and ES\|QL                    | DSL supports precise document lookups; ES\|QL supports analytics and aggregations.                                    |
| **Query pipeline**  | Intent → generation → checks → Evaluator → risk | A structured, reviewable path from question to query, rather than a single opaque answer.                             |
| **Local storage**   | SQLite                                          | Stores conversations, bounded canvas summaries, and audit records. No raw Elasticsearch documents are persisted.      |
| **Logging**         | Rotating, redacted local log files              | Useful for support and investigations without exposing credentials.                                                   |
| **Evaluation**      | Golden-question harness                         | Eleven representative questions score intent, validation, Evaluator verdicts, and latency.                            |
| **Packaging**       | Docker Compose demo plus a Windows launcher     | Composite stack is available for local demos; the Windows launcher is the verified day-to-day path on this machine.   |

> [!info] Plain-language note
> “DSL” and “ES|QL” are two ways of asking Elasticsearch a question. Users never need to see them unless they choose to inspect the proposed query during approval.

---

## 6. Current status and evidence

| Area                       | Status                                                                                                                                           |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| **Core product**           | Built and working as the primary v4 web app. v3 remains the stable fallback.                                                                     |
| **Approval model**         | Server-enforced, hash-bound approval; plans expire after 30 minutes.                                                                             |
| **Live data verification** | Completed for one DSL query and one ES\|QL query on Elasticsearch 9.4.2.                                                                         |
| **Automated quality**      | 208 Python tests pass; web production build passes; web/API parity checks pass.                                                                  |
| **Packaging**              | Docker Compose files exist for a self-contained demo, but Docker is not installed on this machine, so the Compose path is not yet verified here. |
| **Latest change**          | A footer with the creator credit and LinkedIn link was added to the web app.                                                                     |

> [!tip] Result of the live check
> The first ES|QL attempt exposed a syntax issue that the automated checks had missed. It was fixed in the product: the query form now uses the correct equality operator, and a regression test prevents the issue from returning. This is a good example of the value of live verification before a wider rollout.

---

## 7. Limitations and next steps

### Limitations today

| Limitation                             | What it means                                                                                                                                                                                                          |
| -------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **No authentication yet**              | The app is intended for a single user on a local machine. It must not be exposed to a network without an authenticating reverse proxy.                                                                                 |
| **Ollama only**                        | There is no cloud-model fallback. Model quality and response time depend on the local hardware; a plan can take a few minutes on a laptop CPU.                                                                         |
| **Manual approval for every query**    | Risk-based or automatic approval is not enabled. This is deliberate: safety currently takes priority over speed.                                                                                                       |
| **One main data domain**               | The built-in profile targets the xp2p transaction-log domain. Persona presets for other teams are deferred.                                                                                                            |
| **Bounded results**                    | Document retrieval is capped at 20 records and stored canvas cards hold only compact summaries. QueryLens is not a full BI or reporting platform.                                                                      |
| **No cross-index joins or alerting**   | Questions that need joins across indices, scheduled reports, or Watchers-style alerts are out of scope for this version.                                                                                               |
| **Freshness does not refresh results** | Live mode only updates the freshness badge. Previously executed results remain as they were and must be re-approved if rerun.                                                                                          |
| **Live regression is early**           | Only two queries have been executed against the live cluster. Broader live testing and an updated ES\|QL baseline are still pending.                                                                                   |
| **One evaluation-label caveat**        | In the golden-question set, one query is correctly written but labelled with the wrong intent shape. All 11 questions still pass the safety and quality gates; this is a scoring-label issue, not a functional defect. |

### Recommended next steps

1. **Decide the Streamlit reference client’s future** — keep it as a developer tool or retire it.
2. **Refresh the ES|QL baseline** so reference reports include the corrected query syntax.
3. **Add authentication** before any shared or network deployment.
4. **Run a broader live regression** across the golden questions and the lookup / freshness / canvas flows.
5. **Then consider** risk-based approval, persona presets, and alerting.

---

## 8. Short glossary

| Term | Meaning |
|---|---|
| **HITL** | Human-in-the-loop. A person must approve the query before it runs. |
| **Intent** | A structured summary of what the user means: metric, filters, time range, and grouping. |
| **Evaluator** | A second AI check that reviews the question, intent, and query for correctness, coverage, cost, and resolvability. |
| **Blocker** | A problem serious enough that the query is regenerated before approval. |
| **Warning** | A concern the reviewer should see, but not a hard stop. |
| **Canvas** | A side board that keeps small summaries of results for the current chat. |
| **Freshness** | How recent the newest document in the index is, plus the recent ingest rate. |

---

