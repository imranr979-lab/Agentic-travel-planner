"""python -m evals.qa --mode mock --adapters deepeval,ragas,opik [--judge none|stub|groq] [--export cases.jsonl]

Runs the offline cases through the real graph (mock LLM + fake tools in mock mode), turns the outputs into QACase
records and scores them with the selected adapters. Exit code 1 if any gateable metric mean is below --min-score.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import adapters, cases

ROOT = Path(__file__).resolve().parents[2]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["mock", "live"], default="mock")
    ap.add_argument("--adapters", default="deepeval,ragas,opik")
    ap.add_argument("--judge", default="none", help="none | stub | groq")
    ap.add_argument("--input", help="score an existing JSONL instead of running the graph")
    ap.add_argument("--export", help="write the cases as JSONL (Deepchecks / HoneyHive / TestQuality import)")
    ap.add_argument("--min-score", type=float, default=0.9)
    ap.add_argument("--out", default=str(ROOT / "evals" / "results"))
    args = ap.parse_args(argv)

    if args.input:
        qa_cases = cases.from_jsonl(args.input)
    else:
        from evals.dataset import OFFLINE_CASES
        from evals.offline import load_backend, run_case
        backend = load_backend(args.mode)
        qa_cases = cases.from_runs([run_case(backend, c, args.mode) for c in OFFLINE_CASES])
    if args.export:
        print(f"exported {len(qa_cases)} cases -> {cases.to_jsonl(qa_cases, args.export)}")

    reports, failed = [], False
    for name in [a.strip() for a in args.adapters.split(",") if a.strip()]:
        if name not in adapters.ADAPTERS:
            print(f"unknown adapter {name}; choose from {sorted(adapters.ADAPTERS)}", file=sys.stderr)
            return 2
        rep = adapters.ADAPTERS[name](qa_cases, args.judge)
        reports.append(rep)
        label = rep.judge if rep.judge != "none" else "no judge"
        print(f"\n[{name}] ({label}{'; scores are wiring-only' if not rep.gateable else ''})")
        for metric, score in sorted(rep.metrics.items()):
            print(f"  {metric:<18} {score:.3f}")
            if rep.gateable and score < args.min_score:
                failed = True
        errs = [r for r in rep.rows if r["score"] is None]
        if errs:
            print(f"  {len(errs)} metric call(s) errored, first: {errs[0]['metric']} / {errs[0]['reason']}")
        for note in rep.notes:
            print(f"  note: {note}")

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "qa_latest.json").write_text(json.dumps([r.__dict__ for r in reports], indent=1, default=str), encoding="utf-8")
    print(f"\n{'FAIL' if failed else 'PASS'}: gate {args.min_score:.2f} on gateable metrics -> {out / 'qa_latest.json'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
