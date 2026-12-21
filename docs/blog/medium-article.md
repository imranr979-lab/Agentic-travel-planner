# Shipping a Governed Multi-Agent AI System on AWS, Google Cloud and Azure

*One LangGraph application, three clouds, three native AI guardrail services, and a human who approves every plan.*

![Architecture](https://raw.githubusercontent.com/imranr979-lab/Agentic-travel-planner/main/Architecture/Travel_Planner_Architecture_v7.png)

Most multi-agent demos stop where the real work begins. A model that books nothing and spends nothing can afford to be impressive and unaccountable. A system that plans a customer's trip cannot. This article walks through a travel planner built the other way around: governance first, then capability. It covers the business requirements, the design decisions behind the agents, the guardrails, the human-in-the-loop control, the evaluation harness, and how the same application runs on AWS, Google Cloud and Azure with each cloud's native AI safety service.

Code and wiki: https://github.com/imranr979-lab/Agentic-travel-planner

## Three clouds at a glance

![Cloud comparison](https://raw.githubusercontent.com/imranr979-lab/Agentic-travel-planner/main/Architecture/cloud_comparison.png)

*The same application on AWS, Google Cloud and Azure, each with its native AI guardrail service. Details for each platform follow in section 6.*

## 1. What the business needs
Four requirements shaped everything:

1. **Useful plans from live data.** Flights, hotels and weather come from tools, not model memory.
2. **The customer stays in control.** No plan is final until a person approves it.
3. **Safe by construction.** Unsafe or manipulative requests stop before any agent runs; responses are screened before the user sees them.
4. **Cloud choice is a business decision.** The same application and guardrail interface must run on any of the three major clouds.

Quality had to be measured rather than assumed, and the system had to be operable by an ordinary on-call team.

## 2. Design decisions for the multi-agent system
**A supervisor chooses the specialists.** A LangGraph supervisor reads the request, extracts constraints (destination, dates, budget, style) and selects only the agents it needs from Flight, Hotel, Weather and Budget. An Itinerary agent always assembles the draft. A weather-only question skips flights and hotels, which lowers cost and latency, and the routing decision itself is something we can test.

**Narrow agents, least privilege.** Each agent has its own tool allow-list. A poisoned web result returned to one agent cannot reach tools that agent was never given, and tool output is sanitised before a model reads it.

**An explicit graph, durable state.** Orchestration is an explicit graph with typed shared state, checkpointed in PostgreSQL. Compute stays stateless, so any replica can resume a pending approval after a deploy or scale event. That single decision is what makes the design portable across Fargate, GKE and AKS.

**MCP for tools.** Tavily, a custom OpenWeather server and an optional flight-data server are plugged in over Model Context Protocol. If a tool is down, the agent says so plainly instead of failing the request.

![MCP architecture](https://raw.githubusercontent.com/imranr979-lab/Agentic-travel-planner/main/Architecture/MCP_Architecture.png)

The MCP client is a policy-enforcing gateway: per-agent allow-lists, lazy connections to only the configured servers, bounded calls with retries, and an async bridge for the synchronous graph. The business case is simple: a new data source is a configuration change rather than an agent rewrite, and the tool boundary is the natural place to test, log and apply policy.

## 3. Guardrails: layers behind one interface
Every request passes local deterministic rules first (free, instant, and still working if a cloud is unreachable), then an optional cloud-native guardrail service, then a topical LLM check. The reply passes through redaction and the cloud service again before the user sees it.

The provider is a configuration value:

```
GUARDRAIL_PROVIDER=local,bedrock       # AWS
GUARDRAIL_PROVIDER=local,modelarmor    # Google Cloud
GUARDRAIL_PROVIDER=local,azure         # Azure
```

| | Amazon Bedrock Guardrails | Google Cloud Model Armor | Azure AI Content Safety (Microsoft Foundry) |
|---|---|---|---|
| Call | `ApplyGuardrail` | `sanitizeUserPrompt` / `sanitizeModelResponse` | `text:analyze` and Prompt Shields |
| Screens | Content filters, prompt attacks, PII, denied topics | Responsible-AI filters, injection and jailbreak, malicious URLs, sensitive data | Hate, self-harm, sexual, violence severity; jailbreak and injection |
| Identity | Task role limited to the one API | Workload Identity | Entra workload identity, no API key |

Failure behaviour is a policy choice: open by default so a classifier outage does not stop a travel app, closed for regulated workloads. Every provider call is counted by provider, direction and result, so a rising error rate is visible before it matters.

What we saw in the sandbox runs: Bedrock Guardrails evaluated live requests on AWS; Model Armor flagged a malicious URL on Google Cloud; on Azure, Content Safety was called through the pod's managed identity, a normal Paris itinerary passed, a violent prompt was blocked in about 1.5 seconds and a prompt injection was stopped by the local rules in 23 milliseconds.

## 4. Human in the loop as a graph primitive
Approval is not a button in the UI. The graph pauses with `interrupt()`, saves state, and the API returns the draft. **Approve** finishes the plan. **Request changes** re-runs only the affected agents and asks again. After three rounds the system escalates: the latest draft is handed to a person marked *not approved*. An unreviewed plan is never presented as final, and escalations become a countable quality signal.

## 5. Evaluation: nine scenarios, six metrics, two gates
Offline, nine scenarios (full trip, weather-only and hotels-only routing, off-topic, prompt injection, tool outage and three approval-loop cases) are scored on answer correctness, agent and tool selection, graph trajectory, latency, safety and the approval loop. Mock mode runs in about a second without keys and gates every pull request at 100%. Live mode measures the real model. Online, every request is traced and a daily canary exercises health, tools, a request and the revision loop. The repository carries 113 automated tests.

## 6. Three platform designs
**AWS.** ECS on Fargate behind an ALB with AWS WAF, RDS PostgreSQL, Secrets Manager with KMS, and Bedrock Guardrails through a task role that can call one API. In the sandbox the service ran healthy behind the load balancer, `/health` returned 200 while `/metrics` returned 403 at the ALB, and the ECS circuit breaker rolled back a deliberately crashing release automatically.

![AWS](https://raw.githubusercontent.com/imranr979-lab/Agentic-travel-planner/main/Architecture/platform_aws.png)

**Google Cloud.** GKE Autopilot behind a global HTTPS load balancer with Cloud Armor, Cloud SQL on a private IP, Model Armor, and Google Managed Prometheus with Cloud Trace and Cloud Logging. One Terraform run created 46 resources; pods came up 2/2, telemetry flowed into every managed service, three alert policies were created, and Cloud Armor returned 403 for XSS and SQL-injection probes. A useful lesson: Cloud Armor evaluates the first matching rule, so the WAF rule must sit ahead of the catch-all throttle.

![Google Cloud](https://raw.githubusercontent.com/imranr979-lab/Agentic-travel-planner/main/Architecture/platform_gcp.png)

**Azure.** AKS behind Application Gateway WAF_v2 with an OWASP 3.2 policy in Prevention mode, plus an IP allow-list and rate limit. Azure AI Content Safety is called through a managed identity with local key authentication disabled. Metrics flow to Azure Monitor managed Prometheus and Managed Grafana; Application Insights traced about 1.47K requests at a 40.9 ms average. WAF logs in Log Analytics showed the OWASP XSS and SQL-injection rules matching and the anomaly-score rule blocking the request.

![Azure](https://raw.githubusercontent.com/imranr979-lab/Agentic-travel-planner/main/Architecture/platform_azure.png)

## 7. What stays the same, and what to take away
Application code, the guardrail interface, the metrics contract, the alert rules, the evaluation gate and the approval flow are identical on every cloud. What differs is the managed service each cloud offers: a serverless container runtime on AWS, Autopilot on Google Cloud, a Kubernetes platform integrated with Microsoft Entra and Azure Monitor on Azure.

Four lessons generalise:
- Put the human approval in the orchestration layer, not the interface.
- Run cheap deterministic guardrails first and a managed service second, behind one interface.
- Keep compute stateless and state in a database so the design ports.
- Treat evaluation as a release gate, then watch the same signals in production.

Every environment was created with Terraform and destroyed the same day, which keeps the cost of experimentation close to zero and makes "can we run this on our cloud?" a question with a tested answer.

*Repository and full wiki: https://github.com/imranr979-lab/Agentic-travel-planner*
