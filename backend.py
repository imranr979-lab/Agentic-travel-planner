"""LangGraph backend: input guardrail -> supervisor -> specialist agents -> human approval -> final answer."""
from __future__ import annotations

import logging
import operator
import os
import uuid
import asyncio
import contextvars
import json
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated, Any, TypedDict

import certifi
from dotenv import load_dotenv

load_dotenv()
os.environ.setdefault("SSL_CERT_FILE", certifi.where())
os.environ.setdefault("REQUESTS_CA_BUNDLE", certifi.where())

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage
from langchain_groq import ChatGroq
from text_fixes import fix_weekdays
from agent_scope import narrow_agents, scope_note
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

import guardrail_providers
import security
from evals.qa import tracing as qa_tracing
from mcp_client import (
    aviation_mcp_call,
    extract_destination,
    forecast_mcp_search,
    tavily_mcp_search,
    weather_mcp_search,
)

log = logging.getLogger("travel_planner.backend")
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper(),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# Keep API keys out of the logs: httpx logs every request URL, and the Tavily URL contains the key.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

MAX_REVISIONS = int(os.getenv("MAX_REVISIONS", "3"))   # how many "Request changes" rounds are allowed
# What happens when the human is still unhappy after MAX_REVISIONS rounds:
#   escalate (default) - stop, do NOT present an unapproved plan as final, hand the draft to a human specialist
#   finalize           - legacy behaviour: the final agent applies the last feedback without another approval
REVISION_LIMIT_POLICY = os.getenv("REVISION_LIMIT_POLICY", "escalate").strip().lower()


# ------------------------------------------------------------------ helpers
def clip(value: Any, max_chars: int = 2500) -> str:
    """Turn tool output into plain text and cap its size (keeps prompts under the Groq TPM limit)."""
    if isinstance(value, list):
        value = "\n".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in value)
    text = str(value if value is not None else "")
    return text if len(text) <= max_chars else text[:max_chars] + "\n...[truncated]"


