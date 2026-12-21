# Design Decisions for the Multi-Agent System

Each decision lists the choice, the alternatives considered and the reason. They are written as short architecture decision records.

## D1. A supervisor selects specialists, instead of a fixed pipeline
- **Choice:** a supervisor node reads the request, extracts trip constraints (destination, origin, duration, budget, style, preferences) and selects which of Flight, Hotel, Weather and Budget agents run. The Itinerary agent always runs.
- **Alternatives:** one large prompt; a fixed sequence of every agent.
- **Why:** a weather-only question should not pay for flight and hotel searches. Selective routing lowers latency and token cost, and the routing decision is itself testable (agent and tool selection is an evaluation metric). If the supervisor cannot parse its own output it falls back to the full agent set, so a model hiccup never blocks a valid request.

## D2. Narrow specialist agents with per-agent tool allow-lists
- **Choice:** each agent sees only its tools (the flight, hotel and weather agents have separate allow-lists). Tool output is sanitised before the model reads it.
- **Why:** least privilege applies to agents too. A prompt-injected web page returned by one tool cannot reach tools that agent was never given. `TOOL_POLICY=enforce` is the default; `audit` logs only.

## D3. LangGraph for orchestration and state
- **Choice:** an explicit graph (`supervisor`, agents, `itinerary_agent`, `human_approval`, `revision_router`, `final_agent`) with typed shared state (`TravelState`).
- **Alternatives:** a free-form agent loop.
- **Why:** an explicit graph makes the path auditable and testable (the trajectory check validates `supervisor > agents > itinerary > human_approval > final_agent`), and it supports durable pauses, which human approval needs.

## D4. MCP for tools
- **Choice:** live data arrives through Model Context Protocol servers: Tavily (web search), a custom OpenWeather MCP server, and optional AviationStack.
- **Why:** tools are replaceable without touching agent logic, and a tool outage is handled in one place. Each agent catches tool errors and reports "live data unavailable" honestly instead of failing the request.

## D5. Durable state in PostgreSQL
- **Choice:** LangGraph checkpoints in PostgreSQL through a health-checked connection pool; in-memory option for local tests.
- **Why:** compute stays stateless. Any replica can resume an approval after a deploy, restart or scale event, and no sticky sessions are needed. This is what lets the same design run on Fargate, GKE and AKS.

## D6. Human approval is a graph primitive, not a UI feature
- **Choice:** `interrupt()` pauses the graph and the API returns `requires_approval: true` with the draft. See [Human-in-the-Loop](Human-in-the-Loop).
- **Why:** the control holds for every client (UI, API, scripts), survives restarts and is covered by evaluation cases.

## D7. Escalate rather than ship an unreviewed plan
- **Choice:** after `MAX_REVISIONS` (3) change requests, `REVISION_LIMIT_POLICY=escalate` ends the run with the latest draft marked not approved and `escalated: true`.
- **Why:** repeated change requests mean the agents are not meeting the need. Shipping output nobody approved would defeat the gate. Escalations are a countable quality signal.

## D8. Layered guardrails behind one provider interface
- **Choice:** local deterministic rules always run first; an optional cloud-native service (Amazon Bedrock Guardrails, Azure AI Content Safety or Google Cloud Model Armor) runs second; a topical LLM guardrail checks relevance. See [Guardrails](Guardrails).
- **Why:** local rules are free, instant and still work if a cloud service is down. Cloud services add managed, regularly updated classifiers and a compliance story. One interface (`GUARDRAIL_PROVIDER=local,<cloud>`) keeps the application identical across clouds.

## D9. Fail-open by default, fail-closed by configuration
- **Choice:** `GUARDRAIL_FAIL_MODE` defaults to open, with a 3 second per-call timeout (`GUARDRAIL_TIMEOUT_S`).
- **Why:** a trip planner prefers availability when a cloud classifier is unreachable, because local rules still run. Regulated workloads set `closed`. Every provider call is counted (`travel_guardrail_provider_calls_total{provider,direction,result}`), and a rising `result="error"` rate is alertable.

## D10. Bounded admission instead of unbounded scale
- **Choice:** a per-client rate limit (429) and a concurrency cap per instance (503 with `Retry-After`).
- **Why:** a plan takes 20 to 90 seconds and several model calls. Refusing early keeps cost and latency predictable; the WAF rate rule is the global backstop.

## D11. One observability contract on every cloud
- **Choice:** `/health` (liveness, never touches the database), `/ready` (readiness, checks dependencies), token-protected `/metrics` in Prometheus format, OpenTelemetry traces through a collector sidecar.
- **Why:** each cloud ingests the same signals into its own managed Prometheus, tracing and logging services, and the same alert rules apply everywhere. See [Observability](Observability).

## D12. Infrastructure as code with a cloud-native identity model
- **Choice:** Terraform per cloud; Kustomize overlays for Kubernetes targets; workload identity for pods and tasks; OIDC federation for CI.
- **Why:** no long-lived keys in code, images or pipelines, and each environment can be created and destroyed on demand.

## D13. Evaluate before release and after
- **Choice:** nine offline scenarios across six metrics gate every merge; online traces, alerts and a daily canary watch production. See [Evaluation](Evaluation).
- **Why:** mock mode proves the wiring in about a second without keys; live mode measures the real model; production signals catch drift.
