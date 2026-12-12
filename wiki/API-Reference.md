# API Reference

Base URL: `http://127.0.0.1:8000` locally, or your Render URL.

## `GET /health`
```json
{"status": "ok", "message": "Travel Planning API is running", "mcp_servers": {"tavily": true, "aviationstack": false, "weather": true}}
```

## `POST /api/travel`
Start a plan. The graph runs until the human-approval pause.
```json
{"message": "Plan a 4 day trip to London for 2 people under $3000", "thread_id": null}
```
`message` is 1 to 1000 characters. Response (fields):
| Field | Meaning |
|---|---|
| `success` | `true` on success |
| `thread_id` | Use it to approve or request changes |
| `requires_approval` | `true` when the draft is waiting for a human |
| `answer` | Draft itinerary while waiting, final plan when complete |
| `approval_request` | Text shown to the reviewer |
| `selected_agents`, `supervisor_reasoning`, `trip_constraints` | Supervisor output |
| `flight_results`, `hotel_results`, `weather_results`, `budget_results`, `itinerary` | Agent outputs |
| `guardrail_allowed`, `guardrail_reason` | Guardrail decision |
| `revision_count`, `max_revisions` | Revision progress |
| `llm_calls` | LLM calls used so far |

## `POST /api/travel/approve`
Resume after review.
```json
{"thread_id": "user_...", "approved": false, "feedback": "Use cheaper hotels under $100 per night"}
```
- `approved: true`: finishes with the final plan (`requires_approval: false`).
- `approved: false`: **feedback is required**. The relevant agents re-run and a revised draft is returned with `requires_approval: true` and an incremented `revision_count`.

## `GET /api/metrics?hours=24`
Online evaluation summary. If `METRICS_TOKEN` is set, send header `X-Metrics-Token`. See [Evaluation](Evaluation).

## Errors
Failures return `{"success": false, "error": "..."}` with a user-safe message (rate limit, database interruption, or a short error text). The full traceback goes to the server log.
