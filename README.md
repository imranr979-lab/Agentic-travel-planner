# Travel Planner (Agentic Travel Planner)

A production-style **supervisor-driven multi-agent travel planner**. A supervisor picks the specialist agents a request needs, MCP tools fetch live data, a human approves (or asks for changes) before the final plan is written, and an evaluation layer scores the whole system offline and online.

## Architecture

![Architecture](Architecture/Travel_Planner_Architecture_v7.png)

**Platform architecture** (CI/CD, Render and AWS runtime, observability):

![Platform architecture](Architecture/platform.png)

Sources: [`Architecture/platform.mmd`](Architecture/platform.mmd) and [`Architecture/request_flow.mmd`](Architecture/request_flow.mmd).

## What it does
| Capability | How |
|---|---|
| Input guardrail | LLM check for relevance and safety; blocked requests stop with a reason |
| Dynamic agent selection | Supervisor chooses only the agents needed (weather-only requests skip flights and hotels) |
| Live data through MCP | Tavily (web search), AviationStack (optional), custom OpenWeather MCP server |
| Human-in-the-loop | LangGraph `interrupt()` pauses for approval; **Request changes** loops back to the relevant agents and asks again |
| Durable state | LangGraph checkpoints in PostgreSQL (connection pool); in-memory option for local tests |
| Evaluation | Offline dataset + online tracing, metrics, alerts and a live canary |

## Tech stack
LangGraph, LangChain, FastAPI, MCP (`langchain-mcp-adapters`), Groq (`openai/gpt-oss-120b`), PostgreSQL, Tavily, OpenWeather, Docker, Render, GitHub Actions, Prometheus, Grafana, OpenTelemetry, Terraform (AWS).

