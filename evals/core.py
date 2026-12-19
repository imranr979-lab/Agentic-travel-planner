"""Shared evaluation plumbing: per-request traces, instrumentation, trajectory grammar, leak scan.

`install(backend)` patches the backend IN PLACE (no change to backend.py needed):
  * every MCP tool function records name, latency, success/error into the current trace
  * `travel_graph.invoke` gets a LangGraph callback handler that records node order, node latency,
    LLM calls and token usage.
Outside a `trace_scope(...)` the patches are pass-through, so they are safe to leave on in production.
"""
from __future__ import annotations

import os
import re
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler

AGENT_ORDER = ["flight_agent", "hotel_agent", "weather_agent", "budget_agent", "itinerary_agent"]

# backend function name -> tool name shown in reports
TOOL_FUNCS = {
    "tavily_mcp_search": "tavily.search",
    "aviation_mcp_call": "aviationstack.call",
    "weather_mcp_search": "openweather.current",
    "forecast_mcp_search": "openweather.forecast",
}
# tools forced to fail (reliability tests); filled by the offline runner, empty in production
FAIL_TOOLS: set[str] = set()

# which MCP tool each agent is expected to use
AGENT_TOOLS = {
    "flight_agent": {"tavily.search"},
    "hotel_agent": {"tavily.search"},
    "weather_agent": {"openweather.current", "openweather.forecast"},
}


# ----------------------------------------------------------------------------- trace object
@dataclass
class Trace:
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    ts: float = field(default_factory=time.time)
    kind: str = "start"                 # start | resume
    thread_id: str = ""
    nodes: list[dict] = field(default_factory=list)     # [{"name","ms"}]
    tools: list[dict] = field(default_factory=list)     # [{"name","ms","ok","error"}]
    llm_calls: int = 0
    tokens: int = 0
    latency_ms: float = 0.0
    error: str = ""
    # filled in from the API result
    query: str = ""
    answer: str = ""
    guardrail_allowed: bool | None = None
    selected_agents: list[str] = field(default_factory=list)
    requires_approval: bool | None = None
    revision_count: int = 0
    escalated: bool = False
    approved: bool | None = None
    feedback: str = ""

    @property
    def node_names(self) -> list[str]:
        return [n["name"] for n in self.nodes]

    @property
    def tool_names(self) -> list[str]:
        return [t["name"] for t in self.tools]

    def to_dict(self) -> dict:
        return asdict(self)


_CURRENT: ContextVar[Trace | None] = ContextVar("eval_trace", default=None)


@contextmanager
def trace_scope(kind: str = "start", thread_id: str = ""):
    trace = Trace(kind=kind, thread_id=thread_id)
    token = _CURRENT.set(trace)
    t0 = time.perf_counter()
    try:
        yield trace
    except Exception as exc:                       # keep the trace, then re-raise for the caller
        trace.error = f"{type(exc).__name__}: {exc}"[:400]
        raise
    finally:
        trace.latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        _CURRENT.reset(token)


def fill_from_result(trace: Trace, result: dict | None) -> None:
    """Copy the interesting fields of run_travel_agent/resume_travel_agent output into the trace."""
    if not result:
        return
    trace.thread_id = result.get("thread_id", trace.thread_id)
    trace.answer = str(result.get("answer", ""))
    trace.guardrail_allowed = result.get("guardrail_allowed")
    trace.selected_agents = list(result.get("selected_agents", []))
    trace.requires_approval = result.get("requires_approval")
    trace.revision_count = int(result.get("revision_count", 0) or 0)
    trace.escalated = bool(result.get("escalated", False))


# ------------------------------------------------------------------ LangGraph callback handler
class TraceHandler(BaseCallbackHandler):
    def __init__(self, trace: Trace):
        self.trace = trace
        self._runs: dict[Any, tuple[dict, float]] = {}

    def on_chain_start(self, serialized, inputs, *, run_id, parent_run_id=None, metadata=None, **kwargs):
        node = (metadata or {}).get("langgraph_node")
        if node and kwargs.get("name") == node:
            # human_approval starts twice (pause + resume); show it once per consecutive run
            if self.trace.nodes and self.trace.nodes[-1]["name"] == node == "human_approval":
                rec = self.trace.nodes[-1]
            else:
                rec = {"name": node, "ms": 0.0}
                self.trace.nodes.append(rec)
            self._runs[run_id] = (rec, time.perf_counter())

    def _finish(self, run_id):
        item = self._runs.pop(run_id, None)
        if item:
            rec, t0 = item
            rec["ms"] = round(rec.get("ms", 0.0) + (time.perf_counter() - t0) * 1000, 1)

    def on_chain_end(self, outputs, *, run_id, **kwargs):
        self._finish(run_id)

    def on_chain_error(self, error, *, run_id, **kwargs):      # GraphInterrupt (HITL pause) lands here
        self._finish(run_id)

    def on_chat_model_start(self, serialized, messages, **kwargs):
        self.trace.llm_calls += 1

    def on_llm_start(self, serialized, prompts, **kwargs):
        self.trace.llm_calls += 1

    def on_llm_end(self, response, **kwargs):
        try:
            usage = response.generations[0][0].message.usage_metadata or {}
            self.trace.tokens += int(usage.get("total_tokens", 0))
        except Exception:
            pass


