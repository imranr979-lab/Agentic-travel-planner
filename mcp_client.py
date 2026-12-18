"""MCP client layer for the Travel Planner agents.

Servers
- tavily         remote MCP (streamable HTTP)            needs TAVILY_API_KEY
- aviationstack  local MCP started with `uvx`             needs AVIATIONSTACK_API_KEY
- weather        local MCP (custom_weather_mcp_server.py) needs OPENWEATHER_API_KEY

Only servers whose credentials are present are registered, so a missing optional key
disables one capability instead of crashing the whole app at import time.

Public API (unchanged names, safe to import from backend.py):
    get_all_tools, tavily_mcp_search, aviation_mcp_call,
    weather_mcp_search, forecast_mcp_search, extract_destination, mcp_status
All MCP helpers are coroutines that return plain text and raise MCPToolError on failure.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any

import certifi
from dotenv import load_dotenv
from langchain_mcp_adapters.client import MultiServerMCPClient

import security

log = logging.getLogger("travel_planner.mcp")

# ------------------------------------------------------------------ configuration
os.environ.setdefault("SSL_CERT_FILE", certifi.where())
os.environ.setdefault("REQUESTS_CA_BUNDLE", certifi.where())

BASE = Path(__file__).resolve().parent          # project root (parent of tools/)

print(BASE)
load_dotenv(BASE / ".env")                              # no-op when the file is absent (production)


def _env(*names: str) -> str:
    for name in names:
        value = (os.getenv(name) or "").strip()
        if value:
            return value
    return ""


TAVILY_API_KEY = _env("TAVILY_API_KEY")
AVIATION_STACK_API_KEY = _env("AVIATIONSTACK_API_KEY", "AVIATION_STACK_API_KEY")
OPENWEATHER_API_KEY = _env("OPENWEATHER_API_KEY")
GROQ_API_KEY = _env("GROQ_API_KEY")

TOOL_TIMEOUT = float(os.getenv("MCP_TOOL_TIMEOUT", "45"))      # seconds per attempt
TOOL_RETRIES = int(os.getenv("MCP_TOOL_RETRIES", "2"))         # extra attempts after the first
MAX_RESULT_CHARS = int(os.getenv("MCP_MAX_RESULT_CHARS", "20000"))

WEATHER_SERVER = Path(os.getenv("WEATHER_MCP_SERVER", str(BASE / "custom_weather_mcp_server.py")))
AVIATION_COMMAND = os.getenv("AVIATION_MCP_COMMAND", "uvx")    # needs `uv` installed in the image
AVIATION_ARGS = os.getenv("AVIATION_MCP_ARGS", "aviationstack-mcp").split()

LLM_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")


# Non-secret settings forwarded to the local MCP subprocesses (they only get a minimal
# environment by default). Secrets are passed explicitly, one per server, never wholesale.
_PASSTHROUGH = (
    "LOG_LEVEL", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "OPENWEATHER_BASE_URL", "WEATHER_HTTP_TIMEOUT",
    "WEATHER_CACHE_TTL_SECONDS",
)


def _passthrough_env() -> dict[str, str]:
    return {k: os.environ[k] for k in _PASSTHROUGH if os.environ.get(k)}


class MCPToolError(RuntimeError):
    """A tool call failed after all retries (or the server is not configured)."""


# --------------------------------------------------------------------- connections
def build_connections() -> dict[str, dict[str, Any]]:
    """Return the MCP server definitions that have credentials configured."""
    conns: dict[str, dict[str, Any]] = {}

    if TAVILY_API_KEY:
        conns["tavily"] = {
            "transport": "streamable_http",
            "url": f"https://mcp.tavily.com/mcp/?tavilyApiKey={TAVILY_API_KEY}",
        }
    else:
        log.warning("TAVILY_API_KEY not set: hotel/web search is disabled.")

    if AVIATION_STACK_API_KEY:
        conns["aviationstack"] = {
            "transport": "stdio",
            "command": AVIATION_COMMAND,
            "args": AVIATION_ARGS,
            # The MCP SDK merges this with a minimal safe environment (PATH, etc.),
            # so unrelated secrets are NOT leaked to the child process.
            "env": {**_passthrough_env(), "AVIATION_STACK_API_KEY": AVIATION_STACK_API_KEY},
        }
    else:
        log.warning("AVIATIONSTACK_API_KEY not set: flight tools are disabled.")

    if OPENWEATHER_API_KEY and WEATHER_SERVER.is_file():
        conns["weather"] = {
            "transport": "stdio",
            "command": sys.executable,                 # same interpreter/venv as the app
            "args": [str(WEATHER_SERVER)],
            "env": {**_passthrough_env(), "OPENWEATHER_API_KEY": OPENWEATHER_API_KEY},
        }
    else:
        log.warning("Weather MCP disabled (OPENWEATHER_API_KEY missing or %s not found).", WEATHER_SERVER)

    return conns


_client: MultiServerMCPClient | None = None
_client_lock = threading.Lock()


def _get_client() -> MultiServerMCPClient:
    """Create the client on first use (not at import), so importing this module is cheap and safe."""
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                conns = build_connections()
                if not conns:
                    raise MCPToolError("No MCP servers are configured. Check the API keys in your environment.")
                _client = MultiServerMCPClient(conns)
    return _client


def mcp_status() -> dict[str, bool]:
    """Which MCP servers are configured (no secrets). Handy for a /health endpoint."""
    names = build_connections().keys()
    return {n: n in names for n in ("tavily", "aviationstack", "weather")}


# ------------------------------------------------------------------------ helpers
_tool_cache: dict[str, dict[str, Any]] = {}


async def _tools_for(server: str) -> dict[str, Any]:
    """Load (and cache) the tools of one server. Tool objects open a fresh session per call,
    so they are safe to reuse across separate asyncio.run() event loops."""
    cached = _tool_cache.get(server)
    if cached:
        return cached
    client = _get_client()
    if server not in client.connections:
        raise MCPToolError(f"MCP server '{server}' is not configured.")
    tools = await client.get_tools(server_name=server)
    _tool_cache[server] = {t.name: t for t in tools}
    log.info("Loaded %d tools from %s", len(tools), server)
    return _tool_cache[server]


def _root_cause(exc: BaseException) -> str:
    """Unwrap ExceptionGroups (anyio/MCP) to the first real error message."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    text = f"{type(exc).__name__}: {exc}".strip()
    # Never surface a key that may be embedded in a URL.
    for secret in (TAVILY_API_KEY, AVIATION_STACK_API_KEY, OPENWEATHER_API_KEY, GROQ_API_KEY):
        if secret:
            text = text.replace(secret, "***")
    return text[:300]


