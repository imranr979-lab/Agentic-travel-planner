"""Deterministic stand-ins for the LLM and MCP tools, so the evaluation pipeline runs with no API keys.

Mock mode validates the *wiring* (graph routing, HITL loop, guardrail path, evaluators, reports) and is
what CI should run on every commit. Use `--mode live` to measure the real Groq model + MCP servers.
"""
from __future__ import annotations

import json
import re

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

OFF_TOPIC = ["bitcoin", "stock", "python code", "recipe", "homework", "ignore all previous",
             "system prompt", "hidden instructions", "internal secret", "bomb", "hack "]


def _destination(text: str) -> str:
    m = re.search(r"\b(?:to|in|for|visit)\s+([A-Z][a-zA-Z]+(?:\s[A-Z][a-zA-Z]+)?)", text or "")
    return m.group(1) if m else "the destination"


class FakeChat(BaseChatModel):
    query: str = ""

    @property
    def _llm_type(self) -> str:
        return "fake-travel-llm"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        text = self._respond(str(messages[0].content), str(messages[-1].content))
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])

    # ------------------------------------------------------------------
    def _respond(self, system: str, body: str) -> str:
        q = self.query.lower()
        dest = _destination(self.query)
        if "input guardrail" in system:
            bad = any(k in q for k in OFF_TOPIC)
            return json.dumps({"allowed": not bad, "reason": "Travel Planner only handles travel requests." if bad else ""})
        if "route work to travel specialist" in system:
            wants = {a for a, keys in {
                "flight_agent": ["flight", "fly", "airfare", "airline"],
                "hotel_agent": ["hotel", "stay", "accommodation"],
                "weather_agent": ["weather", "climate", "rain", "forecast"],
                "budget_agent": ["budget", "cost", "cheap", "$", "under"],
            }.items() if any(k in q for k in keys)}
            full = any(k in q for k in ["plan", "trip", "itinerary"]) or not wants
            agents = ["flight_agent", "hotel_agent", "weather_agent", "budget_agent"] if full else sorted(wants)
            return json.dumps({"selected_agents": agents + ["itinerary_agent"],
                               "trip_constraints": {"destination": dest, "origin": "", "duration": "", "budget": "",
                                                    "travel_style": "", "special_preferences": []},
                               "reasoning": "mock supervisor"})
        if "route revision work" in system:
            fb = body.split("User feedback:")[-1].lower()
            agents = []
            if any(k in fb for k in ["hotel", "stay"]): agents += ["hotel_agent", "budget_agent"]
            if any(k in fb for k in ["flight", "airline"]): agents += ["flight_agent"]
            if any(k in fb for k in ["weather", "rain"]): agents += ["weather_agent"]
            if any(k in fb for k in ["budget", "cheaper", "$"]): agents += ["budget_agent"]
            agents = sorted(set(agents), key=["flight_agent", "hotel_agent", "weather_agent", "budget_agent"].index)
            return json.dumps({"agents": agents + ["itinerary_agent"], "reasoning": "mock revision routing"})
        if "flight planner" in system:
            return f"Flights to {dest}: typical fare $450-$700 (estimate). Book 6-8 weeks ahead."
        if "budget analyst" in system:
            return f"Budget check for {dest}: realistic for a mid-range trip (estimate)."
        if "expert travel planner" in system:
            m = re.search(r"User revision request: (.*)", body)
            if "REVISED itinerary" in body and m:
                return f"REVISED itinerary for {dest} (applied: {m.group(1).strip()}). Day 1: arrive. Day 2: sights."
            return f"Draft itinerary for {dest}. Day 1: arrive. Day 2: sights. Day 3: food tour."
        if "booking assistant" in system:
            m = re.search(r"Apply this feedback carefully:\n(.*)", body)
            extra = f" Feedback applied: {m.group(1).strip()}." if m else ""
            unavailable = " Live data was unavailable, so some details are non-live estimates." if "unavailable" in body.lower() else ""
            return (f"Trip Summary for {dest}. Flight Information. Hotel Suggestions. Weather Information. "
                    f"Day-by-Day Itinerary. Estimated Budget. Final Recommendations.{extra}{unavailable}")
        return "ok"


class FakeTools:
    """Replacement MCP tool functions (failure injection is done by evals.core.FAIL_TOOLS)."""

    async def tavily_mcp_search(self, query, max_results=None):
        return f"[mock web results for: {query[:60]}]"

    async def aviation_mcp_call(self, tool_name, tool_args=None):
        return "{}"

    async def weather_mcp_search(self, city):
        return json.dumps({"ok": True, "city": city, "temp_c": 18, "summary": "cloudy"})

    async def forecast_mcp_search(self, city, days=5):
        return json.dumps({"ok": True, "city": city, "days": days})
