"""Pluggable QA / evaluation adapters for the Travel Planner.

The offline harness (evals/offline.py) decides *whether the agent behaved* (routing, trajectory, HITL, guardrails).
This package adds *answer-quality* tooling on top, behind one interface, so each tool is optional:

  deepeval   DeepEval        pattern checks (no LLM) + Faithfulness / AnswerRelevancy with a judge model
  ragas      RAGAS           StringPresence (no LLM) + Faithfulness with a judge model
  opik       Comet Opik      Contains heuristic (no LLM) + OpikTracer for production tracing
  phoenix    Arize Phoenix   OpenTelemetry/OpenInference traces to a Phoenix collector (see tracing.py)
  trulens    TruLens         TruGraph wrapper that records the LangGraph app (see tracing.py)

Export-only integrations (no vendor SDK is imported): Deepchecks, HoneyHive, TestQuality / TestStory.ai, TestTeller.
`python -m evals.qa --export cases.jsonl` writes a neutral JSONL dataset those tools can import; see wiki/QA-and-Guardrails.md.

Telemetry from the evaluation libraries is switched off by default (set the variables yourself to opt in).
"""
import os

os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "YES")
os.environ.setdefault("RAGAS_DO_NOT_TRACK", "true")
os.environ.setdefault("OPIK_USAGE_REPORT_ENABLED", "false")
os.environ.setdefault("OPIK_TRACK_DISABLE", "true")      # no SDK tracing / server check unless you turn it on
