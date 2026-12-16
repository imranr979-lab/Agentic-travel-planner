from pathlib import Path
import hmac
import logging
import os
import traceback

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

import backend
import observability
from backend import resume_travel_agent, run_travel_agent
from evals.online import STORE, instrument, summarize
from mcp_client import mcp_status

# Online evaluation: trace every request (node path, MCP calls, latency, errors). Disable with EVAL_STORE=off.
instrument(backend)
from backend import resume_travel_agent, run_travel_agent  # noqa: E402  (must come after instrument())

log = logging.getLogger("travel_planner.api")
BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(
    title="Travel Planning System",
    description="LangGraph Multi-Agent Travel Planner with FastAPI Frontend",
    version="2.0.0",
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


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(request=request, name="index.html", context={})


# Plain `def` (not async): the graph is synchronous and blocking, so FastAPI runs it in a worker thread
# instead of freezing the event loop.
@app.post("/api/travel")
def travel_planner(request_data: TravelRequest):
    try:
        message = request_data.message.strip()
        if not message:
            return _error(400, "Message cannot be empty.")
        result = run_travel_agent(user_input=message, thread_id=request_data.thread_id)
        return JSONResponse(content={"success": True, **result})
    except Exception as exc:
        log.error("travel_planner failed: %s", exc)
        traceback.print_exc()
        return _error(500, _friendly(exc))


@app.post("/api/travel/approve")
def approve_travel_plan(request_data: ApprovalRequest):
    try:
        if not request_data.approved and not request_data.feedback.strip():
            return _error(400, "Please provide revision feedback when requesting changes.")
        result = resume_travel_agent(
            thread_id=request_data.thread_id,
            approved=request_data.approved,
            feedback=request_data.feedback,
        )
        return JSONResponse(content={"success": True, **result})
    except Exception as exc:
        log.error("approve_travel_plan failed: %s", exc)
        traceback.print_exc()
        return _error(500, _friendly(exc))


@app.get("/health")
async def health_check():
    return {"status": "ok", "message": "Travel Planning API is running", "mcp_servers": mcp_status()}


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