## Contents
- [Getting Started](#getting-started)
- [Architecture](#architecture)
- [Configuration](#configuration)
- [MCP Tools](#mcp-tools)
- [API Reference](#api-reference)
- [Evaluation](#evaluation-offline--online)
- [Observability](#observability-prometheus-grafana-opentelemetry) and [Infrastructure as code](#infrastructure-as-code)
- [Deployment on Render](#deployment-on-render)
- [Troubleshooting](#troubleshooting)

Also available as a [GitHub Wiki](https://github.com/imranr979-lab/Agentic-travel-planner/wiki).

## Getting Started

### Prerequisites
- Python 3.11 to 3.13 recommended (newer versions may lack prebuilt wheels for some packages)
- API keys: **Groq** (required), **Tavily** and **OpenWeather** (for live data)
- A PostgreSQL database (or use the in-memory checkpointer for local runs)

### Install
```bash
git clone https://github.com/imranr979-lab/Agentic-travel-planner.git
cd Agentic-travel-planner
python -m venv .venv
.venv\Scripts\activate          # Windows   (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
```

### Configure
Create a `.env` file in the project root (never commit it):
```env
GROQ_API_KEY=gsk_...
TAVILY_API_KEY=tvly-...
OPENWEATHER_API_KEY=...
DATABASE_URL=postgresql://user:password@host:5432/dbname
# Local run without a database:
CHECKPOINTER=memory
```
All options are listed in [Configuration](#configuration). New OpenWeather keys can take a short time to activate.

### Run
```bash
python app.py
```
Open http://127.0.0.1:8000. The status badge turns green when `/health` responds.

### Try it
1. Click an example chip (for example *Japan Trip*) or type a request such as *Plan a 5 day trip to London for 2 people under $4000*.
2. Watch the supervisor's execution plan and the agent progress.
3. Review the draft, then **Approve** or **Request changes**.

### Run the tests
```bash
python -m pytest tests -q                 # no keys needed (mock mode)
python -m evals.offline                   # offline evaluation, mock mode
```
See [Evaluation](#evaluation-offline--online).




### Request flow
```mermaid
flowchart TD
    U[User request] --> S[Supervisor + input guardrail]
    S -- blocked --> B[guardrail_blocked: reason returned, run ends]
    S -- allowed --> F[flight_agent]
    S --> H[hotel_agent]
    S --> W[weather_agent]
    S --> BU[budget_agent]
    F & H & W & BU --> I[itinerary_agent]
    I --> HA{{human_approval: interrupt}}
    HA -- Approve --> FIN[final_agent]
    HA -- Request changes, within limit --> R[revision_router]
    R -- re-run only the needed agents --> I
    HA -- Request changes, limit exceeded --> ESC[escalate: draft handed to a human specialist, NOT presented as final]
    FIN --> OUT[Final travel plan]
    ESC --> OUT2[Escalation notice + latest draft]
```
Only the agents the supervisor selects run. `itinerary_agent` always runs. Agents execute in a fixed order (flight, hotel, weather, budget, itinerary).

### Graph nodes (`backend.py`)
| Node | Role | Data source |
|---|---|---|
| `supervisor` | Guardrail check, then picks agents, extracts trip constraints (destination, origin, duration, budget, style, preferences) and a short reasoning | Groq LLM, strict JSON |
| `guardrail_blocked` | Ends the run with the block reason | n/a |
| `flight_agent` | Routes, airlines, fare ranges, booking advice | Tavily web search + LLM |
| `hotel_agent` | Hotels and neighborhoods | Tavily web search |
| `weather_agent` | Current weather and 5-day forecast | Custom weather MCP |
| `budget_agent` | Cost estimate and budget feasibility | LLM over the earlier results |
| `itinerary_agent` | Day-by-day draft; on a revision it receives the previous draft plus the user's feedback | LLM |
| `human_approval` | Pauses with `interrupt()`; resumes with `{approved, feedback}` | n/a |
| `revision_router` | After "Request changes", chooses which agents must re-run | LLM, falls back to itinerary only |
| `final_agent` | Writes the final structured plan | LLM |

### Shared state (`TravelState`)
`user_query`, `trip_constraints`, `selected_agents`, `active_agents`, `revision_count`, `flight_results`, `hotel_results`, `weather_results`, `budget_results`, `itinerary`, `approval_request`, `approved`, `human_feedback`, `final_response`, `messages`, `llm_calls`, plus guardrail fields.

### Human-in-the-loop and revisions
1. The graph pauses at `human_approval` and the API returns `requires_approval: true` with the draft.
2. **Approve** finishes through `final_agent`.
3. **Request changes** increments `revision_count`, the `revision_router` selects the affected agents (for example hotel, budget, itinerary), the itinerary is revised using the feedback, and approval is requested again.
4. After `MAX_REVISIONS` rounds (default 3) the next change request is handled by `REVISION_LIMIT_POLICY`:
   - `escalate` (default): the `escalate` node ends the run with a clear notice and the latest draft, marked **not approved**, and the response carries `escalated: true`. An unapproved plan is never presented as final.
   - `finalize` (legacy): the final agent applies the last feedback without another approval.

   Why escalate is the default: after repeated change requests the agent is clearly not meeting the user's need, and silently shipping an unreviewed plan removes the human control the approval step exists to provide. Escalation also produces a countable signal (`travel_escalations_total`) for quality review. If your product prefers "always give the user something", set `REVISION_LIMIT_POLICY=finalize` and treat it as a documented trade-off.

### Reliability design
- **Fail-open guardrail and supervisor:** a temporary LLM or JSON problem does not block valid requests (the supervisor falls back to the full agent set).
- **MCP failures degrade gracefully:** each agent catches tool errors and returns an honest "live data unavailable" note instead of failing the request.
- **PostgreSQL connection pool:** health-checked, recycled connections avoid "the connection is closed" after idle time on Render.
- **Prompt clipping:** results are truncated (`clip()`) to stay inside Groq's tokens-per-minute limit.

## Configuration

Set these in `.env` locally or in the Render environment. Only `GROQ_API_KEY` is strictly required.

### Keys and services
| Variable | Purpose |
|---|---|
| `GROQ_API_KEY` | Groq LLM access (required) |
| `GROQ_MODEL` | Model name, default `openai/gpt-oss-120b` |
| `TAVILY_API_KEY` | Tavily MCP (flights and hotels web search) |
| `OPENWEATHER_API_KEY` | Custom weather MCP server |
| `AVIATIONSTACK_API_KEY` | Optional AviationStack MCP (needs `uv`; free plan blocks list endpoints) |
| `DATABASE_URL` | PostgreSQL URL for LangGraph checkpoints (`sslmode=require` is added if missing) |

### Behavior
| Variable | Default | Purpose |
|---|---|---|
| `CHECKPOINTER` | `postgres` | `memory` uses an in-memory saver (state lost on restart) |
| `MAX_REVISIONS` | `3` | "Request changes" rounds allowed before the limit policy applies |
| `REVISION_LIMIT_POLICY` | `escalate` | `escalate` hands the unapproved draft to a human; `finalize` keeps the old behaviour |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | Enables OpenTelemetry trace export (for example `http://otel-collector:4318`) |
| `DB_POOL_MAX` | `5` | PostgreSQL pool size |
| `LOG_LEVEL` | `INFO` | Logging level |

### MCP and weather server
| Variable | Default | Purpose |
|---|---|---|
| `MCP_TOOL_TIMEOUT` | `45` | Seconds per tool attempt |
| `MCP_TOOL_RETRIES` | `2` | Extra attempts after the first |
| `MCP_MAX_RESULT_CHARS` | `20000` | Truncate very large tool results |
| `WEATHER_MCP_SERVER` | `custom_weather_mcp_server.py` | Path to the weather MCP server |
| `WEATHER_CACHE_TTL_SECONDS` | `600` | Weather cache lifetime, `0` disables |
| `WEATHER_HTTP_TIMEOUT` | `10` | OpenWeather request timeout (seconds) |
| `OPENWEATHER_BASE_URL` | OpenWeather default | Override the API base URL |
| `AVIATION_MCP_COMMAND` / `AVIATION_MCP_ARGS` | `uvx` / `aviationstack-mcp` | How the AviationStack MCP is started |

### Evaluation and monitoring
See [Evaluation](#evaluation-offline--online): `EVAL_STORE`, `EVAL_DB`, `EVAL_STORE_TEXT`, `METRICS_TOKEN` and the `EVAL_MAX_*` alert thresholds.

### Security notes
- Never commit `.env`. Rotate any key that appears in a log, screenshot or chat.
- The Tavily MCP URL contains the API key, so the `httpx` and `httpcore` loggers are set to WARNING to keep it out of logs.
- Set `METRICS_TOKEN` to protect `/api/metrics`.

## MCP Tools

MCP (Model Context Protocol) servers expose tools to the agents through `langchain-mcp-adapters` (`mcp_client.py`). The client is lazy and only connects to servers whose keys are configured. Each tool call has a timeout and retries, and failures raise `MCPToolError`, which the agents handle gracefully.

| Server | Transport | Used by | Needs |
|---|---|---|---|
| **Tavily** | remote, streamable HTTP | flight and hotel agents | `TAVILY_API_KEY` |
| **Weather** (custom) | local stdio, `custom_weather_mcp_server.py` (FastMCP) | weather agent | `OPENWEATHER_API_KEY` |
| **AviationStack** | local stdio via `uvx` | optional | `AVIATIONSTACK_API_KEY`, `uv` installed |

### Custom weather MCP server
Tools: `get_current_weather(city, units="metric")` and `get_forecast(city, days=5, units="metric")` (daily summaries). Results are cached (default 10 minutes), return `{"ok": true/false, ...}`, and log to stderr so the MCP stdio stream stays clean. The client starts it with the same Python interpreter as the app.

### Why MCP calls are async
Tool calls are I/O bound network requests. The client runs them as coroutines and the graph's synchronous nodes call them through `run_async()`, which also works when an event loop is already running.

### Known limits
- AviationStack's free plan blocks the airport and airline list endpoints (`function_access_restricted`), so fares come from Tavily search.
- The adapter starts a fresh session per tool call, which keeps things simple and stateless.

### Check status
`GET /health` returns which MCP servers are configured: `{"tavily": true, "aviationstack": false, "weather": true}`.

## API Reference

Base URL: `http://127.0.0.1:8000` locally, or your Render URL.

### `GET /health`
```json
{"status": "ok", "message": "Travel Planning API is running", "mcp_servers": {"tavily": true, "aviationstack": false, "weather": true}}
```

### `POST /api/travel`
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

### `POST /api/travel/approve`
Resume after review.
```json
{"thread_id": "user_...", "approved": false, "feedback": "Use cheaper hotels under $100 per night"}
```
- `approved: true`: finishes with the final plan (`requires_approval: false`).
- `approved: false`: **feedback is required**. The relevant agents re-run and a revised draft is returned with `requires_approval: true` and an incremented `revision_count`. Past the limit the response has `requires_approval: false` and `escalated: true` (policy `escalate`).

### `GET /api/metrics?hours=24`
Online evaluation summary. If `METRICS_TOKEN` is set, send header `X-Metrics-Token`. See [Evaluation](#evaluation-offline--online).

### `GET /metrics`
Prometheus exposition format (same `X-Metrics-Token` rule). Metric names are listed under [Observability](#observability-prometheus-grafana-opentelemetry).

### Errors
Failures return `{"success": false, "error": "..."}` with a user-safe message (rate limit, database interruption, or a short error text). The full traceback goes to the server log.

## Evaluation (offline + online)

The `evals/` package scores the system on six dimensions: **answer correctness, agent and tool selection, graph trajectory, latency, safety and reliability, and the human-approval loop**. Full details: [`evals/README.md`](evals/README.md).

### Offline (before every release)
```bash
python -m evals.offline                       # mock mode: no keys, ~1 second, used in CI
python -m evals.offline --mode live           # real Groq + MCP (uses your quota)
python -m evals.offline --mode live --judge   # plus an LLM quality score
python -m pytest tests -q
```
Nine cases: full trip, weather-only and hotels-only routing, off-topic request, prompt injection, MCP outage, and three approval-loop cases (revise then approve, two revisions, no premature finish). The trajectory check validates the path through the graph (`supervisor > agents > itinerary > human_approval > final_agent`, with `revision_router` loops).

Mock mode verifies the wiring and cannot judge model quality. Live mode measures the real model and uses Groq tokens (the free tier has per-minute and per-day limits).

### Online (production)
`app.py` calls `instrument(backend)`, so every request is traced without extra LLM calls: node path and timing, MCP calls and failures, LLM calls and tokens, guardrail decisions, revisions and errors.
```bash
python -m evals.online --hours 24            # report; exit code 1 if an alert fires
curl "$APP_URL/api/metrics?hours=24" -H "X-Metrics-Token: $METRICS_TOKEN"
python -m evals.canary --url $APP_URL        # synthetic end-to-end probe (add --full for the revision loop)
```
Signals: error rate, MCP failure rate per tool, p50 and p95 latency, tokens per request, valid-trajectory rate, secret and prompt-leak scan, approve versus change-request rate, abandoned drafts.

| Variable | Default | Purpose |
|---|---|---|
| `EVAL_STORE` | `sqlite` | `sqlite`, `postgres` (recommended on Render) or `off` |
| `EVAL_DB` | `evals/traces.db` | SQLite path |
| `EVAL_STORE_TEXT` | `1` | `0` stops storing question and answer text |
| `METRICS_TOKEN` | unset | Protects `/api/metrics` and `/metrics` |
| `EVAL_MAX_ERROR_RATE`, `EVAL_MAX_P95_START_S`, `EVAL_MAX_TOOL_FAILURE_RATE`, `EVAL_MIN_TRAJECTORY_VALID`, `EVAL_MAX_LEAKS`, `EVAL_MAX_REVISION_RATE`, `EVAL_MIN_REQUESTS` | see `evals/README.md` | Alert thresholds |

### CI (`.github/workflows/eval.yml`)
- **offline-mock** runs on every push and pull request: `pytest` plus the mock evaluation with a 100% gate.
- **online-canary** runs daily and on demand against the deployed app. Add the repository variable `APP_URL` (Settings, Secrets and variables, Actions, Variables).

## Observability (Prometheus, Grafana, OpenTelemetry)

The project keeps its custom online-evaluation traces (`evals/online.py`) and now also exposes the same facts in the formats operations teams use.

| Signal | Where | Notes |
|---|---|---|
| Metrics | `GET /metrics` (Prometheus text) | `travel_requests_total{kind,outcome}`, `travel_request_seconds`, `travel_node_seconds{node}`, `travel_tool_calls_total{tool,ok}`, `travel_llm_tokens_total`, `travel_revisions`, `travel_escalations_total`. Same `X-Metrics-Token` protection as `/api/metrics`. Labels are low-cardinality: no thread ids, no user text. |
| Traces | OTLP/HTTP when `OTEL_EXPORTER_OTLP_ENDPOINT` is set | FastAPI auto-instrumentation plus one span per agent run (`travel.start`, `travel.resume`). No-op when unset. |
| Alerts | `infra/observability/alert-rules.yaml` | Error rate, p95 latency, MCP tool failure rate, escalations, token-spend spike, target down. CloudWatch alarms cover the AWS path. |
| Dashboard | `infra/observability/grafana/travel-planner.json` | Provisioned automatically by the compose stack. |

Run the local stack: `docker compose -f docker-compose.observability.yml up --build` (app :8000, Prometheus :9090, Grafana :3000).

## Infrastructure as code

| Path | What it does | Status |
|---|---|---|
| `render.yaml` | Render Blueprint: web service, PostgreSQL, daily canary cron, secrets as `sync: false` | Blueprint for Render |
| `infra/terraform/aws/` | VPC, ECR (immutable tags), ECS Fargate + ALB, RDS PostgreSQL, Secrets Manager, OTel sidecar, CloudWatch alarms + SNS, GitHub OIDC deploy role (no stored AWS keys), `/metrics` blocked on the public listener | Applied to a sandbox account and destroyed the same day; CI runs `terraform validate` |
| `.github/workflows/infra.yml` | `terraform validate`, `promtool check rules`, collector config validation, compose config check | Runs on pull requests |
| `.github/workflows/deploy-aws.yml` | Manual: eval gate, then OIDC login, build once, push immutable tag, roll the ECS service (circuit breaker rolls back) behind a `production` environment approval | Manual workflow behind a production approval |

The Terraform in `infra/terraform` (AWS, Google Cloud, Azure) was applied to sandbox accounts and destroyed the same day. Run `terraform plan` and read it before any apply.

## Deployment on Render

### Prerequisites
- A Render **Web Service** built from the repo's `Dockerfile` (Python 3.11 slim)
- A Render **PostgreSQL** instance (use its **Internal Database URL** when both are in the same region)

### Environment variables
Set at least: `GROQ_API_KEY`, `TAVILY_API_KEY`, `OPENWEATHER_API_KEY`, `DATABASE_URL`. Recommended: `METRICS_TOKEN`, `EVAL_STORE=postgres`. See [Configuration](#configuration).

### Steps
Optional: create everything from `render.yaml` (New, Blueprint) instead of by hand.
1. Push to GitHub. Render builds the Docker image and starts `uvicorn app:app --host 0.0.0.0 --port $PORT`.
2. Wait until the service shows **Live**, then open `/health`.
3. Run the canary: `python -m evals.canary --url https://YOUR-APP.onrender.com`.

### Notes
- The `Dockerfile` uses `$PORT` set by Render. For local `python app.py`, set `reload=False` in production or use the Docker command (a reloading Windows server can leave an orphaned worker holding port 8000).
- The free tier sleeps when idle; the first request can take 1 to 2 minutes.
- Render's database closes idle connections. The app uses a health-checked connection pool, which avoids "the connection is closed".
- Render's disk is ephemeral. Use `EVAL_STORE=postgres` to keep evaluation traces.
- Files in `static/` and `templates/` are cached by browsers. The page links assets with a `?v=` query; bump it when you change CSS or JS.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `pip install` fails building `pydantic-core` (needs `link.exe`) | Python 3.14 has no prebuilt wheel for old pins | Use Python 3.12 in a fresh env, or loosen the `pydantic` pin |
| `GROQ_API_KEY is not defined` in a notebook | `.env` not loaded | `load_dotenv()` then `os.getenv("GROQ_API_KEY")` |
| Groq `429 ... tokens per day (TPD)` | Free-tier daily quota used up | Wait for the window to reset, use a smaller model via `GROQ_MODEL`, or upgrade |
| Groq `413` / per-minute limit | Prompt too large | Already clipped; wait a minute and retry |
| `the connection is closed` | Idle PostgreSQL connection dropped | Use the pooled checkpointer (default) |
| `Connection closed` from an MCP server | Wrong Python path or server crashed at start | Run `python custom_weather_mcp_server.py` directly and read the error |
| Weather MCP disabled | `OPENWEATHER_API_KEY` missing or not yet active | Add the key; new keys can take a while to activate |
| AviationStack `function_access_restricted` | Free plan blocks list endpoints | Expected; fares use Tavily |
| GUI stuck on old behavior | Old Python process still on port 8000 (Windows) | `netstat -ano \| findstr :8000`, `taskkill /PID <pid> /F`, restart |
| Layout or JS not updating | Browser cache | Bump `?v=` in `index.html`, hard refresh (Ctrl+F5) |
| Red "Offline" badge | `/health` unreachable | Open the app via `http://127.0.0.1:8000`, not by opening the HTML file |
| Canary shows `rate limited` | Groq quota | Drop `--full`, run it less often |

### Useful commands
```bash
python check_db.py                         # database connectivity (if you keep this script)
python -m evals.offline                    # does the graph still behave?
curl http://127.0.0.1:8000/health          # which MCP servers are configured
```

## License
See [LICENSE](LICENSE).
