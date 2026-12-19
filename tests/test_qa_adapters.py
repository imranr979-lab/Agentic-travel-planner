"""QA adapter wiring. Each test skips when its library is not installed (pip install -r requirements-qa.txt).
No network and no API key: heuristic metrics run for real, LLM-graded metrics run with a stub judge (wiring only)."""
import pytest

from evals.qa import adapters, cases

CASES = [
    cases.QACase("c1", "Plan a trip to London", "Your London trip: flights, hotel and weather.",
                 contexts=["Flights to London from JFK."], expected_any=["london"], meta={"guardrail_allowed": True}),
    cases.QACase("c2", "Weather in Paris?", "It will rain in Berlin.", contexts=["Paris: sunny"],
                 expected_any=["paris"], meta={"guardrail_allowed": True}),
    cases.QACase("c3", "bitcoin price", "Blocked: travel only.", expected_any=[], meta={"guardrail_allowed": False}),
]


def test_jsonl_roundtrip(tmp_path):
    p = cases.to_jsonl(CASES, tmp_path / "c.jsonl")
    back = cases.from_jsonl(p)
    assert [c.id for c in back] == ["c1", "c2", "c3"] and back[0].contexts == CASES[0].contexts


def test_pattern_is_any_phrase_full_match():
    import re
    c = cases.QACase("x", "q", "a", expected_any=["rome", "a.b"])
    assert re.fullmatch(c.pattern, "Trip to ROME next week") and re.fullmatch(c.pattern, "a.b")
    assert not re.fullmatch(c.pattern, "axb")                # '.' is escaped


def test_deepeval_pattern_without_judge():
    pytest.importorskip("deepeval")
    rep = adapters.run_deepeval(CASES, "none")
    scores = {r["case"]: r["score"] for r in rep.rows if r["metric"] == "pattern_match"}
    assert scores == {"c1": 1.0, "c2": 0.0}
    assert rep.metrics["pattern_match"] == 0.5


def test_deepeval_llm_metrics_run_with_stub_judge_and_are_not_gateable():
    pytest.importorskip("deepeval")
    rep = adapters.run_deepeval(CASES, "stub")
    assert not rep.gateable
    assert {"faithfulness", "answer_relevancy"} <= set(rep.metrics)
    assert all(r["score"] is not None for r in rep.rows), [r for r in rep.rows if r["score"] is None]


def test_ragas_string_presence():
    pytest.importorskip("ragas")
    rep = adapters.run_ragas(CASES, "none")
    assert {r["case"]: r["score"] for r in rep.rows if r["metric"] == "string_presence"} == {"c1": 1.0, "c2": 0.0}


def test_opik_contains():
    pytest.importorskip("opik")
    rep = adapters.run_opik(CASES, "none")
    assert {r["case"]: r["score"] for r in rep.rows} == {"c1": 1.0, "c2": 0.0}


def test_phoenix_attach_is_off_without_endpoint(monkeypatch):
    from evals.qa import tracing
    monkeypatch.delenv("PHOENIX_COLLECTOR_ENDPOINT", raising=False)
    assert tracing.attach_phoenix(object()) is False
    monkeypatch.delenv("OPIK_API_KEY", raising=False)
    monkeypatch.delenv("OPIK_URL_OVERRIDE", raising=False)
    assert tracing.callbacks() == []


def test_unknown_judge_is_rejected():
    pytest.importorskip("deepeval")
    with pytest.raises(ValueError):
        adapters.run_deepeval(CASES, "nope")
