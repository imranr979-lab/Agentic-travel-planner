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
