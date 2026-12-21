# MCP Tools

![MCP architecture](https://raw.githubusercontent.com/imranr979-lab/Agentic-travel-planner/main/Architecture/MCP_Architecture.png)

MCP (Model Context Protocol) servers expose tools to the agents through `langchain-mcp-adapters` (`mcp_client.py`). The client is lazy and only connects to servers whose keys are configured. Each tool call has a timeout and retries, and failures raise `MCPToolError`, which the agents handle gracefully.

| Server | Transport | Used by | Needs |
|---|---|---|---|
| **Tavily** | remote, streamable HTTP | flight and hotel agents | `TAVILY_API_KEY` |
| **Weather** (custom) | local stdio, `custom_weather_mcp_server.py` (FastMCP) | weather agent | `OPENWEATHER_API_KEY` |
| **AviationStack** | local stdio via `uvx` | optional | `AVIATIONSTACK_API_KEY`, `uv` installed |

## Custom weather MCP server
Tools: `get_current_weather(city, units="metric")` and `get_forecast(city, days=5, units="metric")` (daily summaries). Results are cached (default 10 minutes), return `{"ok": true/false, ...}`, and log to stderr so the MCP stdio stream stays clean. The client starts it with the same Python interpreter as the app.

## Why MCP calls are async
Tool calls are I/O bound network requests. The client runs them as coroutines and the graph's synchronous nodes call them through `run_async()`, which also works when an event loop is already running.

## Known limits
- AviationStack's free plan blocks the airport and airline list endpoints (`function_access_restricted`), so fares come from Tavily search.
- The adapter starts a fresh session per tool call, which keeps things simple and stateless.

## Check status
`GET /health` returns which MCP servers are configured: `{"tavily": true, "aviationstack": false, "weather": true}`.
