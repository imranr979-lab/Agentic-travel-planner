"""Prometheus metrics + optional OpenTelemetry tracing for the Travel Planner.

Why this file exists: the project already had LangSmith-free custom traces (evals/online.py) and a JSON
`/api/metrics`. Operations teams run Prometheus/Grafana/OTel, so this module exposes the SAME facts in those formats.

* Metrics (Prometheus text at GET /metrics, same X-Metrics-Token protection as /api/metrics):
    travel_requests_total{kind,outcome}          outcome = ok | error | blocked | paused | escalated
    travel_request_seconds{kind}                 histogram (end-to-end latency)
    travel_node_seconds{node}                    histogram (per LangGraph node)
    travel_tool_calls_total{tool,ok}             MCP tool calls and failures
    travel_llm_calls_total / travel_llm_tokens_total
    travel_revisions{...}                        histogram of revision_count at request end
    travel_escalations_total                     revision-limit escalations (policy=escalate)
    travel_llm_cost_usd_total                    ESTIMATED spend: tokens x LLM_USD_PER_1M_TOKENS (0 until you set a price)
    travel_guardrail_events_total{kind,source}   prompt-injection / secret-redaction events (security.py)
    travel_tool_denied_total{agent,tool}         tool calls refused by the per-agent allow-list
    travel_rate_limited_total{route}             requests rejected with 429
    travel_load_shed_total{route}                requests rejected with 503 (all run slots busy)
    travel_inflight_runs                         gauge: agent runs executing right now
* Tracing: set OTEL_EXPORTER_OTLP_ENDPOINT (e.g. http://otel-collector:4318). If the OpenTelemetry packages or the
  endpoint are absent, every helper here is a harmless no-op, so local runs and tests need nothing extra.

Labels are deliberately low-cardinality: no thread ids, no user text.
"""
from __future__ import annotations

import contextlib
import logging
import os

log = logging.getLogger("travel_planner.observability")

try:
    from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, Counter, Gauge, Histogram, generate_latest
    _PROM = True
except Exception:                                      # prometheus-client not installed: metrics become no-ops
    _PROM = False
    CONTENT_TYPE_LATEST = "text/plain"

_LAT_BUCKETS = (0.5, 1, 2, 5, 10, 20, 40, 60, 90, 120)

if _PROM:
    REQUESTS = Counter("travel_requests_total", "Travel API requests", ["kind", "outcome"])
    REQ_SECONDS = Histogram("travel_request_seconds", "End-to-end request latency", ["kind"], buckets=_LAT_BUCKETS)
    NODE_SECONDS = Histogram("travel_node_seconds", "LangGraph node latency", ["node"], buckets=_LAT_BUCKETS)
    TOOL_CALLS = Counter("travel_tool_calls_total", "MCP tool calls", ["tool", "ok"])
    LLM_CALLS = Counter("travel_llm_calls_total", "LLM calls")
    LLM_TOKENS = Counter("travel_llm_tokens_total", "LLM tokens")
    REVISIONS = Histogram("travel_revisions", "Revision rounds per request", buckets=(0, 1, 2, 3, 4, 5))
    ESCALATIONS = Counter("travel_escalations_total", "Revision-limit escalations")
    LLM_COST = Counter("travel_llm_cost_usd_total", "Estimated LLM spend in USD (tokens x LLM_USD_PER_1M_TOKENS)")
    GUARDRAIL_EVENTS = Counter("travel_guardrail_events_total", "Security guardrail events", ["kind", "source"])
    TOOL_DENIED = Counter("travel_tool_denied_total", "Tool calls denied by the per-agent allow-list", ["agent", "tool"])
    RATE_LIMITED = Counter("travel_rate_limited_total", "Requests rejected by the rate limiter", ["route"])
    LOAD_SHED = Counter("travel_load_shed_total", "Requests rejected with 503 because all run slots were busy", ["route"])
    INFLIGHT = Gauge("travel_inflight_runs", "Agent runs executing right now (autoscaling / saturation signal)")


def _price_per_token() -> float:
    """USD per token from LLM_USD_PER_1M_TOKENS (a blended estimate you set from your provider's price page; 0 = off)."""
    try:
        return max(0.0, float(os.getenv("LLM_USD_PER_1M_TOKENS", "0"))) / 1_000_000
    except ValueError:
        return 0.0


def count_guardrail(kind: str, source: str) -> None:
    if _PROM:
        GUARDRAIL_EVENTS.labels(kind, source[:40]).inc()


def count_tool_denied(agent: str, tool: str) -> None:
    if _PROM:
        TOOL_DENIED.labels(agent[:40], tool[:60]).inc()


def count_rate_limited(route: str) -> None:
    if _PROM:
        RATE_LIMITED.labels(route[:40]).inc()


def count_load_shed(route: str) -> None:
    if _PROM:
        LOAD_SHED.labels(route[:40]).inc()


@contextlib.contextmanager
def inflight():
    """Gauge of agent runs in progress; wrap each run so dashboards and autoscalers can see saturation."""
    if _PROM:
        INFLIGHT.inc()
    try:
        yield
    finally:
        if _PROM:
            INFLIGHT.dec()


