from pathlib import Path
import hmac
import logging
import os
import re
import threading
import time
import traceback

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

import auth
import backend
import guardrail_providers
import observability
import security
from backend import resume_travel_agent, run_travel_agent
from evals.online import STORE, instrument, summarize
from mcp_client import mcp_status

# Online evaluation: trace every request (node path, MCP calls, latency, errors). Disable with EVAL_STORE=off.
instrument(backend)
from backend import resume_travel_agent, run_travel_agent  # noqa: E402  (must come after instrument())

observability.configure_logging()      # LOG_FORMAT=json -> one JSON object per line with request_id / trace_id
log = logging.getLogger("travel_planner.api")
BASE_DIR = Path(__file__).resolve().parent
PRODUCTION = os.getenv("APP_ENV", "").strip().lower() == "production"


def _env_num(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return float(default)


MAX_BODY_BYTES = int(_env_num("MAX_BODY_BYTES", 64 * 1024))
RATE = security.RateLimiter(_env_num("RATE_LIMIT_PER_MIN", 30))             # per client, per instance; 0 = off
_slots = int(_env_num("MAX_CONCURRENT_RUNS", 8))
RUN_SLOTS = threading.BoundedSemaphore(_slots) if _slots > 0 else None      # load shedding: 503 instead of queueing forever
_RID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")

app = FastAPI(
    title="Travel Planning System",
    description="LangGraph Multi-Agent Travel Planner with FastAPI Frontend",
    version="2.1.0",
    docs_url=None if PRODUCTION else "/docs",           # do not publish the API map in production
    redoc_url=None,
    openapi_url=None if PRODUCTION else "/openapi.json",
)
observability.setup_tracing(app)       # OTLP traces when OTEL_EXPORTER_OTLP_ENDPOINT is set; otherwise no-op
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


class TravelRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    thread_id: str | None = None


class ApprovalRequest(BaseModel):
    thread_id: str = Field(min_length=1)
    approved: bool
    feedback: str = Field(default="", max_length=800)


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"success": False, "error": message})


def _friendly(exc: Exception) -> str:
    """Short, user-safe message; the full traceback goes to the server log."""
    text = str(exc)
    if "connection is closed" in text.lower() or "operationalerror" in type(exc).__name__.lower():
        return "The database connection was interrupted. Please try again."
    if "rate_limit" in text.lower() or "413" in text or "429" in text:
        return "The AI service is rate limited right now. Please wait a minute and try again."
    return text[:300] or "Unexpected server error."


def _client(request: Request) -> str:
    peer = request.client.host if request.client else None
    return security.client_fingerprint(security.client_ip(request.headers, peer))


def _is_https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"


@app.middleware("http")
async def harden(request: Request, call_next):
    """Request id, body-size cap, security headers and an audit line per API write. Content is never logged."""
    rid = request.headers.get("x-request-id", "")
    rid = rid if _RID.match(rid) else security.new_request_id()
    token = security.REQUEST_ID.set(rid)
    started = time.perf_counter()
    try:
        length = request.headers.get("content-length", "")
        if length.isdigit() and int(length) > MAX_BODY_BYTES:
            response: Response = _error(413, "Request body too large.")
        else:
            response = await call_next(request)
    finally:
        security.REQUEST_ID.reset(token)
    for k, v in security.security_headers(_is_https(request)).items():
        response.headers.setdefault(k, v)
    response.headers["X-Request-ID"] = rid
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    if request.method == "POST" and request.url.path.startswith("/api/"):
        security.REQUEST_ID.set(rid)
        security.audit("api.request", route=request.url.path, status=response.status_code,
                       ms=round((time.perf_counter() - started) * 1000), client=_client(request),
                       principal=getattr(request.state, "principal", None))
    return response


def _admit(request: Request, route: str) -> JSONResponse | None:
    """Authenticate (AUTH_MODE), then rate-limit. Returns an error response, or None when the call may proceed."""
    try:
        principal = auth.require(request.headers, "planner")
    except auth.AuthError as exc:
        security.audit("auth.denied", route=route, status=exc.status, client=_client(request))
        resp = _error(exc.status, exc.message)
        if exc.status == 401:
            resp.headers["WWW-Authenticate"] = "Bearer"
        return resp
    request.state.principal = principal.name
    key = principal.name if principal.method != "off" else _client(request)
    allowed, retry = RATE.allow(key)
    if not allowed:
        observability.count_rate_limited(route)
        security.audit("rate_limited", route=route, client=_client(request))
        resp = _error(429, "Too many requests. Please slow down and try again shortly.")
        resp.headers["Retry-After"] = str(max(1, int(retry + 0.999)))
        return resp
    return None


