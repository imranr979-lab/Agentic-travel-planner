# Travel Planner: a governed multi-agent AI system on AWS, Google Cloud and Azure

A supervisor-driven multi-agent travel planner built for production concerns first: **a human approves every plan, every request passes layered guardrails, every release is evaluated, and the same application runs on three clouds with each cloud's native AI safety service.**

![Architecture](https://raw.githubusercontent.com/imranr979-lab/Agentic-travel-planner/main/Architecture/Travel_Planner_Architecture_v7.png)

## Results at a glance
| Dimension | Outcome |
|---|---|
| Multi-agent design | LangGraph supervisor, five specialist agents and a final agent; only the agents a request needs run |
| Human oversight | `interrupt()` approval gate with revision loop (max 3 rounds), then escalation to a person; an unapproved plan is never presented as final |
| Guardrails | Local deterministic rules plus a cloud-native service behind one interface: Amazon Bedrock Guardrails, Azure AI Content Safety (Microsoft Foundry) or Google Cloud Model Armor |
| Evaluation | 9 offline scenarios across 6 metrics gated in CI, online traces, alerts and a daily canary; 113 automated tests |
| Multi-cloud delivery | Terraform for AWS, Google Cloud and Azure, each applied in a sandbox and destroyed the same day |
| Observability | One metrics contract (`/health`, `/ready`, token-protected `/metrics`) feeding each cloud's managed Prometheus, tracing and logging |

## Three platform designs
| AWS | Google Cloud | Microsoft Azure |
|---|---|---|
| ECS Fargate, ALB, WAF, RDS, Bedrock Guardrails | GKE Autopilot, Cloud Armor, Cloud SQL, Model Armor | AKS, Application Gateway WAF_v2, Azure AI Content Safety, Managed Grafana |
| [Platform view](Deployment-on-AWS) | [Platform view](Deployment-on-GCP) | [Platform view](Deployment-on-Azure) |

Side-by-side facts: [Cloud Comparison](Cloud-Comparison).

## Read in this order
1. [Business Requirements](Business-Requirements): what the system must achieve and why
2. [Design Decisions](Design-Decisions): the multi-agent choices and their rationale
3. [Architecture](Architecture): components, request flow, state
4. [Guardrails](Guardrails) and [Human-in-the-Loop](Human-in-the-Loop)
5. [Evaluation](Evaluation): how quality is measured and gated
6. [Cloud Comparison](Cloud-Comparison) and the three deployment pages
7. [Observability](Observability), [Security](Security), [Scalability and Reliability](Scalability-and-Reliability)

## Run it
[Getting Started](Getting-Started) · [Configuration](Configuration) · [MCP Tools](MCP-Tools) · [API Reference](API-Reference) · [Troubleshooting](Troubleshooting)

## Tech stack
LangGraph, LangChain, FastAPI, MCP (`langchain-mcp-adapters`), Groq (`openai/gpt-oss-120b`), PostgreSQL, Tavily, OpenWeather, Docker, Terraform, Kustomize, GitHub Actions, OpenTelemetry, Prometheus.
