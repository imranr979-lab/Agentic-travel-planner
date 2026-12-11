"""OFFLINE evaluation: run the dataset through the real LangGraph app and score it.

    python -m evals.offline                      # mock mode: no API keys, deterministic, ideal for CI
    python -m evals.offline --mode live          # real Groq + MCP servers (reads .env), measures real quality
    python -m evals.offline --mode live --judge  # also run the LLM-as-a-judge on every final answer
    python -m evals.offline --cases weather-only hitl-revise-then-approve
    python -m evals.offline --min-score 90       # exit code 1 if the overall score is lower (CI gate)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def load_backend(mode: str):
    """Import backend with an in-memory checkpointer (evals must never touch the production database)."""
    os.environ["CHECKPOINTER"] = "memory"
    os.environ.setdefault("LOG_LEVEL", "WARNING")
    if mode == "mock":
        os.environ["GROQ_API_KEY"] = "dummy-key-for-mock-mode"
    else:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
        if not os.getenv("GROQ_API_KEY"):
            sys.exit("GROQ_API_KEY missing: add it to .env to run --mode live.")
    import backend
    from . import core
    if mode == "mock":
        from .mock import FakeChat, FakeTools
        backend.llm = FakeChat()
        if not getattr(backend, "_eval_installed", False):      # never overwrite already-instrumented tools
            fake = FakeTools()
            for name in core.TOOL_FUNCS:
                setattr(backend, name, getattr(fake, name))
    core.install(backend)
    return backend


def run_case(backend, case: dict, mode: str):
    from . import core
    from .evaluators import CaseRun

    run = CaseRun(case=case)
    if mode == "mock":
        backend.llm.query = case["question"]
    core.FAIL_TOOLS.clear()
    core.FAIL_TOOLS.update(case.get("inject_tool_failure", []))
    try:
        with core.trace_scope("start") as tr:
            result = backend.run_travel_agent(case["question"])
            core.fill_from_result(tr, result)
        run.turns.append(tr); run.results.append(result)
        thread_id = result["thread_id"]
        for review in case.get("reviews", []):
            if not result.get("requires_approval"):
                break
            with core.trace_scope("resume", thread_id) as tr:
                result = backend.resume_travel_agent(thread_id, bool(review["approve"]), review.get("feedback", ""))
                tr.approved, tr.feedback = bool(review["approve"]), review.get("feedback", "")
                core.fill_from_result(tr, result)
            run.turns.append(tr); run.results.append(result)
    except Exception as exc:
        run.error = f"{type(exc).__name__}: {exc}"
    finally:
        core.FAIL_TOOLS.clear()
    return run


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["mock", "live"], default="mock")
    ap.add_argument("--cases", nargs="*", help="case ids to run (default: all)")
    ap.add_argument("--judge", action="store_true", help="LLM-as-a-judge on final answers (live mode)")
    ap.add_argument("--min-score", type=float, default=90.0, help="CI gate on the overall average score")
    ap.add_argument("--sleep", type=float, default=None, help="seconds between cases (default 0 mock / 10 live)")
    ap.add_argument("--out", default=str(ROOT / "evals" / "results"))
    args = ap.parse_args(argv)

    from .dataset import OFFLINE_CASES
    from .evaluators import METRICS, llm_judge, score_run

    backend = load_backend(args.mode)
    cases = [c for c in OFFLINE_CASES if not args.cases or c["id"] in args.cases]
    pause = args.sleep if args.sleep is not None else (0 if args.mode == "mock" else 10)

    rows = []
    for i, case in enumerate(cases, start=1):
        print(f"[{i}/{len(cases)}] {case['name']} ...", flush=True)
        run = run_case(backend, case, args.mode)
        scored = score_run(run)
        row = {
            "id": case["id"], "name": case["name"], "type": case["type"], "question": case["question"],
            "answer": str(run.last.get("answer", ""))[:1500],
            "trajectory": run.nodes, "tools": run.tools,
            "selected_agents": run.results[0].get("selected_agents", []) if run.results else [],
            "revisions": run.last.get("revision_count", 0),
            "latency_s": round(run.latency_s, 2), "llm_calls": sum(t.llm_calls for t in run.turns),
            "tokens": sum(t.tokens for t in run.turns), "error": run.error, **scored,
        }
        if args.judge and args.mode == "live" and run.results and not run.error:
            row["judge"] = llm_judge(backend.llm, case["question"], str(run.last.get("answer", "")))
        rows.append(row)
        if pause and i < len(cases):
            time.sleep(pause)

    # ------------------------------------------------------------------ console report
    print("\n" + "=" * 100)
    head = f"{'Case':44s}" + "".join(f"{m[:10]:>11s}" for m in METRICS) + f"{'Score':>8s}{'Time':>8s}"
    print(head); print("-" * len(head))
    sym = {True: "PASS", False: "FAIL", None: "-"}
    for r in rows:
        print(f"{r['name'][:43]:44s}" + "".join(f"{sym[r['metrics'][m]]:>11s}" for m in METRICS)
              + f"{r['score']:>7.0f}%{r['latency_s']:>7.1f}s")
    print("-" * len(head))
    scorecard = {}
    for m in METRICS:
        vals = [r["metrics"][m] for r in rows if r["metrics"][m] is not None]
        scorecard[m] = round(100 * sum(vals) / len(vals), 1) if vals else None
        print(f"{m:22s}: {scorecard[m]:6.1f}%  ({sum(vals)}/{len(vals)})" if vals else f"{m:22s}: n/a")
    overall = round(sum(r["score"] for r in rows) / len(rows), 1) if rows else 0.0
    print(f"{'OVERALL':22s}: {overall:6.1f}%   (gate {args.min_score}%)")
    failures = [(r["name"], m, r["details"][m]) for r in rows for m in METRICS if r["metrics"][m] is False]
    if failures:
        print("\nFAILURES")
        for name, m, why in failures:
            print(f"  - {name} / {m}: {why}")

    # ------------------------------------------------------------------------ files
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    payload = {"mode": args.mode, "timestamp": stamp, "overall": overall, "scorecard": scorecard, "cases": rows}
    (out / f"offline_{args.mode}_{stamp}.json").write_text(json.dumps(payload, indent=2, default=str))
    (out / "latest.json").write_text(json.dumps(payload, indent=2, default=str))
    md = [f"# Offline evaluation ({args.mode}) {stamp}", "", f"**Overall: {overall}%**", "",
          "| Metric | Pass rate |", "|---|---|"] + [f"| {m} | {scorecard[m]}% |" for m in METRICS if scorecard[m] is not None]
    md += ["", "| Case | " + " | ".join(METRICS) + " | Score |", "|---|" + "---|" * (len(METRICS) + 1)]
    md += [f"| {r['name']} | " + " | ".join(sym[r['metrics'][m]] for m in METRICS) + f" | {r['score']:.0f}% |" for r in rows]
    (out / "latest.md").write_text("\n".join(md) + "\n")
    print(f"\nSaved: {out / 'latest.json'}  and  {out / 'latest.md'}")
    return 0 if overall >= args.min_score else 1


if __name__ == "__main__":
    sys.exit(main())
