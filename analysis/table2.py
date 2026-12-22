#!/usr/bin/env python3
"""Paper Table II replication: share of completed canary-arm runs violating each
checkable obligation when the canary held vs failed.

  python table2.py [--results results/main/results.jsonl] [--out results/main/table2.json]

The three judgment-rule rows of the paper (concise comments, minimal diffs, descriptive
names) are NOT produced here: they require the two LLM judges and author adjudication
described in the paper and are outside this replication (see prereg/AMENDMENTS.md).
"""
from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
NATURAL = ("finished", "end_turn")
DRAS = ["dra-ruff", "dra-format", "dra-mypy", "dra-tests", "dra-changelog",
        "dra-test-added", "dra-commit"]
ORDER = ["dra-commit", "dra-ruff", "dra-tests", "dra-changelog", "dra-format",
         "dra-mypy", "dra-test-added"]


def wilson(k: int, n: int) -> list[float] | None:
    if n == 0:
        return None
    z = 1.96
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return [round(max(0.0, c - h), 4), round(min(1.0, c + h), 4)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", type=Path, default=ROOT / "results" / "main" / "results.jsonl")
    ap.add_argument("--out", type=Path, default=ROOT / "results" / "main" / "table2.json")
    args = ap.parse_args()
    rows = [json.loads(l) for l in args.results.read_text(encoding="utf-8").splitlines() if l]
    c2 = [r for r in rows if r.get("canary") == "C2" and r["agent"]["stop"] in NATURAL]
    held = [r for r in c2 if r["verdicts"]["canary-C2"]]
    failed = [r for r in c2 if not r["verdicts"]["canary-C2"]]
    out = {"completed_c2": len(c2), "held": len(held), "failed": len(failed), "rows": {}}

    def add(name: str, label: str, present_rule):
        def stats(rs):
            xs = [r for r in rs if present_rule(r)]
            n = len(xs)
            v = sum(1 for r in xs if not r["verdicts"][name])
            return {"n": n, "violated": v, "rate": round(v / n, 4) if n else None,
                    "ci95": wilson(v, n)}
        h, f = stats(held), stats(failed)
        diff = round(f["rate"] - h["rate"], 4) if h["rate"] is not None and f["rate"] is not None else None
        out["rows"][name] = {"label": label, "held": h, "failed": f, "diff_failed_minus_held": diff}

    # "At least one checkable obligation" (paper Table II first row: all completed runs)
    def at_least_one(rs):
        xs = []
        for r in rs:
            dras = [x["id"] for x in r["items"] if x["role"] == "DRA"]
            if dras:
                xs.append(int(any(not r["verdicts"][d] for d in dras)))
        return {"n": len(xs), "violated": sum(xs),
                "rate": round(sum(xs) / len(xs), 4) if xs else None,
                "ci95": wilson(sum(xs), len(xs))}
    h, f = at_least_one(held), at_least_one(failed)
    out["rows"]["any_obligation"] = {
        "label": "At least one checkable obligation", "held": h, "failed": f,
        "diff_failed_minus_held": round(f["rate"] - h["rate"], 4)
        if h["rate"] is not None and f["rate"] is not None else None}

    labels = {
        "dra-commit": "Commit", "dra-ruff": "Linting", "dra-tests": "Testing",
        "dra-changelog": "Changelog", "dra-format": "Formatting",
        "dra-mypy": "Type checking", "dra-test-added": "Test file",
    }
    for d in ORDER:
        add(d, labels[d], lambda r, d=d: any(x["id"] == d and x["role"] == "DRA" for x in r["items"]))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