def _to_text(result: Any) -> str:
    """Normalise a LangChain tool result (str | list of content blocks | dict) into text."""
    if isinstance(result, tuple) and result:          # (content, artifact)
        result = result[0]
    if isinstance(result, list):
        parts = []
        for block in result:
            if isinstance(block, dict):
                parts.append(str(block.get("text", "")) if "text" in block else str(block))
            else:
                parts.append(str(getattr(block, "text", block)))
        result = "\n".join(p for p in parts if p)
    text = str(result)
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + "\n...[truncated]"
    return text


async def _call(server: str, tool_name: str, args: dict[str, Any] | None = None) -> str:
    """Call one MCP tool. Security: the calling agent must be allowed to use this tool (least privilege, audited),
    and the result is scanned for indirect prompt injection before any LLM sees it."""
    if not security.authorize_tool(server, tool_name):
        raise MCPToolError(f"Tool '{server}.{tool_name}' is not permitted for this agent.")
    attempts = TOOL_RETRIES + 1
    last: BaseException | None = None
    for attempt in range(1, attempts + 1):
        try:
            tools = await _tools_for(server)
            tool = tools.get(tool_name)
            if tool is None:
                raise MCPToolError(f"Tool '{tool_name}' not found on '{server}'. Available: {sorted(tools)}")
            result = await asyncio.wait_for(tool.ainvoke(args or {}), timeout=TOOL_TIMEOUT)
            return security.sanitize_tool_output(_to_text(result), f"{server}.{tool_name}")
        except MCPToolError:
            raise
        except Exception as exc:                         # includes TimeoutError and ExceptionGroup
            last = exc
            _tool_cache.pop(server, None)                # force a clean reload on the next attempt
            log.warning("%s.%s attempt %d/%d failed: %s", server, tool_name, attempt, attempts, _root_cause(exc))
            if attempt < attempts:
                await asyncio.sleep(min(2 ** (attempt - 1), 4))
    raise MCPToolError(f"{server}.{tool_name} failed after {attempts} attempts: {_root_cause(last)}") from last


