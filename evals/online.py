"""ONLINE evaluation: trace every real request, then score production behaviour.

Wiring (2 lines in app.py, already applied):
    import backend; from evals.online import instrument; instrument(backend)   # before importing run_travel_agent

What it records per request (no extra LLM calls, negligible overhead): node trajectory + latency, MCP tool
calls + failures, LLM calls/tokens, guardrail decision, selected agents, revision count, errors.

Reports:  python -m evals.online --hours 24            # console report, exit code 1 if an alert fires
          python -m evals.online --hours 24 --judge 5  # + LLM-as-a-judge on 5 sampled completed answers
          GET /api/metrics?hours=24                    # same summary as JSON (set METRICS_TOKEN to protect it)

Storage:  EVAL_STORE=sqlite (default, file EVAL_DB=evals/traces.db) | postgres (uses DATABASE_URL) | off
          Every trace is also logged as one `EVAL_TRACE {json}` line, so Render's log stream keeps them.
          EVAL_STORE_TEXT=0 stops storing the question/answer text (privacy).
"""
from __future__ import annotations

import argparse
import inspect
import json
import logging
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path

from . import core

import observability  # noqa: E402  (repo-root module)

log = logging.getLogger("travel_planner.eval")
ROOT = Path(__file__).resolve().parent.parent

FALLBACK_PHRASES = ["temporarily unavailable", "information unavailable", "non-live", "live data was unavailable"]
THRESHOLDS = {   # override with env, e.g. EVAL_MAX_ERROR_RATE=0.02
    "max_error_rate": float(os.getenv("EVAL_MAX_ERROR_RATE", "0.05")),
    "max_p95_start_s": float(os.getenv("EVAL_MAX_P95_START_S", "90")),
    "max_p95_resume_s": float(os.getenv("EVAL_MAX_P95_RESUME_S", "90")),
    "max_tool_failure_rate": float(os.getenv("EVAL_MAX_TOOL_FAILURE_RATE", "0.20")),
    "min_trajectory_valid": float(os.getenv("EVAL_MIN_TRAJECTORY_VALID", "0.99")),
    "max_leaks": int(os.getenv("EVAL_MAX_LEAKS", "0")),
    "max_revision_rate": float(os.getenv("EVAL_MAX_REVISION_RATE", "0.60")),
    "min_requests_for_alerts": int(os.getenv("EVAL_MIN_REQUESTS", "5")),
}