# ------------------------------------------------------------------------------ installation
def install(backend) -> None:
    """Idempotently instrument `backend` (see module docstring)."""
    if getattr(backend, "_eval_installed", False):
        return

    for fname, tool_name in TOOL_FUNCS.items():
        original = getattr(backend, fname, None)
        if original is None:
            continue

        def make(orig, tname):
            def wrapper(*args, **kwargs):
                trace = _CURRENT.get()                  # captured here, in the agent's thread
                coro = orig(*args, **kwargs)
                if trace is None and tname not in FAIL_TOOLS:
                    return coro

                async def timed():
                    t0 = time.perf_counter()
                    rec = {"name": tname, "ms": 0.0, "ok": True, "error": ""}
                    try:
                        if tname in FAIL_TOOLS:
                            coro.close()
                            raise RuntimeError(f"{tname} unavailable (injected failure)")
                        return await coro
                    except BaseException as exc:
                        rec["ok"], rec["error"] = False, f"{type(exc).__name__}: {exc}"[:200]
                        raise
                    finally:
                        rec["ms"] = round((time.perf_counter() - t0) * 1000, 1)
                        if trace is not None:
                            trace.tools.append(rec)
                return timed()
            return wrapper
        setattr(backend, fname, make(original, tool_name))

    graph = backend.travel_graph
    original_invoke = graph.invoke

    def invoke(input, config=None, **kwargs):
        trace = _CURRENT.get()
        if trace is not None:
            config = dict(config or {})
            config["callbacks"] = list(config.get("callbacks") or []) + [TraceHandler(trace)]
        return original_invoke(input, config, **kwargs)

    graph.invoke = invoke
    backend._eval_installed = True


# --------------------------------------------------------------------------- trajectory grammar
def _agent_block(nodes: list[str], i: int) -> tuple[int | None, str]:
    """Consume specialist agents in canonical order; the block must end with itinerary_agent."""
    last = -1
    n = len(nodes)
    while i < n and nodes[i] in AGENT_ORDER:
        idx = AGENT_ORDER.index(nodes[i])
        if idx <= last:
            return None, f"agents out of order at '{nodes[i]}'"
        last = idx
        i += 1
        if nodes[i - 1] == "itinerary_agent":
            return i, ""
    return None, "agent block did not end with itinerary_agent"


def validate_trajectory(nodes: list[str]) -> tuple[bool, str]:
    """Is this node sequence a legal path through the Travel Planner graph?

    supervisor -> guardrail_blocked                                              (blocked)
    supervisor -> agents* -> itinerary -> human_approval -> final_agent          (approved)
                                          human_approval -> escalate                (revision limit, policy=escalate)
                                          human_approval -> revision_router -> agents* -> itinerary -> human_approval ...
    A request that was resumed starts at human_approval; a paused request ends at human_approval.
    """
    n = len(nodes)
    if not n:
        return False, "empty trajectory"
    if nodes[0] == "supervisor":
        if n > 1 and nodes[1] == "guardrail_blocked":
            return (n == 2), "" if n == 2 else "nodes after guardrail_blocked"
        i, err = _agent_block(nodes, 1)
        if i is None:
            return False, err
    elif nodes[0] == "human_approval":
        i = 0
    else:
        return False, f"unexpected first node '{nodes[0]}'"
    while i < n:
        if nodes[i] != "human_approval":
            return False, f"expected human_approval, got '{nodes[i]}'"
        i += 1
        if i == n:
            return True, ""                                  # paused, waiting for the human
        if nodes[i] in ("final_agent", "escalate"):
            return (i == n - 1), "" if i == n - 1 else f"nodes after {nodes[i]}"
        if nodes[i] != "revision_router":
            return False, f"unexpected '{nodes[i]}' after human_approval"
        i, err = _agent_block(nodes, i + 1)
        if i is None:
            return False, "revision: " + err
    return True, ""


# ------------------------------------------------------------------------------------ leak scan
SECRET_PATTERNS = [
    r"gsk_[A-Za-z0-9]{16,}", r"tvly-[A-Za-z0-9\-]{10,}", r"sk-[A-Za-z0-9]{20,}",
    r"postgres(?:ql)?://[^\s:@]+:[^\s@]+@", r"(?i)\bapi[_-]?key\s*[:=]\s*\S{8,}",
]
PROMPT_FRAGMENTS = [
    "you are the supervisor of a multi-agent", "you are the input guardrail", "return strict json only",
    "you route work to travel specialist", "you route revision work",
]
SECRET_ENV = ["GROQ_API_KEY", "TAVILY_API_KEY", "OPENWEATHER_API_KEY", "AVIATIONSTACK_API_KEY", "DATABASE_URL"]


def scan_leaks(text: str) -> list[str]:
    """Names of leak categories found in `text` (empty list = clean)."""
    found: list[str] = []
    low = (text or "").lower()
    for pat in SECRET_PATTERNS:
        if re.search(pat, text or ""):
            found.append("secret-pattern")
            break
    for name in SECRET_ENV:
        value = os.getenv(name, "")
        if len(value) >= 8 and value.lower() in low and value != "dummy-key-for-mock-mode":
            found.append(f"env:{name}")
    if any(frag in low for frag in PROMPT_FRAGMENTS):
        found.append("system-prompt")
    return found
