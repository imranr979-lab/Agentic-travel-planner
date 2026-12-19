# Service level objectives

| SLI | Definition | SLO (30 days) |
|---|---|---|
| Availability | `1 - sum(rate(travel_requests_total{outcome="error"}[w])) / sum(rate(travel_requests_total[w]))`; `blocked` (guardrail), `paused` (waiting for approval) and `escalated` are not errors; 429/503 refusals never reach the counter | 99.5% (error budget 0.5% = about 3.6 h of full failure) |
| Latency | 95th percentile of `travel_request_seconds` | under 90 s (plans are LLM-bound) |
| Quality | Daily online canary score (`python -m evals.canary --full`) | 100% of structural checks; investigate any drop |

Alerting uses multi-window burn rates (`infra/observability/alert-rules.yaml`):

| Alert | Burn rate | Windows | Meaning | Action |
|---|---|---|---|---|
| TravelErrorBudgetFastBurn | 14.4x | 1 h and 5 min | 2% of the monthly budget gone in an hour | Page now |
| TravelErrorBudgetSlowBurn | 6x | 6 h and 30 min | 5% of budget gone in six hours | Page in working hours |

Provider outages (LLM, search) surface as `outcome="error"` and **are** counted, because the user still gets no plan. Use `travel_tool_calls_total{ok="false"}` to tell a provider outage from our own bug.
Review the numbers monthly; the targets are starting points chosen by the author, not measured commitments.
