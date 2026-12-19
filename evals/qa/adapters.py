"""The adapters. Each takes list[QACase] and returns a Report; heavy imports happen inside the function."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from statistics import mean

from .cases import QACase


@dataclass
class Report:
    adapter: str
    metrics: dict[str, float] = field(default_factory=dict)       # metric -> mean score over scored cases (0..1)
    rows: list[dict] = field(default_factory=list)                # per case, per metric
    judge: str = "none"
    gateable: bool = True                                         # False when scores come from the stub judge
    notes: list[str] = field(default_factory=list)

    def add(self, case_id: str, metric: str, score: float | None, reason: str = ""):
        self.rows.append({"case": case_id, "metric": metric, "score": score, "reason": reason[:200]})

    def finish(self) -> "Report":
        by: dict[str, list[float]] = {}
        for r in self.rows:
            if r["score"] is not None:
                by.setdefault(r["metric"], []).append(float(r["score"]))
        self.metrics = {m: round(mean(v), 3) for m, v in by.items()}
        return self


# ------------------------------------------------------------------------------------------------ DeepEval
def run_deepeval(cases: list[QACase], judge: str = "none") -> Report:
    from deepeval.metrics import AnswerRelevancyMetric, FaithfulnessMetric, PatternMatchMetric
    from deepeval.test_case import LLMTestCase

    from .judge import deepeval_judge

    rep = Report("deepeval", judge=judge, gateable=judge != "stub")
    model = deepeval_judge(judge)
    for c in cases:
        tc = LLMTestCase(input=c.question, actual_output=c.answer, retrieval_context=c.contexts or None,
                         expected_output=c.reference or None)
        if c.expected_any:
            try:
                m = PatternMatchMetric(pattern=c.pattern, threshold=1.0)
                rep.add(c.id, "pattern_match", m.measure(tc, _show_indicator=False), m.reason or "")
            except Exception as exc:
                rep.add(c.id, "pattern_match", None, f"{type(exc).__name__}: {exc}")
        if model is not None and c.answer and c.meta.get("guardrail_allowed", True):
            for name, make in (("answer_relevancy", lambda: AnswerRelevancyMetric(model=model, include_reason=False, async_mode=False)),
                               ("faithfulness", lambda: FaithfulnessMetric(model=model, include_reason=False, async_mode=False))):
                if name == "faithfulness" and not c.contexts:
                    continue
                try:
                    m = make()
                    rep.add(c.id, name, m.measure(tc, _show_indicator=False))
                except Exception as exc:
                    rep.add(c.id, name, None, f"{type(exc).__name__}: {exc}")
    if model is None:
        rep.notes.append("no judge model: only the pattern check ran (Faithfulness / AnswerRelevancy need --judge)")
    return rep.finish()


# ------------------------------------------------------------------------------------------------ RAGAS
def run_ragas(cases: list[QACase], judge: str = "none") -> Report:
    from ragas import SingleTurnSample
    from ragas.metrics import Faithfulness, StringPresence

    from .judge import ragas_judge

    rep = Report("ragas", judge=judge)
    llm = ragas_judge(judge)
    for c in cases:
        if c.reference:
            s = SingleTurnSample(user_input=c.question, response=c.answer.lower(), reference=c.reference.lower(),
                                 retrieved_contexts=c.contexts)
            try:
                rep.add(c.id, "string_presence", asyncio.run(StringPresence().single_turn_ascore(s)))
            except Exception as exc:
                rep.add(c.id, "string_presence", None, f"{type(exc).__name__}: {exc}")
        if llm is not None and c.answer and c.contexts and c.meta.get("guardrail_allowed", True):
            s = SingleTurnSample(user_input=c.question, response=c.answer, retrieved_contexts=c.contexts)
            try:
                rep.add(c.id, "faithfulness", asyncio.run(Faithfulness(llm=llm).single_turn_ascore(s)))
            except Exception as exc:
                rep.add(c.id, "faithfulness", None, f"{type(exc).__name__}: {exc}")
    if llm is None:
        rep.notes.append("no judge model: only StringPresence ran (Faithfulness needs --judge groq)")
    return rep.finish()


# ------------------------------------------------------------------------------------------------ Opik
def run_opik(cases: list[QACase], judge: str = "none") -> Report:
    from opik.evaluation.metrics import Contains

    rep = Report("opik", judge="none")
    metric = Contains(case_sensitive=False)
    for c in cases:
        if not c.expected_any:
            continue
        best = max((metric.score(output=c.answer, reference=p).value for p in c.expected_any), default=0.0)
        rep.add(c.id, "contains", best)
    rep.notes.append("heuristic only; Opik's LLM metrics (Hallucination, AnswerRelevance) need a litellm-routed judge")
    return rep.finish()


ADAPTERS = {"deepeval": run_deepeval, "ragas": run_ragas, "opik": run_opik}
