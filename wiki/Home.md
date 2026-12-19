# Travel Planner (Agentic Travel Planner)

A production-style **supervisor-driven multi-agent travel planner**. A supervisor picks the specialist agents a request needs, MCP tools fetch live data, a human approves (or asks for changes) before the final plan is written, and an evaluation layer scores the whole system offline and online.

![Architecture](https://raw.githubusercontent.com/imranr979-lab/Agentic-travel-planner/main/Architecture/Travel_Planner_Architecture_with_Evaluation.png)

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
LangGraph, LangChain, FastAPI, MCP (`langchain-mcp-adapters`), Groq (`openai/gpt-oss-120b`), PostgreSQL, Tavily, OpenWeather, Docker, Render, GitHub Actions.

## Where to start
- Run it locally: [Getting Started](Getting-Started)
- Understand the design: [Architecture](Architecture)
- Set keys and options: [Configuration](Configuration)
- Tools and data sources: [MCP Tools](MCP-Tools)
- Call the backend: [API Reference](API-Reference)
- Evaluation: [Evaluation](Evaluation)
- Metrics, traces, alerts: [Observability](Observability)
- Terraform, Render blueprint, CI: [Infrastructure as Code](Infrastructure-as-Code)
- Deploy: [Deployment on Render](Deployment-on-Render)
- Something broke: [Troubleshooting](Troubleshooting)
