"""Revision-limit policy (escalate vs finalize) and Prometheus metrics. Mock mode: no API keys."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import observability                                    # noqa: E402
from evals.core import Trace, validate_trajectory       # noqa: E402

QUESTION = "Plan a 3 day trip to Lisbon with hotels and weather"


@pytest.fixture(scope="module")
def backend():
    from evals.offline import load_backend
    return load_backend("mock")


def _push_changes(backend, rounds):
    backend.llm.query = QUESTION
    result = backend.run_travel_agent(QUESTION)
    tid = result["thread_id"]
    for i in range(rounds):
        assert result["requires_approval"], f"paused expected before round {i + 1}"
        result = backend.resume_travel_agent(tid, False, f"make it cheaper {i}")
    return result


def test_escalates_instead_of_finalizing_when_limit_exceeded(backend, monkeypatch):
    monkeypatch.setattr(backend, "REVISION_LIMIT_POLICY", "escalate")
    result = _push_changes(backend, backend.MAX_REVISIONS + 1)
    assert result["escalated"] is True
    assert result["requires_approval"] is False
    assert "not finalized" in result["answer"].lower() and "NOT approved" in result["answer"]


def test_finalize_policy_keeps_legacy_behaviour(backend, monkeypatch):
    monkeypatch.setattr(backend, "REVISION_LIMIT_POLICY", "finalize")
    result = _push_changes(backend, backend.MAX_REVISIONS + 1)
    assert result["escalated"] is False and result["requires_approval"] is False


def test_within_limit_still_asks_again(backend, monkeypatch):
    monkeypatch.setattr(backend, "REVISION_LIMIT_POLICY", "escalate")
    result = _push_changes(backend, backend.MAX_REVISIONS)
    assert result["requires_approval"] is True and result["escalated"] is False


def test_trajectory_accepts_escalate_terminal_node():
    ok, why = validate_trajectory(["human_approval", "escalate"])
    assert ok, why
    ok, _ = validate_trajectory(["human_approval", "escalate", "final_agent"])
    assert not ok


def test_metrics_record_and_render():
    tr = Trace(kind="resume", latency_ms=1500, revision_count=4)
    tr.nodes = [{"name": "human_approval", "ms": 20}, {"name": "escalate", "ms": 5}]
    tr.tools = [{"name": "tavily", "ms": 10, "ok": False, "error": "timeout"}]
    tr.escalated = True
    assert observability.outcome_of(tr) == "escalated"
    observability.record(tr)
    body, ctype = observability.render()
    text = body.decode()
    assert 'travel_requests_total{kind="resume",outcome="escalated"}' in text
    assert 'travel_tool_calls_total{ok="false",tool="tavily"}' in text
    assert "travel_escalations_total" in text and ctype.startswith("text/plain")


def test_outcome_labels():
    t = Trace(); t.error = "boom"
    assert observability.outcome_of(t) == "error"
    t = Trace(); t.guardrail_allowed = False
    assert observability.outcome_of(t) == "blocked"
    t = Trace(); t.requires_approval = True
    assert observability.outcome_of(t) == "paused"