def run_async(coro):
    """Run a coroutine from sync code, even if an event loop is already running."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as ex:
        ctx = contextvars.copy_context()          # keep the calling agent's identity inside the worker thread
        return ex.submit(ctx.run, asyncio.run, coro).result()


def get_database_url() -> str:
    url = os.getenv("DATABASE_URL")
    if not url:
        raise ValueError("DATABASE_URL is missing. Add your Render PostgreSQL URL to .env / the Render environment.")
    if "sslmode=" not in url:
        url += ("&" if "?" in url else "?") + "sslmode=require"
    return url


GROQ_API_KEY = os.getenv("GROQ_API_KEY")
if not GROQ_API_KEY:
    raise ValueError("GROQ_API_KEY is missing. Please add it to your .env file.")

_llm_extra = {}
if os.getenv("GROQ_MAX_TOKENS"):
    _llm_extra["max_tokens"] = int(os.environ["GROQ_MAX_TOKENS"])
if os.getenv("GROQ_REASONING_EFFORT"):      # low | medium | high (reasoning tokens count against the output limit)
    _llm_extra["reasoning_effort"] = os.environ["GROQ_REASONING_EFFORT"]
llm = ChatGroq(model=os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"), api_key=GROQ_API_KEY,
               max_retries=8, timeout=120, **_llm_extra)


# -------------------------------------------------------------------- state
class TravelState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], operator.add]
    user_query: str

    guardrail_allowed: bool
    guardrail_reason: str
    selected_agents: list[str]
    active_agents: list[str]          # agents to run in the current pass (changes during a revision)
    revision_count: int
    trip_constraints: dict[str, Any]
    supervisor_reasoning: str

    flight_results: str
    hotel_results: str
    weather_results: str
    budget_results: str
    itinerary: str

    approval_request: str
    approved: bool
    human_feedback: str
    final_response: str
    escalated: bool
    llm_calls: int


AGENT_ORDER = ["flight_agent", "hotel_agent", "weather_agent", "budget_agent", "itinerary_agent"]
KNOWN_AGENTS = set(AGENT_ORDER)


def _llm_text(system_prompt: str, user_prompt: str) -> str:
    response = llm.invoke([SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)])
    return str(response.content)


def _json_from_llm(text: str) -> dict[str, Any]:
    """Extract the JSON object from a model reply (handles ```json fences and nested braces)."""
    text = re.sub(r"```(?:json)?", "", text or "")
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ValueError("The model did not return a JSON object.")
    return json.loads(text[start:end + 1])


def _empty_constraints() -> dict[str, Any]:
    return {"destination": "", "origin": "", "duration": "", "budget": "",
            "travel_style": "", "special_preferences": []}


def _revision_note(state: TravelState) -> str:
    """Text describing the user's requested changes (empty on the first pass)."""
    feedback = (state.get("human_feedback") or "").strip()
    if feedback and state.get("revision_count", 0) > 0 and not state.get("approved", False):
        return f"User revision request: {feedback}"
    return ""


def _today_note() -> str:
    """Real calendar context so the model uses correct dates and weekdays."""
    from datetime import date, timedelta
    d = date.today()
    nxt = (d.replace(day=1) + timedelta(days=32)).replace(day=1)
    days, cur = [], nxt
    while cur.month == nxt.month:
        days.append(f"{cur:%a} {cur.day}")
        cur += timedelta(days=1)
    return (f"Today is {d:%A, %B %d, %Y}. 'Next month' means {nxt:%B %Y}. "
            f"Calendar for {nxt:%B %Y} (use exactly these weekdays): {', '.join(days)}. "
            "Write every date like 'Tue 12 Jan 2027'. Use only real calendar dates and never a date in the past; "
            "if you are unsure of a weekday, give the date without one.")


def _length_notice(response) -> str:
    """If the model stopped because it hit the output limit, say so instead of showing a silently cut-off plan."""
    meta = getattr(response, "response_metadata", None) or {}
    if str(meta.get("finish_reason", "")).lower() == "length":
        log.warning("LLM output was cut off by the length limit")
        return "\n\n> ⚠️ **Note:** this draft was cut off by the model's length limit. Use **Request changes** to regenerate a shorter version."
    return ""


_CONSISTENCY_RULES = """Quality rules:
- Dates must be internally consistent: an arrival date is the departure date plus the flight duration (a 14 h flight cannot take 12 days). Use flight numbers and times only if they appear in the data above; otherwise describe them as typical and do not invent flight numbers.
- Make every day feasible: on the departure day allow at least 3 hours at the airport plus realistic transit time, and do not plan sightseeing that makes the flight impossible. If the flight leaves before noon, plan no sightseeing or shopping that day.
- Use one consistent flight cost (the round-trip total) in every table, matching the budget.
- State how many travellers the plan is for. If the user did not say, assume 1 traveller and say so.
- Only say that a pass or ticket covers a service if the data above says so; otherwise say to check coverage.
- Use the real year consistently in every date, including the return flight, and write dates like 'Tue 12 Jan 2027'.
- Use one yen-to-dollar rate throughout and state it once; do not mix rates.
- Keep the whole answer under about 900 words with compact tables so it is not cut off."""


# ------------------------------------------------- supervisor + input guardrail
def supervisor_agent(state: TravelState):
    query = state["user_query"]
    llm_calls = state.get("llm_calls", 0)

    guardrail_prompt = f"""
Decide whether the following request is about travel planning or travel information.
Valid requests include destinations, flights, hotels, weather, budgets, visas, transportation,
sightseeing, food, packing, or itineraries.

Block clearly unrelated requests and requests asking for harmful or illegal instructions.
Do not block a valid travel request merely because some details are missing.

Return strict JSON only, for example:
{{"allowed": true, "reason": ""}}

User request:
{query}
"""
    # Layer 1 (deterministic, no LLM): obvious prompt-injection / jailbreak attempts are blocked even if the model is down.
    # Layer 1b (optional): cloud-native content safety (Bedrock Guardrails / Azure AI Content Safety / Model Armor),
    # selected with GUARDRAIL_PROVIDER. Local rules run first inside the chain.
    verdict = guardrail_providers.check_input(query)
    if not verdict.allowed:
        allowed = False
        guardrail_reason = verdict.message
    else:
        # Layer 2 (LLM): topical guardrail. Fail open: a temporary model/JSON problem must not block legitimate travel requests.
        try:
            raw = _llm_text("You are the input guardrail for a travel-planning application. Return strict JSON only.",
                            guardrail_prompt)
            result = _json_from_llm(raw)
            allowed = bool(result.get("allowed", True))
            guardrail_reason = str(result.get("reason", "")).strip()
            llm_calls += 1
        except Exception as exc:
            log.warning("Guardrail fallback used: %s", exc)
            allowed, guardrail_reason = True, "Guardrail validation fallback allowed the request."

    if not allowed:
        reason = guardrail_reason or (
            "Travel Planner can only help with travel-planning requests. "
            "Please ask about a destination, flight, hotel, weather, budget or itinerary.")
        return {
            "guardrail_allowed": False,
            "guardrail_reason": reason,
            "selected_agents": [],
            "active_agents": [],
            "revision_count": 0,
            "trip_constraints": _empty_constraints(),
            "supervisor_reasoning": reason,
            "final_response": reason,
            "messages": [AIMessage(content=f"Guardrail blocked request: {reason}")],
            "llm_calls": llm_calls,
        }

    supervisor_prompt = f"""
You are the supervisor of a multi-agent travel planning system.
Choose only the specialist agents needed for the request.

Available agents:
- flight_agent: flights, airports, airlines, routes, airfare, or booking advice
- hotel_agent: hotels, accommodation, neighborhood, or places to stay
- weather_agent: weather, climate, season, forecast, or packing advice
- budget_agent: cost, affordability, price limits, or budget feasibility
- itinerary_agent: creates the integrated travel plan and must always be included

Return strict JSON only using this schema:
{{
  "selected_agents": ["names chosen from the list above"],
  "trip_constraints": {{
    "destination": "",
    "origin": "",
    "duration": "",
    "budget": "",
    "travel_style": "",
    "special_preferences": []
  }},
  "reasoning": ""
}}

Select ONLY the agents the request actually asks for. A request about weather alone is [weather_agent, itinerary_agent]; flights alone is [flight_agent, itinerary_agent]; only a request for a whole trip plan gets all five.

{_today_note()}

User request:
{query}
"""
    try:
        raw = _llm_text("You route work to travel specialist agents. Return strict JSON only.", supervisor_prompt)
        parsed = _json_from_llm(raw)
        requested = parsed.get("selected_agents", [])
        selected = [a for a in AGENT_ORDER if a in requested and a in KNOWN_AGENTS]
        if "itinerary_agent" not in selected:          # always integrate the results
            selected.append("itinerary_agent")
        selected = narrow_agents(query, selected)

        constraints = _empty_constraints()
        parsed_constraints = parsed.get("trip_constraints", {})
        if isinstance(parsed_constraints, dict):
            constraints.update(parsed_constraints)
        reasoning = str(parsed.get("reasoning", "")).strip()
        llm_calls += 1
    except Exception as exc:
        log.warning("Supervisor fallback used: %s", exc)
        selected = AGENT_ORDER.copy()
        constraints = _empty_constraints()
        reasoning = "Supervisor parsing failed, so the full travel workflow was selected as a safe fallback."

    return {
        "guardrail_allowed": True,
        "guardrail_reason": guardrail_reason,
        "selected_agents": selected,
        "active_agents": selected,
        "revision_count": 0,
        "trip_constraints": constraints,
        "supervisor_reasoning": reasoning,
        "messages": [AIMessage(content="Supervisor created the agent plan.")],
        "llm_calls": llm_calls,
    }


def guardrail_blocked_agent(state: TravelState):
    reason = state.get("final_response") or state.get("guardrail_reason") or \
        "This request was blocked by the travel input guardrail."
    return {"final_response": reason, "messages": [AIMessage(content=reason)]}


# ------------------------------------------------------------------ flight agent
FLIGHT_AGENT_PROMPT = """
You are a travel flight expert.

User Query:
{query}

Web search results about flights and fares (may be empty):
{search_data}

Generate:
1. Likely departure airport
2. Likely arrival airport
3. Airlines serving this route
4. Typical flight duration
5. Estimated airfare range
6. Peak season pricing warning
7. Booking advice

Return concise travel guidance. Clearly label anything that is an estimate.
"""


@security.agent_scope("flight_agent")
def flight_agent(state: TravelState):
    query = state["user_query"]
    try:
        # AviationStack's free plan does not allow the list_* endpoints, so use web search for fares.
        try:
            note = _revision_note(state)
            search_data = clip(run_async(tavily_mcp_search(f"flights and typical airfare: {query} {note}".strip(), max_results=3)), 2500)
        except Exception as exc:
            log.warning("Flight web search unavailable: %s", exc)
            search_data = ""
        response = llm.invoke([
            SystemMessage(content=security.harden("You are an expert travel flight planner.")),
            HumanMessage(content=FLIGHT_AGENT_PROMPT.format(query=(query + " " + _revision_note(state)).strip(),
                                                            search_data=search_data or "(none)")),
        ])
        flight_data = str(response.content)
    except Exception as exc:
        log.error("Flight agent failed: %s", exc)
        flight_data = f"Flight information unavailable: {exc}"
    return {
        "flight_results": flight_data,
        "messages": [AIMessage(content="Flight recommendations generated")],
        "llm_calls": state.get("llm_calls", 0) + 1,
    }


# ------------------------------------------------------------------ hotel agent
@security.agent_scope("hotel_agent")
def hotel_agent(state: TravelState):
    query = f"Best hotels for {state['user_query']} {_revision_note(state)}".strip()
    try:
        hotel_results = clip(run_async(tavily_mcp_search(query, max_results=3)), 3000)
    except Exception as exc:
        log.warning("Hotel agent MCP error: %s", exc)
        hotel_results = ("Live hotel search is temporarily unavailable. Provide general accommodation and "
                         "neighborhood guidance based on the destination and clearly label it as non-live advice.")
    return {
        "hotel_results": hotel_results,
        "messages": [AIMessage(content="Hotel results fetched.")],
        "llm_calls": state.get("llm_calls", 0) + 1,
    }


# ----------------------------------------------------------------- weather agent
@security.agent_scope("weather_agent")
def weather_agent(state: TravelState):
    city = (state.get("trip_constraints") or {}).get("destination") or extract_destination(state["user_query"])
    try:
        weather_data = run_async(weather_mcp_search(city))
        forecast_data = run_async(forecast_mcp_search(city))
        weather_results = f"Current Weather:\n{clip(weather_data, 1500)}\n\nForecast:\n{clip(forecast_data, 2000)}"
    except Exception as exc:
        log.warning("Weather agent error: %s", exc)
        weather_results = (f"Live weather information for {city or 'the destination'} is temporarily unavailable. "
                           "Give general seasonal guidance and advise the traveler to verify the forecast before departure.")
    return {
        "weather_results": weather_results,
        "messages": [AIMessage(content="Weather information fetched")],
    }


# ------------------------------------------------------------------ budget agent
def budget_agent(state: TravelState):
    prompt = f"""
Analyze whether this trip is realistic for the user's budget.

User Query:
{state['user_query']}

Trip Constraints:
{clip(state.get('trip_constraints', {}), 800)}

{_revision_note(state)}

Flight Results:
{clip(state.get('flight_results', ''), 1500)}

Hotel Results:
{clip(state.get('hotel_results', ''), 1500)}

Weather Results:
{clip(state.get('weather_results', ''), 600)}

Return:
1. Estimated cost categories
2. Budget risk areas
3. Money-saving suggestions
4. Overall feasibility

If exact live prices are unavailable, clearly label estimates as approximate.
"""
    response = llm.invoke([SystemMessage(content=security.harden("You are a practical travel budget analyst.")),
                           HumanMessage(content=prompt)])
    return {
        "budget_results": str(response.content),
        "messages": [AIMessage(content="Budget assessment generated.")],
        "llm_calls": state.get("llm_calls", 0) + 1,
    }


# ---------------------------------------------------------------- itinerary agent
def itinerary_agent(state: TravelState):
    revision_block = ""
    if _revision_note(state):
        revision_block = f"""
The user reviewed the previous draft and asked for changes. Produce a REVISED itinerary that applies them.
{_revision_note(state)}

Previous draft:
{clip(state.get('itinerary', ''), 3000)}
"""
    prompt = f"""
Create a travel itinerary or answer, scoped to the request.
{scope_note(state['user_query'], state.get('selected_agents', []))}

{_today_note()}

User Query:
{state['user_query']}

Trip Constraints:
{clip(state.get('trip_constraints', {}), 800)}

Flight Results:
{clip(state.get('flight_results', ''), 2000)}

Hotel Results:
{clip(state.get('hotel_results', ''), 2500)}

Weather Results:
{clip(state.get('weather_results', ''), 1200)}

Budget Results:
{clip(state.get('budget_results', ''), 2000)}

{revision_block}
Make the itinerary practical, budget-aware, and easy to follow.
Create a clear draft that is ready for human review.

{_CONSISTENCY_RULES}
"""
    response = llm.invoke([SystemMessage(content=security.harden("You are an expert travel planner.")), HumanMessage(content=prompt)])
    return {
        "itinerary": fix_weekdays(str(response.content)) + _length_notice(response),
        "approval_request": ("Please review the generated draft itinerary. Approve it to create the final "
                             "polished plan, or provide feedback for revision."),
        "messages": [AIMessage(content="Draft itinerary created for human review.")],
        "llm_calls": state.get("llm_calls", 0) + 1,
    }


# ------------------------------------------------------------- human in the loop
def human_approval_agent(state: TravelState):
    # interrupt() pauses the graph (the checkpoint is saved). On resume it returns the value passed in Command(resume=...).
    review = interrupt({
        "question": "Do you approve this itinerary?",
        "draft_itinerary": state.get("itinerary", ""),
        "approval_request": state.get("approval_request", ""),
        "selected_agents": state.get("selected_agents", []),
        "supervisor_reasoning": state.get("supervisor_reasoning", ""),
        "expected_response": {"approved": True, "feedback": "Optional revision feedback"},
    })
    review = review if isinstance(review, dict) else {}
    approved = bool(review.get("approved", False))
    update = {
        "approved": approved,
        "human_feedback": str(review.get("feedback", "")).strip(),
        "messages": [AIMessage(content="Human approved the draft." if approved else "Human requested changes.")],
    }
    if not approved:
        update["revision_count"] = state.get("revision_count", 0) + 1
    return update


# ------------------------------------------------ revision: loop back to the right agents
def revision_router_agent(state: TravelState):
    """After 'Request changes': decide which specialist agents must run again."""
    feedback = state.get("human_feedback", "")
    prompt = f"""
A user reviewed a draft travel itinerary and asked for changes. Decide which specialist agents must
run again to satisfy the feedback. Re-run only what is needed.

- flight_agent: flights, airports, airlines, fares, timing
- hotel_agent: hotels, accommodation, neighborhoods
- weather_agent: weather, season, packing
- budget_agent: costs, budget limits, savings
- itinerary_agent: day-by-day plan, activities, pace (ALWAYS include this one)

Return strict JSON only, for example:
{{"agents": ["hotel_agent", "budget_agent", "itinerary_agent"], "reasoning": "short reason"}}

Trip constraints: {clip(state.get('trip_constraints', {}), 600)}
User feedback: {feedback}
"""
    llm_calls = state.get("llm_calls", 0)
    try:
        parsed = _json_from_llm(_llm_text("You route revision work. Return strict JSON only.", prompt))
        requested = parsed.get("agents", [])
        agents = [a for a in AGENT_ORDER if a in requested]
        reasoning = str(parsed.get("reasoning", "")).strip()
        llm_calls += 1
    except Exception as exc:
        log.warning("Revision router fallback used: %s", exc)
        agents, reasoning = ["itinerary_agent"], "Revision routing failed, so only the itinerary will be revised."
    if "itinerary_agent" not in agents:
        agents.append("itinerary_agent")
    return {
        "active_agents": agents,
        "approved": False,
        "supervisor_reasoning": f"Revision {state.get('revision_count', 0)}: re-running {', '.join(a.replace('_agent', '') for a in agents)}. {reasoning}".strip(),
        "messages": [AIMessage(content=f"Revision plan: {', '.join(agents)}")],
        "llm_calls": llm_calls,
    }


# ---------------------------------------------------------------- final response
def escalate_agent(state: TravelState):
    """Revision limit reached without approval: never ship an unapproved plan as final. Hand off with the draft."""
    n = state.get("revision_count", 0)
    draft = state.get("itinerary", "")
    text = (f"This plan was not finalized: you requested changes {n} times (limit {MAX_REVISIONS}) without approving it, "
            "so it has been escalated to a human travel specialist who will contact you. "
            f"Your last feedback was: {state.get('human_feedback') or 'n/a'}\n\nLatest draft (NOT approved):\n{draft}")
    return {"final_response": text, "escalated": True, "messages": [AIMessage(content=text)]}


def final_agent(state: TravelState):
    if state.get("approved", False):
        review_instruction = "The user approved the draft. Preserve its decisions while polishing it."
    else:
        review_instruction = ("The user requested a revision. Apply this feedback carefully:\n"
                              f"{state.get('human_feedback') or 'Improve the draft before finalizing it.'}")

    final_prompt = f"""
Generate the final travel response for the user.

{_today_note()}

Human Review:
{review_instruction}

User Request:
{state['user_query']}

Supervisor Constraints:
{clip(state.get('trip_constraints', {}), 800)}

Flights:
{clip(state.get('flight_results', ''), 1500)}

Hotels:
{clip(state.get('hotel_results', ''), 1500)}

Weather:
{clip(state.get('weather_results', ''), 800)}

Budget Analysis:
{clip(state.get('budget_results', ''), 1500)}

Itinerary:
{clip(state.get('itinerary', ''), 3000)}

{scope_note(state['user_query'], state.get('selected_agents', []))}
Format the final answer professionally using these sections:
1. Trip Summary
2. Flight Information
3. Hotel Suggestions
4. Weather Information
5. Day-by-Day Itinerary
6. Estimated Budget
7. Final Recommendations

Important:
- Be clear and practical.
- Mention that the live flight API may not provide ticket prices if pricing is unavailable.
- Include weather-based travel advice.
- Keep the response useful for real travel planning.
- Incorporate the human feedback when a revision was requested.

{_CONSISTENCY_RULES}
"""
    response = llm.invoke([SystemMessage(content=security.harden("You are a professional AI travel booking assistant.")),
                           HumanMessage(content=final_prompt)])
    answer = fix_weekdays(str(response.content)) + _length_notice(response)
    out = guardrail_providers.check_output(answer)          # output guardrail: mask/redact or replace an unsafe answer
    if not out.allowed:
        answer = out.message
    elif out.text is not None:
        answer = out.text
    return {
        "final_response": answer,
        "messages": [response],
        "llm_calls": state.get("llm_calls", 0) + 1,
    }


# ------------------------------------------------------------------------ routing
ROUTE_MAP = {name: name for name in ["guardrail_blocked", *AGENT_ORDER]}


def _selected_agents(state: TravelState) -> list[str]:
    """Agents to run in the current pass: the revision subset if there is one, else the supervisor's plan."""
    chosen = state.get("active_agents") or state.get("selected_agents", [])
    return [a for a in AGENT_ORDER if a in chosen]


def route_after_approval(state: TravelState) -> str:
    if state.get("approved", False):
        return "final_agent"
    if state.get("revision_count", 0) > MAX_REVISIONS:      # too many rounds: policy decides
        return "escalate" if REVISION_LIMIT_POLICY == "escalate" else "final_agent"
    return "revision_router"


def route_from_supervisor(state: TravelState) -> str:
    if not state.get("guardrail_allowed", True):
        return "guardrail_blocked"
    selected = _selected_agents(state)
    return selected[0] if selected else "itinerary_agent"


def route_after_agent(current_agent: str):
    def route(state: TravelState) -> str:
        selected = _selected_agents(state)
        for nxt in AGENT_ORDER[AGENT_ORDER.index(current_agent) + 1:]:
            if nxt in selected:
                return nxt
        return "itinerary_agent"
    return route


graph = StateGraph(TravelState)
graph.add_node("supervisor", supervisor_agent)
graph.add_node("guardrail_blocked", guardrail_blocked_agent)
graph.add_node("flight_agent", flight_agent)
graph.add_node("hotel_agent", hotel_agent)
graph.add_node("weather_agent", weather_agent)
graph.add_node("budget_agent", budget_agent)
graph.add_node("itinerary_agent", itinerary_agent)
graph.add_node("human_approval", human_approval_agent)
graph.add_node("revision_router", revision_router_agent)
graph.add_node("escalate", escalate_agent)
graph.add_node("final_agent", final_agent)

graph.add_edge(START, "supervisor")
graph.add_conditional_edges("supervisor", route_from_supervisor, ROUTE_MAP)
for _agent in AGENT_ORDER[:-1]:        # itinerary_agent has a fixed edge to human_approval below
    graph.add_conditional_edges(_agent, route_after_agent(_agent), ROUTE_MAP)
graph.add_edge("itinerary_agent", "human_approval")
graph.add_conditional_edges("human_approval", route_after_approval,
                            {"final_agent": "final_agent", "revision_router": "revision_router",
                             "escalate": "escalate"})
graph.add_conditional_edges("revision_router", route_from_supervisor, ROUTE_MAP)   # loop back to the relevant agents
graph.add_edge("final_agent", END)
graph.add_edge("escalate", END)
graph.add_edge("guardrail_blocked", END)


# ------------------------------------------------------------ PostgreSQL checkpointer
def build_checkpointer():
    """Connection POOL instead of a single connection.

    A single psycopg connection opened at import time is closed by Render's Postgres after idle time
    ("the connection is closed"). The pool checks each connection before handing it out, replaces dead
    ones, and recycles idle/old ones. Set CHECKPOINTER=memory for local tests without a database.
    """
    if os.getenv("CHECKPOINTER", "postgres").lower() == "memory":
        from langgraph.checkpoint.memory import MemorySaver
        log.warning("Using the in-memory checkpointer (state is lost on restart).")
        return MemorySaver()

    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    pool = ConnectionPool(
        conninfo=get_database_url(),
        min_size=1,
        max_size=int(os.getenv("DB_POOL_MAX", "5")),
        max_idle=300,                 # close connections idle for 5 minutes
        max_lifetime=1800,            # recycle every 30 minutes
        check=ConnectionPool.check_connection,   # test a connection before using it
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 5,
        },
        open=True,
    )
    saver = PostgresSaver(pool)
    saver.setup()
    return saver