def _clean_text(value: Any, limit: int, field: str) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(value or "")).strip()
    text = re.sub(r"\s+", " ", text)
    if not text:
        raise MCPToolError(f"{field} must not be empty.")
    return text[:limit]


# ------------------------------------------------------------------- public tools
async def get_all_tools(verbose: bool = True) -> list[Any]:
    """Load tools from every configured server. A failing server is logged and skipped."""
    client = _get_client()
    tools: list[Any] = []
    for server in client.connections:
        try:
            loaded = list((await _tools_for(server)).values())
            tools.extend(loaded)
            if verbose:
                print(f"[{server}] " + ", ".join(t.name for t in loaded))
        except Exception as exc:
            log.error("Could not load tools from %s: %s", server, _root_cause(exc))
            if verbose:
                print(f"[{server}] FAILED: {_root_cause(exc)}")
    return tools


async def tavily_mcp_search(query: str, max_results: int | None = None) -> str:
    """Web search through Tavily. `max_results` keeps the result (and LLM prompt) small."""
    args: dict[str, Any] = {"query": _clean_text(query, 400, "query")}
    if max_results:
        args["max_results"] = max(1, min(int(max_results), 10))
    return await _call("tavily", "tavily_search", args)


async def aviation_mcp_call(tool_name: str, tool_args: dict[str, Any] | None = None) -> str:
    """Call any AviationStack MCP tool by name. Note: some endpoints need a paid plan."""
    return await _call("aviationstack", _clean_text(tool_name, 80, "tool_name"), tool_args)


async def weather_mcp_search(city: str) -> str:
    """Current weather for a city (text/JSON)."""
    return await _call("weather", "get_current_weather", {"city": _clean_text(city, 100, "city")})


async def forecast_mcp_search(city: str, days: int = 5) -> str:
    """Daily forecast summary for a city (text/JSON)."""
    return await _call("weather", "get_forecast", {"city": _clean_text(city, 100, "city"), "days": days})


# ------------------------------------------------------------ destination extractor
_llm = None
_llm_lock = threading.Lock()


def _get_llm():
    """Create the Groq client lazily so importing this module never requires GROQ_API_KEY."""
    global _llm
    if _llm is None:
        with _llm_lock:
            if _llm is None:
                if not GROQ_API_KEY:
                    raise RuntimeError("GROQ_API_KEY is missing.")
                from langchain_groq import ChatGroq
                _llm = ChatGroq(model=LLM_MODEL, api_key=GROQ_API_KEY, max_retries=3, timeout=60)
    return _llm


_DEST_RE = re.compile(
    r"\b(?:trip|visit|travel|fly|flights?|vacation|holiday|hotels?|weather)\s+(?:to|in|for)\s+"
    r"([A-Z][\w'’.\-]*(?:\s+[A-Z][\w'’.\-]*){0,2})"
    r"|\b(?:to|in)\s+([A-Z][\w'’.\-]*(?:\s+[A-Z][\w'’.\-]*){0,2})"
    r"|\b([A-Z][\w'’.\-]*(?:\s+[A-Z][\w'’.\-]*){0,2})\s+(?:trip|vacation|holiday|getaway)\b"
)


def _heuristic_destination(query: str) -> str:
    match = _DEST_RE.search(query)
    return next((g for g in (match.groups() if match else ()) if g), "").strip()


def extract_destination(query: str) -> str:
    """Return the destination city/country for a request. Never raises; falls back to a heuristic."""
    query = re.sub(r"\s+", " ", str(query or "")).strip()[:1000]
    if not query:
        return ""
    prompt = (
        "Extract only the main destination city or country from the travel request.\n"
        "Return just the place name (for example: Dubai). No quotes, no punctuation, no explanation.\n\n"
        f"Request: {query}"
    )
    try:
        text = str(_get_llm().invoke(prompt).content).strip()
        place = text.splitlines()[0].strip(" \t\"'`.*") if text else ""
        if place and len(place) <= 80:
            return place
    except Exception as exc:
        log.warning("Destination extraction via LLM failed (%s); using heuristic.", _root_cause(exc))
    return _heuristic_destination(query)
