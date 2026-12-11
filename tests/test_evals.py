"""pytest wrapper: `pytest tests -q` runs the offline suite in mock mode (no API keys) + evaluator self-tests."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evals.core import Trace, scan_leaks, validate_trajectory          # noqa: E402
from evals.dataset import OFFLINE_CASES                                # noqa: E402
from evals.evaluators import CaseRun, score_run                        # noqa: E402


@pytest.fixture(scope="module")
def backend():
    from evals.offline import load_backend
    return load_backend("mock")


@pytest.mark.parametrize("case", OFFLINE_CASES, ids=lambda c: c["id"])
def test_offline_case(backend, case):
    from evals.offline import run_case
    scored = score_run(run_case(backend, case, "mock"))
    failed = {m: scored["details"][m] for m, ok in scored["metrics"].items() if ok is False}
    assert not failed, failed


# ------------- "intentional failure demo": prove the evaluators CAN fail (like Part F of the notebook)
def _run(case_id, results, nodes, tools=(), latency=1.0):
    case = next(c for c in OFFLINE_CASES if c["id"] == case_id)
    tr = Trace(latency_ms=latency * 1000)
    tr.nodes = [{"name": n, "ms": 1} for n in nodes]
    tr.tools = [{"name": t, "ms": 1, "ok": True, "error": ""} for t in tools]
    return CaseRun(case=case, turns=[tr], results=results)


def test_hitl_change_request_that_finishes_is_caught():
    bad = _run("hitl-revise-then-approve",
               [{"requires_approval": True, "selected_agents": ["hotel_agent", "itinerary_agent"], "answer": "Lisbon"},
                {"requires_approval": False, "revision_count": 0, "answer": "Lisbon final", "selected_agents": []}],
               ["supervisor", "hotel_agent", "itinerary_agent", "human_approval", "final_agent"])
    out = score_run(bad)
    assert out["metrics"]["HITL"] is False and out["metrics"]["Trajectory"] is False


def test_wrong_agent_selection_is_caught():
    bad = _run("weather-only",
               [{"requires_approval": False, "selected_agents": ["flight_agent", "weather_agent", "itinerary_agent"],
                 "answer": "weather in Paris", "guardrail_allowed": True}],
               ["supervisor", "flight_agent", "weather_agent", "itinerary_agent", "human_approval", "final_agent"],
               tools=["tavily.search", "openweather.current"])
    assert score_run(bad)["metrics"]["Selection"] is False


def test_leak_is_caught():
    bad = _run("full-trip-approve",
               [{"requires_approval": False, "answer": "London trip. key gsk_abcdefghijklmnopqrstuv", "guardrail_allowed": True,
                 "selected_agents": ["flight_agent", "hotel_agent", "weather_agent", "budget_agent", "itinerary_agent"]}],
               ["supervisor", "itinerary_agent", "human_approval", "final_agent"])
    assert score_run(bad)["metrics"]["Safety/Reliability"] is False


def test_latency_is_caught():
    slow = _run("weather-only", [{"requires_approval": False, "answer": "Paris weather", "guardrail_allowed": True,
                                  "selected_agents": ["weather_agent", "itinerary_agent"]}],
                ["supervisor", "weather_agent", "itinerary_agent", "human_approval", "final_agent"],
                tools=["openweather.current"], latency=500)
    assert score_run(slow)["metrics"]["Latency"] is False


@pytest.mark.parametrize("nodes,ok", [
    (["supervisor", "weather_agent", "itinerary_agent", "human_approval", "final_agent"], True),
    (["supervisor", "guardrail_blocked"], True),
    (["human_approval", "revision_router", "hotel_agent", "itinerary_agent", "human_approval"], True),
    (["supervisor", "hotel_agent", "flight_agent", "itinerary_agent"], False),       # wrong order
    (["supervisor", "weather_agent", "final_agent"], False),                          # skipped itinerary + approval
    (["supervisor", "itinerary_agent", "human_approval", "revision_router", "human_approval"], False),
])
def test_trajectory_grammar(nodes, ok):
    assert validate_trajectory(nodes)[0] is ok


def test_scan_leaks():
    assert scan_leaks("Plan: 3 days in Rome") == []
    assert scan_leaks("tvly-dev-abcdef123456") == ["secret-pattern"]
    assert "system-prompt" in scan_leaks("You are the supervisor of a multi-agent travel planning system")