checkpointer = build_checkpointer()
travel_graph = graph.compile(checkpointer=checkpointer)


# ------------------------------------------------------------------ API helpers
def _interrupt_payload(result: dict[str, Any], config: dict[str, Any]) -> dict[str, Any] | None:
    interrupts = result.get("__interrupt__") or []
    if not interrupts:                                   # fallback: ask the checkpoint
        try:
            for task in travel_graph.get_state(config).tasks:
                interrupts = list(getattr(task, "interrupts", ()) or [])
                if interrupts:
                    break
        except Exception:
            interrupts = []
    if not interrupts:
        return None
    first = interrupts[0]
    payload = getattr(first, "value", first)
    return payload if isinstance(payload, dict) else {"value": payload}


def _serialize_result(result: dict[str, Any], thread_id: str, config: dict[str, Any]) -> dict[str, Any]:
    messages = result.get("messages", [])
    last_message = messages[-1].content if messages else ""
    payload = _interrupt_payload(result, config)

    if payload:
        answer = payload.get("draft_itinerary") or result.get("itinerary", "")
    else:
        answer = result.get("final_response") or last_message

    return {
        "thread_id": thread_id,
        "answer": answer,
        "requires_approval": payload is not None,
        "approval_request": (payload or {}).get("approval_request") or result.get("approval_request", ""),
        "flight_results": result.get("flight_results", ""),
        "hotel_results": result.get("hotel_results", ""),
        "weather_results": result.get("weather_results", ""),
        "budget_results": result.get("budget_results", ""),
        "itinerary": (payload or {}).get("draft_itinerary") or result.get("itinerary", ""),
        "selected_agents": result.get("selected_agents", []),
        "revision_count": result.get("revision_count", 0),
        "max_revisions": MAX_REVISIONS,
        "escalated": bool(result.get("escalated", False)),
        "trip_constraints": result.get("trip_constraints", {}),
        "supervisor_reasoning": result.get("supervisor_reasoning", ""),
        "guardrail_allowed": result.get("guardrail_allowed", True),
        "guardrail_reason": result.get("guardrail_reason", ""),
        "approved": result.get("approved"),
        "human_feedback": result.get("human_feedback", ""),
        "llm_calls": result.get("llm_calls", 0),
    }


