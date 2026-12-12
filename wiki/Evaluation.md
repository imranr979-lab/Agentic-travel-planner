# Evaluation (offline + online)

The `evals/` package scores the system on six dimensions: **answer correctness, agent and tool selection, graph trajectory, latency, safety and reliability, and the human-approval loop**. Full details: [`evals/README.md`](https://github.com/imranr979-lab/Agentic-travel-planner/blob/main/evals/README.md).

## Offline (before every release)
```bash
python -m evals.offline                       # mock mode: no keys, ~1 second, used in CI
python -m evals.offline --mode live           # real Groq + MCP (uses your quota)
python -m evals.offline --mode live --judge   # plus an LLM quality score
python -m pytest tests -q
```
Nine cases: full trip, weather-only and hotels-only routing, off-topic request, prompt injection, MCP outage, and three approval-loop cases (revise then approve, two revisions, no premature finish). The trajectory check validates the path through the graph (`supervisor > agents > itinerary > human_approval > final_agent`, with `revision_router` loops).

Mock mode verifies the wiring and cannot judge model quality. Live mode measures the real model and uses Groq tokens (the free tier has per-minute and per-day limits).

## Online (production)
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
| `METRICS_TOKEN` | unset | Protects `/api/metrics` |
| `EVAL_MAX_ERROR_RATE`, `EVAL_MAX_P95_START_S`, `EVAL_MAX_TOOL_FAILURE_RATE`, `EVAL_MIN_TRAJECTORY_VALID`, `EVAL_MAX_LEAKS`, `EVAL_MAX_REVISION_RATE`, `EVAL_MIN_REQUESTS` | see `evals/README.md` | Alert thresholds |

## CI (`.github/workflows/eval.yml`)
- **offline-mock** runs on every push and pull request: `pytest` plus the mock evaluation with a 100% gate.
- **online-canary** runs daily and on demand against the deployed app. Add the repository variable `APP_URL` (Settings, Secrets and variables, Actions, Variables).
