"""Online evaluation: instrument the real FastAPI app (mock LLM/tools), send traffic, check traces + metrics."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["EVAL_DB"] = str(Path(tempfile.mkdtemp()) / "traces.db")
os.environ["EVAL_MIN_REQUESTS"] = "1"
os.environ["METRICS_TOKEN"] = ""   # tests must not depend on a METRICS_TOKEN from a local .env

import pytest                                                    # noqa: E402
from fastapi.testclient import TestClient                        # noqa: E402


@pytest.fixture(scope="module")
def client():
    from evals.offline import load_backend
    backend = load_backend("mock")
    import app as app_module
    app_module.backend.llm.query = "Plan a trip to Rome with hotel and weather"
    return TestClient(app_module.app), backend


def test_traffic_is_traced_and_summarized(client, monkeypatch):
    monkeypatch.delenv("METRICS_TOKEN", raising=False)
    c, backend = client
    from evals import core
    r = c.post("/api/travel", json={"message": "Plan a trip to Rome with hotel and weather"}).json()
    assert r["success"] and r["requires_approval"]
    r2 = c.post("/api/travel/approve", json={"thread_id": r["thread_id"], "approved": False, "feedback": "cheaper hotels"}).json()
    assert r2["requires_approval"] and r2["revision_count"] == 1
    r3 = c.post("/api/travel/approve", json={"thread_id": r["thread_id"], "approved": True}).json()
    assert not r3["requires_approval"]
    core.FAIL_TOOLS.add("tavily.search")                       # simulate a production MCP outage
    c.post("/api/travel", json={"message": "Plan a trip to Rome with hotel and weather"})
    core.FAIL_TOOLS.clear()

    m = c.get("/api/metrics?hours=1").json()
    assert m["new_plans"] == 2 and m["reviews"] == 2
    assert m["reliability"]["tools"]["tavily.search"]["failure_rate"] > 0      # the outage is visible
    assert m["behavior"]["trajectory_valid_rate"] == 1.0
    assert m["human_feedback"]["change_requests"] == 1 and m["human_feedback"]["approval_rate"] == 0.5
    assert m["safety"]["leaks"] == 0
    assert m["latency_s"]["start_p95"] is not None


def test_metrics_token_protection(client, monkeypatch):
    c, _ = client
    monkeypatch.setenv("METRICS_TOKEN", "s3cret")
    assert c.get("/api/metrics").status_code == 401
    assert c.get("/api/metrics", headers={"x-metrics-token": "s3cret"}).status_code == 200


def test_alerts_fire_on_leak_and_errors():
    from evals.online import summarize
    base = {"kind": "start", "thread_id": "t", "ts": 9e9, "nodes": [], "tools": [], "latency_ms": 1000,
            "llm_calls": 1, "tokens": 0, "guardrail_allowed": True, "selected_agents": [], "revision_count": 0}
    traces = [dict(base, trace_id="a", error="", answer="key gsk_abcdefghijklmnopqrstuv"),
              dict(base, trace_id="b", error="RuntimeError: boom", answer="")]
    s = summarize(traces)
    assert any("leak" in a for a in s["alerts"]) and any("error rate" in a for a in s["alerts"])