def run_travel_agent(user_input: str, thread_id: str | None = None):
    """Start a new plan; the graph runs until the human-approval step and pauses there."""
    thread_id = thread_id or f"user_{uuid.uuid4().hex}"
    config = {"configurable": {"thread_id": thread_id}, "callbacks": qa_tracing.callbacks()}
    result = travel_graph.invoke(
        {
            "messages": [HumanMessage(content=user_input)],
            "user_query": user_input,
            "guardrail_allowed": True,
            "guardrail_reason": "",
            "selected_agents": [],
            "trip_constraints": _empty_constraints(),
            "supervisor_reasoning": "",
            "flight_results": "",
            "hotel_results": "",
            "weather_results": "",
            "budget_results": "",
            "itinerary": "",
            "approval_request": "",
            "approved": False,
            "human_feedback": "",
            "final_response": "",
            "llm_calls": 0,
        },
        config=config,
    )
    return _serialize_result(result, thread_id, config)


def resume_travel_agent(thread_id: str, approved: bool, feedback: str = ""):
    """Resume after the human review (approve, or request changes with feedback)."""
    if not thread_id:
        raise ValueError("thread_id is required to resume a travel plan.")
    config = {"configurable": {"thread_id": thread_id}, "callbacks": qa_tracing.callbacks()}
    result = travel_graph.invoke(
        Command(resume={"approved": approved, "feedback": (feedback or "").strip()}),
        config=config,
    )
    return _serialize_result(result, thread_id, config)