def _run(route: str, fn, **kwargs) -> JSONResponse:
    """Run one agent invocation under a concurrency slot; shed load with 503 + Retry-After when saturated."""
    if RUN_SLOTS is not None and not RUN_SLOTS.acquire(blocking=False):
        observability.count_load_shed(route)
        security.audit("load_shed", route=route)
        resp = _error(503, "The service is busy. Please try again in a few seconds.")
        resp.headers["Retry-After"] = "5"
        return resp
    try:
        with observability.inflight():
            result = fn(**kwargs)
    finally:
        if RUN_SLOTS is not None:
            RUN_SLOTS.release()
    return JSONResponse(content=security.redact_obj({"success": True, **result}))   # secrets never leave in a response


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(request=request, name="index.html", context={})


# Plain `def` (not async): the graph is synchronous and blocking, so FastAPI runs it in a worker thread
# instead of freezing the event loop.
@app.post("/api/travel")
def travel_planner(request_data: TravelRequest, request: Request):
    denied = _admit(request, "/api/travel")
    if denied:
        return denied
    try:
        message = request_data.message.strip()
        if not message:
            return _error(400, "Message cannot be empty.")
        return _run("/api/travel", run_travel_agent, user_input=message, thread_id=request_data.thread_id)
    except Exception as exc:
        log.error("travel_planner failed: %s", exc)
        traceback.print_exc()
        return _error(500, _friendly(exc))


@app.post("/api/travel/approve")
def approve_travel_plan(request_data: ApprovalRequest, request: Request):
    denied = _admit(request, "/api/travel/approve")
    if denied:
        return denied
    try:
        if not request_data.approved and not request_data.feedback.strip():
            return _error(400, "Please provide revision feedback when requesting changes.")
        return _run("/api/travel/approve", resume_travel_agent, thread_id=request_data.thread_id,
                    approved=request_data.approved, feedback=request_data.feedback)
    except Exception as exc:
        log.error("approve_travel_plan failed: %s", exc)
        traceback.print_exc()
        return _error(500, _friendly(exc))


@app.get("/health")
async def health_check():
    return {"status": "ok", "message": "Travel Planning API is running", "mcp_servers": mcp_status()}


def _db_ok() -> bool:
    """True when the LangGraph checkpointer's Postgres pool answers `select 1` (always True for the in-memory saver)."""
    pool = getattr(getattr(backend, "checkpointer", None), "conn", None)
    if pool is None or not hasattr(pool, "connection"):
        return True
    try:
        with pool.connection(timeout=2) as conn:
            conn.execute("select 1")
        return True
    except Exception as exc:
        log.warning("readiness: database check failed: %s", type(exc).__name__)
        return False


@app.get("/ready")
def readiness():
    """Readiness (route traffic here?). /health is liveness only: it never touches dependencies, so a database blip
    cannot make the orchestrator restart healthy containers. Reports names of problems, never values."""
    problems = security.config_problems() + auth.config_problems() + guardrail_providers.config_problems()
    if not _db_ok():
        problems.append({"name": "database", "problem": "checkpointer database not reachable"})
    if problems:
        return JSONResponse(status_code=503, content={"status": "not_ready", "problems": problems})
    return {"status": "ready"}


def _metrics_authorized(request: Request) -> bool:
    """True if METRICS_TOKEN is unset, or the request carries it as `X-Metrics-Token` or `Authorization: Bearer`.

    Prometheus can only send the Bearer form (scrape_config `authorization`), so both are accepted.
    """
    token = os.getenv("METRICS_TOKEN")
    if not token:
        return True
    supplied = request.headers.get("x-metrics-token", "")
    auth = request.headers.get("authorization", "")
    if not supplied and auth.lower().startswith("bearer "):
        supplied = auth[7:].strip()
    return hmac.compare_digest(supplied.encode(), token.encode())


@app.get("/api/metrics")
def metrics(request: Request, hours: float = 24):
    """Online evaluation summary (latency, errors, MCP failures, HITL feedback, alerts)."""
    if not _metrics_authorized(request):
        return _error(401, "Invalid or missing metrics token (X-Metrics-Token header or Authorization: Bearer).")
    return summarize(STORE.load(min(max(hours, 0.1), 24 * 30)))


@app.get("/metrics")
def prometheus_metrics(request: Request):
    """Prometheus scrape endpoint. Protect with METRICS_TOKEN (header `X-Metrics-Token` or `Authorization: Bearer`)."""
    if not _metrics_authorized(request):
        return _error(401, "Invalid or missing metrics token (X-Metrics-Token header or Authorization: Bearer).")
    body, ctype = observability.render()
    return Response(content=body, media_type=ctype)


@app.get("/favicon.ico")
async def favicon():
    return JSONResponse(content={})


if __name__ == "__main__":
    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)
