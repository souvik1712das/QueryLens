# Golden-question evaluation

This folder contains the deterministic evaluation harness for QueryLens v4. It runs the real
planning pipeline against a local model and scores each answer without needing Elasticsearch
(unless `--execute` is passed).

## Quick start

```powershell
# From the repo root, with the project venv active
python -m tests.eval.run_eval `
  --model qwen2.5-coder:7b --dialect dsl
```

Useful flags:

| Flag | Purpose |
|---|---|
| `--provider ollama` | Inference runtime (Ollama only) |
| `--model` | Ollama model name |
| `--dialect auto\|dsl\|esql` | Base dialect; a question may pin its own |
| `--only id1,id2` | Run specific questions |
| `--tag support` | Run questions with a tag |
| `--limit N` | Stop after N questions |
| `--execute` | Execute ready plans against `QUERYLENS_ES_*` |
| `--reference ISO` | Override the fixed "now" used for time windows |

## Golden question format

```yaml
- id: failed_count_scalar
  question: "How many transactions failed in the last 15 minutes?"
  window_minutes: 15          # time window ending at the reference timestamp
  dialect: dsl                # optional: auto | dsl | esql
  tags: [support, scalar]
  expected:
    shape: scalar             # scalar | terms | time_series | documents
    metric: count             # count | sum | avg | min | max | cardinality | none
    metric_field: send_amount # required for non-count metrics
    filters:
      - {field: flag.keyword, op: eq, value: Fail}
    group_by: [flag.keyword]
    must_contain_fields: [transaction_datetime, flag.keyword]
    must_contain_values: [Fail]
    forbidden: [script, runtime_mappings]
```

`must_contain_fields` accepts either the `.keyword` path or its base name. Values are matched
with alphanumeric boundaries, so `Fail` does not match `failed` and `RW` does not match `RWF`.

## Scoring

The harness reports:

- JSON validity and intent-schema validity
- deterministic validation pass rate
- evaluator pass rate, overall and on the first attempt
- evaluator warning-free rate
- intent match (shape, metric, filters, grouping)
- required fields/values and forbidden tokens
- evaluator signals: wide-timeframe warnings, cost/granularity warnings, resolvability
  blockers, and queries with any warning
- execution success when `--execute` is used
- p50/p95/max latency

Reports are written to `report.md` and `report.json`; timestamped copies go to `history/`
(gitignored). The default reference timestamp is `2026-11-10T08:15:00Z`, so runs are
comparable across models, prompts, and dialects.

## Baselines

Committed reference runs live in `baselines/` as a `.md` report plus its `.json` data. They
record the full 11-question suite for a specific provider/model/dialect combination:

| Baseline | Dialect | Result |
|---|---|---|
| `ollama-qwen2.5-coder-7b-dsl` | DSL | 11/11 ready, 11/11 Evaluator pass, 10/11 intent, 0 warnings, p50 172.28s |
| `ollama-qwen2.5-coder-7b-esql` | ES|QL | 11/11 ready, 11/11 Evaluator pass, 10/11 first attempt, 10/11 intent, 0 warnings, p50 254.58s |

The committed ES|QL baseline predates the live Elasticsearch 9.4.2 verification: its queries
use a single `=` for equality in `WHERE`, which ES rejects. The current pipeline repairs those
to `==` before validation and execution; `tests/test_eval.py` checks that the baseline queries
normalize cleanly. Refresh the baseline when you next run the full ES|QL suite.

To refresh a baseline, run the full suite and copy the generated report:

```powershell
python -m tests.eval.run_eval --model qwen2.5-coder:7b --dialect dsl --timeout 900
Copy-Item tests/eval/report.md  tests/eval/baselines/ollama-qwen2.5-coder-7b-dsl.md
Copy-Item tests/eval/report.json tests/eval/baselines/ollama-qwen2.5-coder-7b-dsl.json
```

Keep the same reference timestamp and model when comparing runs; latency depends heavily on
the host, so treat it as a trend, not a target.

## Interpreting failures

A question can be `ready=Y` but `intent=N`: the query passed validation and the evaluator but
did not match the golden expectation. Check whether the question is genuinely ambiguous before
changing the prompt or validator. The first harness run found exactly this with "transaction
volume" (the model chose `SUM(send_amount)`; the spec expected `COUNT(*)`).