def outcome_of(trace) -> str:
    if trace.error:
        return "error"
    if trace.guardrail_allowed is False:
        return "blocked"
    if getattr(trace, "escalated", False):
        return "escalated"
    if trace.requires_approval:
        return "paused"
    return "ok"


def record(trace) -> str:
    """Update Prometheus metrics from one finished core.Trace. Never raises."""
    out = outcome_of(trace)
    if not _PROM:
        return out
    try:
        REQUESTS.labels(trace.kind, out).inc()
        REQ_SECONDS.labels(trace.kind).observe(trace.latency_ms / 1000)
        for n in trace.nodes:
            NODE_SECONDS.labels(n["name"]).observe(n.get("ms", 0) / 1000)
        for t in trace.tools:
            TOOL_CALLS.labels(t["name"], str(bool(t.get("ok", True))).lower()).inc()
        LLM_CALLS.inc(trace.llm_calls or 0)
        LLM_TOKENS.inc(trace.tokens or 0)
        LLM_COST.inc((trace.tokens or 0) * _price_per_token())
        REVISIONS.observe(trace.revision_count or 0)
        if out == "escalated":
            ESCALATIONS.inc()
    except Exception as exc:
        log.warning("metrics update failed: %s", exc)
    return out


def render() -> tuple[bytes, str]:
    if not _PROM:
        return b"# prometheus-client not installed\n", CONTENT_TYPE_LATEST
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST


# ------------------------------------------------------------------------------------------- OpenTelemetry
_tracer = None


def setup_tracing(app=None) -> bool:
    """Enable OTLP/HTTP tracing when OTEL_EXPORTER_OTLP_ENDPOINT is set. Returns True if enabled."""
    global _tracer
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    if not endpoint and not os.getenv("PHOENIX_COLLECTOR_ENDPOINT"):
        return False
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except Exception as exc:
        log.warning("OTEL endpoint set but OpenTelemetry packages are missing: %s", exc)
        return False
    provider = TracerProvider(resource=Resource.create({"service.name": os.getenv("OTEL_SERVICE_NAME", "travel-planner")}))
    if endpoint:
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))   # endpoint/headers from OTEL_* env vars
    try:                                                                       # optional LLM trace UI (off unless configured)
        from evals.qa import tracing as qa_tracing
        qa_tracing.attach_phoenix(provider)
    except Exception as exc:
        log.warning("LLM trace backend not attached: %s", exc)
    trace.set_tracer_provider(provider)
    _tracer = trace.get_tracer("travel_planner")
    if app is not None:
        try:
            from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
            FastAPIInstrumentor.instrument_app(app)
        except Exception as exc:
            log.warning("FastAPI OTel instrumentation unavailable: %s", exc)
    return True


@contextlib.contextmanager
def span(name: str, **attrs):
    """Span around one agent run; no-op unless setup_tracing() succeeded. Do not put user text in attrs."""
    if _tracer is None:
        yield None
        return
    with _tracer.start_as_current_span(name) as sp:
        for k, v in attrs.items():
            sp.set_attribute(k, v)
        yield sp


# ------------------------------------------------------------------------------------------ structured logging
class _ContextFilter(logging.Filter):
    """Adds request_id (security.REQUEST_ID) and the active OpenTelemetry trace/span ids to every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            import security                                       # lazy: security imports this module
            record.request_id = security.REQUEST_ID.get()
        except Exception:
            record.request_id = "-"
        record.trace_id = record.span_id = "-"
        try:
            from opentelemetry import trace
            ctx = trace.get_current_span().get_span_context()
            if ctx and ctx.is_valid:
                record.trace_id = format(ctx.trace_id, "032x")
                record.span_id = format(ctx.span_id, "016x")
        except Exception:
            pass
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line (CloudWatch, Cloud Logging, Azure Log Analytics and Loki all parse it).

    Audit lines ("AUDIT {...}") are merged into the object so `event`, `agent`, `tool` become queryable fields."""

    def format(self, record: logging.LogRecord) -> str:
        import json
        msg = record.getMessage()
        out = {"ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"), "level": record.levelname, "logger": record.name,
               "request_id": getattr(record, "request_id", "-"), "trace_id": getattr(record, "trace_id", "-"),
               "span_id": getattr(record, "span_id", "-")}
        if msg.startswith("AUDIT {"):
            try:
                out.update(json.loads(msg[6:]))
                out["kind"] = "audit"
            except ValueError:
                out["message"] = msg
        else:
            out["message"] = msg
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def configure_logging() -> None:
    """LOG_FORMAT=json switches the root handler to JSON lines. Always attaches request/trace ids to records."""
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper())
    flt = _ContextFilter()
    for h in root.handlers:
        h.addFilter(flt)
        if os.getenv("LOG_FORMAT", "text").lower() == "json":
            h.setFormatter(JsonFormatter())
    logging.getLogger("travel_planner.audit").setLevel(logging.INFO)
