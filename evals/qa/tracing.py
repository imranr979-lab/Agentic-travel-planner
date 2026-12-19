"""Production tracing backends for LLM-specific views (prompts, completions, token usage, tool calls).

Everything here is OFF unless its environment variable is set, and each backend is imported lazily.

  PHOENIX_COLLECTOR_ENDPOINT  Arize Phoenix OTLP/HTTP endpoint, e.g. http://phoenix:6006/v1/traces
  PHOENIX_API_KEY             sent as a header (Phoenix Cloud); omit for a self-hosted, unauthenticated collector
  OPIK_API_KEY or OPIK_URL_OVERRIDE   Comet Opik cloud / self-hosted
  TRULENS_ENABLE=1            wrap the graph with TruGraph (records to a local SQLite TruLens database)

PRIVACY: these backends receive prompts and model answers, which may include personal data. Send them only to a
collector you control (self-hosted Phoenix / Opik) or one your data-processing terms cover.
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger("travel_planner.qa_tracing")


def attach_phoenix(provider, exporter=None) -> bool:
    """Add a Phoenix exporter to an existing OpenTelemetry TracerProvider and instrument LangChain/LangGraph."""
    endpoint = os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "")
    if not endpoint and exporter is None:
        return False
    try:
        from openinference.instrumentation.langchain import LangChainInstrumentor
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
        if exporter is None:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            key = os.getenv("PHOENIX_API_KEY", "")
            exporter = OTLPSpanExporter(endpoint=endpoint, headers={"authorization": f"Bearer {key}"} if key else None)
            provider.add_span_processor(BatchSpanProcessor(exporter))
        else:
            provider.add_span_processor(SimpleSpanProcessor(exporter))     # tests pass an in-memory exporter
        LangChainInstrumentor().instrument(tracer_provider=provider, skip_dep_check=True)
        return True
    except Exception as exc:
        log.warning("Phoenix tracing not enabled: %s", exc)
        return False


def callbacks() -> list:
    """LangChain callback handlers to add to every graph run (Opik)."""
    out = []
    if os.getenv("OPIK_API_KEY") or os.getenv("OPIK_URL_OVERRIDE"):
        try:
            from opik.integrations.langchain import OpikTracer
            out.append(OpikTracer(tags=["travel-planner"]))
        except Exception as exc:
            log.warning("Opik tracing not enabled: %s", exc)
    return out


def wrap_trulens(graph, app_name: str = "travel-planner"):
    """Return a TruGraph around a compiled LangGraph (records to TruLens' local database)."""
    from trulens.apps.langgraph import TruGraph
    from trulens.core import TruSession
    TruSession()
    return TruGraph(graph, app_name=app_name)
