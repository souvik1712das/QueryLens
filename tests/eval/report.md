# QueryLens evaluation report

- **Generated:** 2026-11-13T08:57:38Z
- **Provider:** ollama · `qwen2.5-coder:7b`
- **Dialect requested:** esql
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
| Evaluator pass on first attempt | 10/11 (90.9%) |
| Evaluator warning-free | 11/11 (100.0%) |
| Intent match | 10/11 (90.9%) |
| Required fields present | 11/11 (100.0%) |
| Required values present | 11/11 (100.0%) |
| No forbidden tokens | 11/11 (100.0%) |
| Ready (all gates) | 11/11 (100.0%) |
| Latency p50 / p95 / max | 254.58s / 623.2s / 623.2s |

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
| 1 | `failed_count_scalar` | esql | Y | Y | Y | N | 0 | Y | Y | Y | 2 | 337.88s |
| 2 | `failed_by_flag` | esql | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 159.3s |
| 3 | `errors_top` | esql | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 623.2s |
| 4 | `volume_by_hour` | esql | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 338.09s |
| 5 | `volume_by_country` | esql | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 254.58s |
| 6 | `success_by_currency` | esql | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 324.82s |
| 7 | `partner_volume` | esql | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 304.78s |
| 8 | `amount_sum_by_partner` | esql | Y | Y | Y | Y | 0 | N | Y | Y | 1 | 142.02s |
| 9 | `transaction_lookup` | dsl | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 195.31s |
| 10 | `retry_lookup` | esql | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 160.06s |
| 11 | `corridor_rw_ke` | esql | Y | Y | Y | Y | 0 | Y | Y | Y | 1 | 151.87s |

## Failures

None. Every question passed all gates.
