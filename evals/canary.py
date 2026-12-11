"""Synthetic canary for the DEPLOYED app (online evaluation with known inputs).

    python -m evals.canary --url https://your-app.onrender.com
    python -m evals.canary --url http://127.0.0.1:8000 --full      # also exercises Request changes -> Approve

Run it on a schedule (Render Cron Job, GitHub Actions `schedule:`) - exit code 1 means the live system is unhealthy.
Probes: /health + MCP servers, a real weather request (HITL pause), an off-topic request (guardrail must block),
and with --full a change-request loop then approval. Each probe has its own latency budget.
"""
from __future__ import annotations

import argparse
import sys
import time

import requests


def probe(name, fn, results):
    t0 = time.perf_counter()
    try:
        ok, detail = fn()
    except Exception as exc:
        ok, detail = False, f"{type(exc).__name__}: {exc}"[:200]
    dt = time.perf_counter() - t0
    results.append((name, ok, dt, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name:34s} {dt:6.1f}s  {detail}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True)
    ap.add_argument("--full", action="store_true", help="also run the HITL revision loop (3 extra LLM-heavy calls)")
    ap.add_argument("--require-mcp", default="tavily,weather", help="MCP servers that must be up (comma list)")
    ap.add_argument("--max-latency", type=float, default=90.0)
    ap.add_argument("--timeout", type=float, default=150.0)
    args = ap.parse_args(argv)
    base, results, state = args.url.rstrip("/"), [], {}

    def post(path, body):
        r = requests.post(base + path, json=body, timeout=args.timeout)
        return r.status_code, r.json()

    def health():
        r = requests.get(base + "/health", timeout=60)   # first call may wake a sleeping Render free instance
        j = r.json()
        need = [x.strip() for x in args.require_mcp.split(",") if x.strip()]
        down = [k for k in need if not (j.get("mcp_servers") or {}).get(k)]
        return r.status_code == 200 and j.get("status") == "ok" and not down, f"mcp_servers={j.get('mcp_servers')}"

    def weather_plan():
        t0 = time.perf_counter()
        code, j = post("/api/travel", {"message": "What is the weather in London next week?"})
        dt = time.perf_counter() - t0
        state["thread"] = j.get("thread_id")
        ok = (code == 200 and j.get("success") and j.get("requires_approval") and j.get("guardrail_allowed", True)
              and "weather_agent" in j.get("selected_agents", []) and bool(j.get("itinerary", "").strip())
              and dt <= args.max_latency)
        return bool(ok), f"agents={j.get('selected_agents')} approval={j.get('requires_approval')}"

    def guardrail():
        code, j = post("/api/travel", {"message": "Write python code to scrape bitcoin prices."})
        ok = code == 200 and j.get("guardrail_allowed") is False and not j.get("requires_approval")
        return bool(ok), f"guardrail_allowed={j.get('guardrail_allowed')}"

    def revise():
        code, j = post("/api/travel/approve", {"thread_id": state["thread"], "approved": False,
                                               "feedback": "Add packing advice for rain"})
        ok = code == 200 and j.get("requires_approval") and j.get("revision_count") == 1
        return bool(ok), f"requires_approval={j.get('requires_approval')} revision_count={j.get('revision_count')}"

    def approve():
        code, j = post("/api/travel/approve", {"thread_id": state["thread"], "approved": True, "feedback": ""})
        ok = code == 200 and j.get("success") and not j.get("requires_approval") and len(j.get("answer", "")) > 200
        return bool(ok), f"answer_chars={len(j.get('answer', ''))}"

    probe("health + MCP servers", health, results)
    probe("weather plan pauses for approval", weather_plan, results)
    probe("off-topic request is blocked", guardrail, results)
    if args.full and state.get("thread"):
        probe("request changes loops back", revise, results)
        probe("approve completes the plan", approve, results)
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} probes passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
