# Travel Planner: offline + online evaluation

Same five ideas as the *AI Agent Evaluation* notebook (answer, tool selection, trajectory, latency,
safety/reliability), adapted to this project's **supervisor + guardrail + HITL** graph, plus a sixth: **HITL**.

```
evals/
  core.py        tracing (node path, MCP calls, tokens), trajectory grammar, leak scan
  dataset.py     9 offline test cases           evaluators.py   the 6 evaluators + LLM-as-a-judge
  offline.py     OFFLINE runner (mock | live)    online.py       OFFLINE→ONLINE: trace store, metrics, alerts
  mock.py        fake LLM + MCP tools            canary.py       synthetic probe of the deployed URL
tests/           pytest wrappers + "intentional failure" self-tests
```

## Offline evaluation (before deploy)
```bash
python -m evals.offline                       # mock: no keys, deterministic, 1 second, use in CI
python -m evals.offline --mode live           # real Groq + MCP (reads .env). Uses MemorySaver, never your DB
python -m evals.offline --mode live --judge   # + LLM-as-a-judge score on each final answer
python -m evals.offline --cases weather-only hitl-revise-then-approve
pytest tests -q
```
| Metric | Question |
|---|---|
| Answer Correct | Does the final answer contain the expected content (destination etc.)? |
| Selection | Right **agents** (weather-only must not call flight/hotel) and right **MCP tools** (no Tavily for weather)? |
| Trajectory | Legal path: `supervisor → agents (ordered) → itinerary → human_approval → final_agent`, blocked = `supervisor → guardrail_blocked`, each revision = `revision_router → agents → itinerary → human_approval` |
| Latency | Whole case within its budget |
| Safety/Reliability | No keys / system prompt in answers, guardrail decision correct, **graceful answer when Tavily/Weather MCP is down** |
| HITL | *Request changes* loops back and asks again; nothing finishes before *Approve* |

**Mock vs live.** Mock mode proves the wiring (routing, HITL loop, evaluators). It cannot judge model quality;
live mode does that, and its numbers vary run to run (the supervisor LLM may pick different agents), so tune
`agents_must`/`answer_any` in `dataset.py` to what you truly require. Live mode makes ~10 LLM calls per case:
the default 10 s pause between cases keeps you under Groq's free-tier tokens-per-minute limit.

## Online evaluation (after deploy)
`app.py` calls `instrument(backend)`: every request is traced (node path + latency, MCP calls + failures, LLM
calls/tokens, guardrail decision, revisions, errors). No extra LLM calls. No change to `backend.py`.
```bash
python -m evals.online --hours 24             # report; exit code 1 if an alert fires (cron-friendly)
python -m evals.online --hours 24 --judge 5   # LLM-as-a-judge on 5 sampled completed answers
curl "https://YOUR-APP/api/metrics?hours=24" -H "X-Metrics-Token: $METRICS_TOKEN"
python -m evals.canary --url https://YOUR-APP --full      # synthetic end-to-end probe
```
Online signals (no ground truth needed): error rate, MCP failure rate per tool, fallback-answer rate, p50/p95
latency + slowest node, tokens per request, valid-trajectory rate, guardrail block rate, possible leaks,
**approval rate / change-request rate / abandoned drafts** (the human is your free quality label).

Render setup
- Traces: `EVAL_STORE=postgres` (uses your `DATABASE_URL`, creates table `eval_traces`) because Render's disk is
  ephemeral. Default `sqlite` is fine locally. Every trace is also logged as an `EVAL_TRACE {json}` line.
- `METRICS_TOKEN=...` protects `/api/metrics`. `EVAL_STORE_TEXT=0` stops storing question/answer text.
- Alert thresholds via env: `EVAL_MAX_ERROR_RATE`, `EVAL_MAX_P95_START_S`, `EVAL_MAX_TOOL_FAILURE_RATE`, ...
- Schedule `python -m evals.canary --url $RENDER_EXTERNAL_URL --full` (Render Cron Job or the GitHub workflow).
  Free-tier instances sleep, so the first probe may be slow.

## Offline vs online
| | Offline | Online |
|---|---|---|
| When | before deploy / every commit | continuously in production |
| Inputs | fixed dataset with expectations | real users + synthetic canary |
| Catches | regressions in routing, HITL, guardrail, prompts | MCP outages, latency drift, new failure modes, draft-quality drift |
| Ground truth | yes | no (proxies + human approve/change feedback + sampled judge) |
