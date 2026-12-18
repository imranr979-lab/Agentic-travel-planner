# Observability

The project keeps its custom online-evaluation traces (`evals/online.py`) and now also exposes the same facts in the formats operations teams use.

| Signal | Where | Notes |
|---|---|---|
| Metrics | `GET /metrics` (Prometheus text) | `travel_requests_total{kind,outcome}`, `travel_request_seconds`, `travel_node_seconds{node}`, `travel_tool_calls_total{tool,ok}`, `travel_llm_tokens_total`, `travel_revisions`, `travel_escalations_total`. Same `X-Metrics-Token` protection as `/api/metrics`. Labels are low-cardinality: no thread ids, no user text. |
| Traces | OTLP/HTTP when `OTEL_EXPORTER_OTLP_ENDPOINT` is set | FastAPI auto-instrumentation plus one span per agent run (`travel.start`, `travel.resume`). No-op when unset. |
| Alerts | `infra/observability/alert-rules.yaml` | Error rate, p95 latency, MCP tool failure rate, escalations, token-spend spike, target down. CloudWatch alarms cover the AWS path. |
| Dashboard | `infra/observability/grafana/travel-planner.json` | Provisioned automatically by the compose stack. |

Run the local stack: `docker compose -f docker-compose.observability.yml up --build` (app :8000, Prometheus :9090, Grafana :3000).


## Runbook
| Alert | First checks |
|---|---|
| TravelErrorRateHigh | `/api/metrics` alerts, Groq rate limits (429), recent deploy; roll back if correlated |
| TravelLatencyP95High | `travel_node_seconds` by node (usually flight/hotel web search or LLM), provider status |
| ToolFailureRateHigh | Which tool label is failing; MCP server logs; API key activation |
| EscalationsRising | Read the feedback of escalated threads; adjust agent prompts or MAX_REVISIONS |
| TokenSpendSpike | Retry loops, prompt growth, a single heavy user |


## Observability on each platform
Same app signals everywhere (Prometheus `/metrics`, OTLP traces, JSON logs with `request_id`/`trace_id`, one shared `alert-rules.yaml`); only the backend changes.

| Platform | Metrics and alerts | Traces | Logs | Dashboards | Commands |
|---|---|---|---|---|---|
| Local | Prometheus + rules | collector (debug) | stdout | Grafana | compose, above |
| Render | private Prometheus + rules | optional OTLP backend | Render logs | Grafana service | [Render](Deployment-on-Render) |
| AWS | Amazon Managed Prometheus (rules file), CloudWatch alarms | X-Ray | CloudWatch Logs + log metrics | CloudWatch dashboard, optional Managed Grafana | [AWS](Deployment-on-AWS) |
| GCP | Managed Prometheus, Monitoring alert policies | Cloud Trace | Cloud Logging | Cloud Monitoring dashboard | [GCP](Deployment-on-GCP) |
| Azure | Managed Prometheus, rule group, KQL alert | Application Insights | Log Analytics | Managed Grafana | [Azure](Deployment-on-Azure) |

Added metrics: `travel_llm_cost_usd_total`, `travel_guardrail_events_total`, `travel_tool_denied_total`, `travel_rate_limited_total`, `travel_load_shed_total`, `travel_inflight_runs`. Added alerts: SLO burn rate (14.4x and 6x) and saturation/security groups. Runbook anchors: `docs/RUNBOOK.md`.
Status: only the local stack and the earlier AWS sandbox run were verified by running them; the other platform integrations are written and statically checked.
