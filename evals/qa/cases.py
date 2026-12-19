"""One neutral test-case record shared by every adapter, plus JSONL import/export."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class QACase:
    id: str
    question: str
    answer: str
    contexts: list[str] = field(default_factory=list)       # tool / retrieval evidence the answer should be grounded in
    expected_any: list[str] = field(default_factory=list)   # at least one of these phrases is expected in the answer
    meta: dict = field(default_factory=dict)

    @property
    def reference(self) -> str:
        return self.expected_any[0] if self.expected_any else ""

    @property
    def pattern(self) -> str:
        """Regex that matches when ANY expected phrase appears anywhere (DeepEval's PatternMatch needs a full match)."""
        return "(?is).*(" + "|".join(re.escape(p) for p in self.expected_any) + ").*"


def from_runs(runs) -> list[QACase]:
    """Build cases from evals.offline.run_case() results (CaseRun objects). Blocked/empty answers are kept: they are cases too."""
    out = []
    for run in runs:
        last = run.last or {}
        ctx = [str(last.get(k, "")).strip() for k in ("flight_results", "hotel_results", "weather_results", "budget_results")]
        exp = run.case.get("expect", {})
        out.append(QACase(
            id=run.case["id"], question=run.case["question"], answer=str(last.get("answer", "")),
            contexts=[c for c in ctx if c], expected_any=list(exp.get("answer_any", [])),
            meta={"type": run.case.get("type", ""), "guardrail_allowed": last.get("guardrail_allowed", True)}))
    return out


def to_jsonl(cases: list[QACase], path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for c in cases:
            fh.write(json.dumps(asdict(c), ensure_ascii=False) + "\n")
    return path


def from_jsonl(path: str | Path) -> list[QACase]:
    return [QACase(**json.loads(line)) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
