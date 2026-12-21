# Business Requirements

## The problem
Travel planning combines several kinds of work: finding flights and hotels, checking weather, estimating a budget and assembling a day-by-day itinerary. A single prompt to a single model produces plans that sound confident but cannot be traced, reviewed or trusted with a customer's money and time. The business needs an assistant that is **useful, controllable and auditable**.

## Business goals
| # | Goal | What it means in practice |
|---|---|---|
| G1 | Useful plans from live data | Flights, hotels and weather come from real tools through MCP, not from model memory |
| G2 | Customer stays in control | No plan is final until a person approves it; changes are one click away |
| G3 | Safe by construction | Unsafe, off-topic or manipulative requests are stopped before any agent runs; responses are screened before the user sees them |
| G4 | Cost and load under control | Bounded admission (rate limit, concurrency cap) so spend and latency stay predictable |
| G5 | Quality is measured, not assumed | Every release passes an offline evaluation; production is watched online |
| G6 | Cloud choice is a business decision | The same application and guardrail interface run on AWS, Google Cloud and Azure |
| G7 | Operable by a normal on-call team | Health checks, metrics, traces, alerts and a runbook on every platform |

## Functional requirements
- Accept a free-text trip request through a browser UI or REST API.
- Select only the specialist agents the request needs (a weather-only question skips flights and hotels).
- Return a draft itinerary and pause for **Approve** or **Request changes**.
- On changes, re-run only the affected agents and ask again; after three rounds, hand the draft to a human specialist.
- Resume any pending approval from any instance after a restart or scale event.

## Non-functional requirements
| Area | Requirement | How it is met |
|---|---|---|
| Safety | Block injection, harmful content and secret leakage | Local rules, topical LLM guardrail, cloud-native guardrail service, output redaction |
| Reliability | Degrade by refusing, not by failing | Per-client rate limit (429), concurrency cap (503 + `Retry-After`), graceful shutdown |
| Availability | Rolling deploys without losing capacity | ECS minimum healthy 100% with circuit breaker; Kubernetes HPA and PodDisruptionBudget |
| Observability | Answer "is it healthy and is it good" in minutes | `/health`, `/ready`, token-protected `/metrics`, OpenTelemetry traces, SLO burn-rate alerts |
| Security | No standing credentials | Workload identity on every cloud, OIDC for CI, secrets outside git and images |
| Portability | One codebase, three clouds | Terraform per cloud, Kustomize overlays, one guardrail provider interface |
| Quality | Regression-proof releases | CI gate on 9 offline scenarios and 113 tests, daily online canary |

## Success measures
| Measure | Signal |
|---|---|
| Plan acceptance | Approve versus request-changes rate; escalations (`travel_escalations_total`) |
| Safety | Guardrail decisions by provider and result (`travel_guardrail_provider_calls_total`) |
| Speed | p50 and p95 plan latency; per-node timing |
| Cost | Tokens and estimated USD per request (`travel_llm_cost_usd_total`) |
| Reliability | Error ratio, tool failure rate, valid-trajectory rate |

Design responses to these requirements: [Design Decisions](Design-Decisions).
