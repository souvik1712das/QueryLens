# QueryLens evaluation report

- **Generated:** 2026-11-13T08:00:57Z
- **Provider:** ollama · `qwen2.5-coder:7b`
- **Dialect requested:** dsl
- **Note:** a question may pin its own dialect; the per-question table shows the
  dialect actually used.
- **Mode:** plan-only
- **Reference time:** 2026-11-10T08:15:00Z
- **Questions:** 11

## Summary

| Metric | Result |
|---|---|
| JSON valid | 11/11 (100.0%) |
| Intent schema valid | 11/11 (100.0%) |
| Deterministic validation | 11/11 (100.0%) |
| Evaluator pass | 11/11 (100.0%) |
| Evaluator pass on first attempt | 11/11 (100.0%) |
| Evaluator warning-free | 11/11 (100.0%) |
| Intent match | 10/11 (90.9%) |
| Required fields present | 11/11 (100.0%) |
| Required values present | 11/11 (100.0%) |
| No forbidden tokens | 11/11 (100.0%) |
| Ready (all gates) | 11/11 (100.0%) |
| Latency p50 / p95 / max | 172.28s / 286.63s / 286.63s |

## Evaluator signals

| Signal | Questions |
|---|---|
| Wide timeframe warnings (> 15 days) | 0 |
| Cost/granularity warnings | 0 |
| Resolvability blockers | 0 |
| Queries with any warning | 0 |

## Per question

| # | id | dialect | ready | valid | evaluator | 1st | warn | intent | fields | values | attempts | elapsed |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `failed_count_scalar` | dsl | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 249.99s |
| 2 | `failed_by_flag` | dsl | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 155.87s |
| 3 | `errors_top` | dsl | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 283.13s |
| 4 | `volume_by_hour` | esql | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 204.29s |
| 5 | `volume_by_country` | dsl | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 159.44s |
| 6 | `success_by_currency` | dsl | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 273.88s |
| 7 | `partner_volume` | dsl | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 286.63s |
| 8 | `amount_sum_by_partner` | dsl | Y | Y | Y | Y | 0 | N | Y | Y | 1 | 150.94s |
| 9 | `transaction_lookup` | dsl | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 136.26s |
| 10 | `retry_lookup` | dsl | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 165.77s |
| 11 | `corridor_rw_ke` | dsl | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 172.28s |

## Failures

None. Every question passed all gates.