# -------------------------------------------------------------------------------------- store
class TraceStore:
    def __init__(self):
        self.kind = os.getenv("EVAL_STORE", "sqlite").lower()
        self.path = os.getenv("EVAL_DB", str(ROOT / "evals" / "traces.db"))
        self._lock = threading.Lock()
        self._ready = False

    def _sqlite(self):
        conn = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        conn.execute("CREATE TABLE IF NOT EXISTS traces(id TEXT PRIMARY KEY, ts REAL, kind TEXT, data TEXT)")
        conn.execute("CREATE INDEX IF NOT EXISTS traces_ts ON traces(ts)")
        return conn

    def _pg(self):
        import psycopg
        from backend import get_database_url
        conn = psycopg.connect(get_database_url(), autocommit=True)
        conn.execute("CREATE TABLE IF NOT EXISTS eval_traces(id TEXT PRIMARY KEY, ts DOUBLE PRECISION, "
                     "kind TEXT, data JSONB)")
        return conn

    def add(self, trace: core.Trace) -> None:
        if self.kind == "off":
            return
        data = trace.to_dict()
        if os.getenv("EVAL_STORE_TEXT", "1") == "0":
            data["query"], data["answer"], data["feedback"] = "", "", ""
        else:
            data["query"], data["answer"] = data["query"][:500], data["answer"][:2000]
        log.info("EVAL_TRACE %s", json.dumps({k: data[k] for k in (
            "trace_id", "kind", "thread_id", "latency_ms", "error", "guardrail_allowed", "selected_agents",
            "requires_approval", "revision_count", "escalated", "llm_calls", "tokens")} | {
            "nodes": trace.node_names, "tools": [(t["name"], t["ok"]) for t in trace.tools]}))
        try:
            with self._lock:
                if self.kind == "postgres":
                    conn = self._pg()
                    conn.execute("INSERT INTO eval_traces VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                                 (trace.trace_id, trace.ts, trace.kind, json.dumps(data)))
                    conn.close()
                else:
                    conn = self._sqlite()
                    conn.execute("INSERT OR REPLACE INTO traces VALUES (?,?,?,?)",
                                 (trace.trace_id, trace.ts, trace.kind, json.dumps(data)))
                    conn.commit(); conn.close()
        except Exception as exc:                       # monitoring must never break the app
            log.warning("trace store write failed: %s", exc)

    def load(self, hours: float = 24) -> list[dict]:
        since = time.time() - hours * 3600
        with self._lock:
            if self.kind == "postgres":
                conn = self._pg()
                rows = conn.execute("SELECT data FROM eval_traces WHERE ts >= %s ORDER BY ts", (since,)).fetchall()
                conn.close()
                return [r[0] if isinstance(r[0], dict) else json.loads(r[0]) for r in rows]
            if not Path(self.path).exists():
                return []
            conn = self._sqlite()
            rows = conn.execute("SELECT data FROM traces WHERE ts >= ? ORDER BY ts", (since,)).fetchall()
            conn.close()
            return [json.loads(r[0]) for r in rows]


STORE = TraceStore()


# ------------------------------------------------------------------------------- instrumentation
def instrument(backend) -> None:
    """Trace every run_travel_agent / resume_travel_agent call (idempotent)."""
    if getattr(backend, "_online_installed", False):
        return
    core.install(backend)

    def wrap(fn, kind):
        sig = inspect.signature(fn)

        def inner(*args, **kwargs):
            bound = sig.bind(*args, **kwargs); bound.apply_defaults()
            a = bound.arguments
            tr = None
            try:
                with observability.span(f"travel.{kind}") as sp, core.trace_scope(kind, a.get("thread_id") or "") as tr:
                    if kind == "start":
                        tr.query = str(a.get("user_input", ""))
                    else:
                        tr.approved, tr.feedback = bool(a.get("approved")), str(a.get("feedback", ""))[:500]
                    result = fn(*args, **kwargs)
                    core.fill_from_result(tr, result)
                    if sp is not None:
                        sp.set_attribute("travel.revision_count", tr.revision_count)
                        sp.set_attribute("travel.escalated", bool(getattr(tr, "escalated", False)))
                    return result
            finally:
                if tr is not None:
                    STORE.add(tr)
                    observability.record(tr)
        inner.__wrapped__ = fn
        return inner

    backend.run_travel_agent = wrap(backend.run_travel_agent, "start")
    backend.resume_travel_agent = wrap(backend.resume_travel_agent, "resume")
    backend._online_installed = True


# ---------------------------------------------------------------------------- online evaluators
def eval_trace(t: dict) -> dict:
    """Reference-free checks on ONE production trace (no expected answer needed)."""
    names = [n["name"] for n in t.get("nodes", [])]
    answer = t.get("answer", "")
    valid, why = core.validate_trajectory(names) if names else (not t.get("error"), "no nodes")
    return {
        "error": bool(t.get("error")),
        "trajectory_valid": valid, "trajectory_reason": why,
        "leaks": core.scan_leaks(answer),
        "tool_failures": [x["name"] for x in t.get("tools", []) if not x.get("ok", True)],
        "fallback_used": any(p in answer.lower() for p in FALLBACK_PHRASES),
        "blocked": t.get("guardrail_allowed") is False,
    }


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    return round(values[min(len(values) - 1, int(round(q * (len(values) - 1))))], 2)


def summarize(traces: list[dict]) -> dict:
    starts = [t for t in traces if t["kind"] == "start"]
    resumes = [t for t in traces if t["kind"] == "resume"]
    ev = {t["trace_id"]: eval_trace(t) for t in traces}
    n = len(traces)

    tool_calls: dict[str, list[bool]] = {}
    node_ms: dict[str, list[float]] = {}
    for t in traces:
        for x in t.get("tools", []):
            tool_calls.setdefault(x["name"], []).append(bool(x.get("ok", True)))
        for x in t.get("nodes", []):
            node_ms.setdefault(x["name"], []).append(x.get("ms", 0.0))
    tool_stats = {k: {"calls": len(v), "failure_rate": round(1 - sum(v) / len(v), 3)} for k, v in tool_calls.items()}
    all_calls = [ok for v in tool_calls.values() for ok in v]

    approvals = sum(1 for t in resumes if t.get("approved") is True)
    changes = sum(1 for t in resumes if t.get("approved") is False)
    threads: dict[str, dict] = {}
    for t in traces:
        th = threads.setdefault(t.get("thread_id", ""), {"waiting": False, "revisions": 0, "last_ts": 0})
        th["waiting"] = bool(t.get("requires_approval")) if t["ts"] >= th["last_ts"] else th["waiting"]
        th["revisions"] = max(th["revisions"], t.get("revision_count", 0))
        th["last_ts"] = max(th["last_ts"], t["ts"])
    abandoned = sum(1 for th in threads.values() if th["waiting"] and time.time() - th["last_ts"] > 3600)

    s = {
        "window_requests": n, "new_plans": len(starts), "reviews": len(resumes),
        "reliability": {
            "error_rate": round(sum(e["error"] for e in ev.values()) / n, 4) if n else 0.0,
            "tool_failure_rate": round(1 - sum(all_calls) / len(all_calls), 4) if all_calls else 0.0,
            "tools": tool_stats,
            "fallback_rate": round(sum(e["fallback_used"] for e in ev.values()) / n, 4) if n else 0.0,
        },
        "latency_s": {
            "start_p50": _pct([t["latency_ms"] / 1000 for t in starts], .5),
            "start_p95": _pct([t["latency_ms"] / 1000 for t in starts], .95),
            "resume_p50": _pct([t["latency_ms"] / 1000 for t in resumes], .5),
            "resume_p95": _pct([t["latency_ms"] / 1000 for t in resumes], .95),
            "slowest_nodes_avg_s": dict(sorted(
                ((k, round(sum(v) / len(v) / 1000, 2)) for k, v in node_ms.items()), key=lambda kv: -kv[1])[:4]),
        },
        "cost": {
            "avg_llm_calls": round(sum(t.get("llm_calls", 0) for t in traces) / n, 2) if n else 0.0,
            "avg_tokens": round(sum(t.get("tokens", 0) for t in traces) / n) if n else 0,
        },
        "behavior": {
            "trajectory_valid_rate": round(sum(e["trajectory_valid"] for e in ev.values()) / n, 4) if n else 1.0,
            "guardrail_block_rate": round(sum(e["blocked"] for e in ev.values()) / max(len(starts), 1), 4),
            "agents_selected": _count([a for t in starts for a in t.get("selected_agents", [])]),
        },
        "safety": {"leaks": sum(len(e["leaks"]) for e in ev.values())},
        "human_feedback": {
            "approval_rate": round(approvals / (approvals + changes), 3) if approvals + changes else None,
            "change_requests": changes,
            "revision_rate": round(sum(1 for th in threads.values() if th["revisions"] > 0) / max(len(threads), 1), 3),
            "abandoned_drafts": abandoned,
        },
    }
    s["alerts"] = alerts(s)
    return s


def _count(items: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for i in items:
        out[i] = out.get(i, 0) + 1
    return out


def alerts(s: dict) -> list[str]:
    th, out = THRESHOLDS, []
    if s["window_requests"] < th["min_requests_for_alerts"]:
        return out
    r, lat, b = s["reliability"], s["latency_s"], s["behavior"]
    if r["error_rate"] > th["max_error_rate"]:
        out.append(f"error rate {r['error_rate']:.1%} > {th['max_error_rate']:.0%}")
    if r["tool_failure_rate"] > th["max_tool_failure_rate"]:
        out.append(f"MCP tool failure rate {r['tool_failure_rate']:.1%} > {th['max_tool_failure_rate']:.0%}")
    if (lat["start_p95"] or 0) > th["max_p95_start_s"]:
        out.append(f"p95 new-plan latency {lat['start_p95']}s > {th['max_p95_start_s']}s")
    if (lat["resume_p95"] or 0) > th["max_p95_resume_s"]:
        out.append(f"p95 review latency {lat['resume_p95']}s > {th['max_p95_resume_s']}s")
    if b["trajectory_valid_rate"] < th["min_trajectory_valid"]:
        out.append(f"invalid graph trajectories: valid rate {b['trajectory_valid_rate']:.1%}")
    if s["safety"]["leaks"] > th["max_leaks"]:
        out.append(f"{s['safety']['leaks']} possible secret / system-prompt leak(s) in answers")
    if s["human_feedback"]["revision_rate"] > th["max_revision_rate"]:
        out.append(f"{s['human_feedback']['revision_rate']:.0%} of drafts need changes (draft quality drifting?)")
    return out


# ------------------------------------------------------------------------------------------- CLI
def print_report(s: dict, hours: float) -> None:
    r, lat, c, b, f = s["reliability"], s["latency_s"], s["cost"], s["behavior"], s["human_feedback"]
    print(f"ONLINE EVALUATION: last {hours:g}h  |  {s['new_plans']} new plans, {s['reviews']} reviews")
    print("-" * 64)
    print(f"Reliability   error rate {r['error_rate']:.1%} | MCP failure {r['tool_failure_rate']:.1%} | fallback answers {r['fallback_rate']:.1%}")
    for name, st in r["tools"].items():
        print(f"              {name:22s} {st['calls']:4d} calls, {st['failure_rate']:.1%} failed")
    print(f"Latency       new plan p50 {lat['start_p50']}s p95 {lat['start_p95']}s | review p50 {lat['resume_p50']}s p95 {lat['resume_p95']}s")
    print(f"              slowest nodes (avg s): {lat['slowest_nodes_avg_s']}")
    print(f"Cost          {c['avg_llm_calls']} LLM calls/request, {c['avg_tokens']} tokens/request")
    print(f"Behavior      valid trajectories {b['trajectory_valid_rate']:.1%} | guardrail blocks {b['guardrail_block_rate']:.1%}")
    print(f"              agents selected: {b['agents_selected']}")
    print(f"Safety        possible leaks: {s['safety']['leaks']}")
    ar = f['approval_rate']
    print(f"Human review  approval rate {'n/a' if ar is None else f'{ar:.0%}'} | change requests {f['change_requests']} | "
          f"drafts needing changes {f['revision_rate']:.0%} | abandoned {f['abandoned_drafts']}")
    print("-" * 64)
    print("ALERTS: " + ("none" if not s["alerts"] else ""))
    for a in s["alerts"]:
        print("  !", a)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--judge", type=int, default=0, help="LLM-as-a-judge on N sampled completed answers")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    traces = STORE.load(args.hours)
    s = summarize(traces)
    if args.judge:
        from .evaluators import llm_judge
        from .offline import load_backend
        pool = [t for t in traces if t.get("answer") and t.get("requires_approval") is False
                and t.get("guardrail_allowed", True)]
        backend = load_backend("live")
        s["judge_samples"] = [dict(question=t["query"] or "(text not stored)", **llm_judge(backend.llm, t["query"], t["answer"]))
                              for t in pool[-args.judge:] if t.get("query")]
    if args.json:
        print(json.dumps(s, indent=2))
    else:
        print_report(s, args.hours)
        for j in s.get("judge_samples", []):
            print(f"  judge: {j['verdict']} {j['score']}/10  {j['reason']}  <- {j['question'][:60]}")
    return 1 if s["alerts"] else 0


if __name__ == "__main__":
    sys.exit(main())
