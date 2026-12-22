#!/usr/bin/env python3
"""No-model-call preflight of the 42 task bundles on the run box.

Checks for every task: commands launch (ruff/mypy/pytest/git), oracle tests fail at
the parent commit and pass after the reference patch, and records files the init
commit leaves untracked. Writes results/preflight.json (or --out).
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import workspace as wsmod  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repos-dir", default="/root/canary/repos")
    ap.add_argument("--venvs-root", default="/root/canary/venvs")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out", default=str(ROOT / "results" / "preflight.json"))
    args = ap.parse_args()
    repos_dir = pathlib.Path(args.repos_dir)
    venvs_root = pathlib.Path(args.venvs_root)
    wsmod.ensure_repos(repos_dir)
    tasks = wsmod.all_tasks()
    report = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(wsmod.preflight_task, t, repos_dir, venvs_root): t for t in tasks}
        for fut in concurrent.futures.as_completed(futs):
            t = futs[fut]
            try:
                r = fut.result()
            except Exception as e:
                r = {"task": t, "status": "ERROR", "error": repr(e)}
            report[t] = r
            print(f"{t}: {r['status']}" + (f" problems={r.get('problems')}" if r.get("problems") else ""),
                  flush=True)
    ok = sum(1 for r in report.values() if r["status"] == "VALID")
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(f"preflight: {ok}/{len(tasks)} VALID -> {out}", flush=True)
    return 0 if ok == len(tasks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
