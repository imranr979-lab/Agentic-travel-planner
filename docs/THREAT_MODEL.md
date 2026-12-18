# Threat model: Travel Planner

Scope: the FastAPI service, its LangGraph agents, MCP tools (Tavily, AviationStack, OpenWeather), Postgres, and the deployment platforms.
Method: STRIDE per trust boundary, then OWASP Top 10 for LLM Applications. This is a design review by the author, not an independent assessment.

## Assets
| Asset | Why it matters |
|---|---|
| Provider API keys (Groq, Tavily, OpenWeather, AviationStack) | Spend and abuse if stolen |
| `METRICS_TOKEN`, `API_KEYS` hashes | Access to operational data and the API |
| LangGraph checkpoints, eval traces (Postgres) | Contain user trip requests (can include names, dates, destinations) |
| Availability of the planner | Public demo and portfolio; also the unit of cost (each plan = several LLM calls) |

## Trust boundaries
1. Internet -> edge (WAF / ALB / ingress / Render): untrusted callers.
2. Edge -> app: `X-Forwarded-For` trusted only for `TRUSTED_PROXY_HOPS` hops.
3. App -> LLM: user text and tool output are **data**, never instructions.
4. App -> MCP tools: each agent may call only its allow-listed tools.
5. App -> Postgres, app -> secrets store.

## STRIDE
| Threat | Example | Control (where) |
|---|---|---|
| Spoofing | Caller pretends to be another user | `AUTH_MODE=apikey/oidc`, roles viewer < planner < admin (`auth.py`); SSO at the edge for browsers |
| Tampering | Edited request body or thread id | Pydantic schema, length caps, `MAX_BODY_BYTES`; approval endpoint needs the thread id issued by the server |
| Repudiation | "I never approved that plan" | Content-free audit log: event, route, status, principal, request id, trace id (`security.audit`) |
| Information disclosure | Key printed in a response; verbose errors | `redact_secrets` on every response, names-only `/ready` problems, `/docs` off in production, error messages mapped by `_friendly` |
| Denial of service | Flood of plan requests (each costs LLM money) | WAF rate rule, per-client token bucket (429), bounded concurrency (503 + Retry-After), body cap, autoscaling with a ceiling |
| Elevation of privilege | Prompt injection makes an agent call a tool it should not | Per-agent tool allow-list in code (`TOOL_POLICY=enforce`), deny events counted and alerted |

## OWASP Top 10 for LLM applications
| Risk | Status | Control / gap |
|---|---|---|
| LLM01 Prompt injection (direct) | Mitigated | Deterministic input screen before any LLM call, then an LLM guardrail; system prompts hardened |
| LLM01 Prompt injection (indirect, via web/tool results) | Mitigated, not eliminated | `sanitize_tool_output` strips instruction-like text and marks content as untrusted; tools are read-only so the blast radius is wrong advice, not data loss |
| LLM02 Sensitive information disclosure | Mitigated | Secret redaction on output; planner receives no PII beyond the trip text; logs are content-free |
| LLM03 Supply chain | Partly | `pip-audit`, Trivy image + IaC scan, SBOM in `security.yml`; dependencies are not hash-pinned (gap) |
| LLM04 Data and model poisoning | Low | No fine-tuning or user-writable RAG corpus in this project |
| LLM05 Improper output handling | Mitigated | UI renders text, not HTML; CSP `default-src 'self'` |
| LLM06 Excessive agency | Mitigated | Tools are read-only; the plan is advisory; human approve/revise gate before the plan is finalised |
| LLM07 System prompt leakage | Accepted | Prompts contain no secrets |
| LLM08 Vector and embedding weaknesses | N/A | No vector store here (the healthcare/finance/telecom designs add one and a separate threat model) |
| LLM09 Misinformation | Partly | Offline and online evals check grounding and structure; flight/hotel data comes from tools, prices are marked estimates |
| LLM10 Unbounded consumption | Mitigated | Rate limit, concurrency cap, `MAX_REVISIONS`, token/cost metrics and `TravelCostSpike` alert |

## Residual risks and gaps (be honest in a customer security review)
- Rate limiting is per instance; with N tasks the effective limit is N x `RATE_LIMIT_PER_MIN`. The WAF rule is the global backstop.
- `AUTH_MODE=off` is the default so the public demo works; production should use `apikey` or `oidc`.
- The injection screen is pattern-based; novel phrasing can pass. The defence is layered (allow-list, read-only tools, human gate), not the screen alone.
- No independent penetration test has been performed.
