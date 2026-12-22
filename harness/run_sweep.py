#!/usr/bin/env python3
"""Prepared main-sweep launcher. Inert unless --confirm-go is supplied.

  python3 harness/run_sweep.py --endpoint primary             # dry-run plan
  python3 harness/run_sweep.py --endpoint primary --confirm-go
  python3 harness/run_sweep.py --endpoint reactivity --confirm-go

Reads harness/sweep_config.json, validates the expected run count, and launches
run_pilot.py with the configured workers/timeout/results settings. The budget is
the owner's remaining $30 cap minus spend already recorded in results/.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import shlex
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import workspace as wsmod  # noqa: E402


def load_config() -> dict:
    cfg = json.loads((HERE / "sweep_config.json").read_text(encoding="utf-8"))
    for name, ep in cfg["endpoints"].items():
        expected = len(wsmod.all_tasks()) * 8
        if ep["expected_runs"] != expected:
            raise SystemExit(f"config error: {name} expected_runs={ep['expected_runs']} != {expected}")
    return cfg


def spent_so_far() -> float:
    total = 0.0
    for p in [ROOT / "results" / "pilot" / "results.jsonl",
              ROOT / "results" / "main" / "results.jsonl"]:
        if p.exists():
            for ln in p.read_text(encoding="utf-8").splitlines():
                if ln.strip():
                    try:
                        total += float(json.loads(ln)["agent"].get("cost_usd", 0.0) or 0.0)
                    except Exception:
                        pass
    return total


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint", choices=["primary", "reactivity"], default="primary")
    ap.add_argument("--confirm-go", action="store_true")
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--budget", type=float, default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    cfg = load_config()
    ep = cfg["endpoints"][args.endpoint]
    spent = spent_so_far()
    remaining = round((args.budget if args.budget is not None
                       else cfg["budget"]["owner_hard_cap_usd"] - spent), 4)
    cmd = [
        sys.executable, str(HERE / "run_pilot.py"),
        "--tasks", "all", "--seeds", ep["seeds"], "--arms", ",".join(ep["arms"]),
        "--results-dir", str(ROOT / ep["results_dir"]),
        "--workers", str(args.workers or ep["workers"]),
        "--timeout", str(ep["timeout_s"]),
        "--proxy-port", str(ep["proxy_port"]),
        "--budget", str(remaining),
    ]
    plan = {"endpoint": args.endpoint, "expected_runs": ep["expected_runs"],
            "spent_so_far_usd": round(spent, 4), "remaining_budget_usd": remaining,
            "results_dir": str(ROOT / ep["results_dir"]),
            "command": " ".join(shlex.quote(x) for x in cmd), "launched": False}
    if args.json:
        print(json.dumps(plan, indent=2))
    else:
        print(f"endpoint {args.endpoint}: {ep['expected_runs']} runs, "
              f"spent ${spent:.4f}, remaining budget ${remaining:.4f}")
        print("command:", plan["command"])
    if not args.confirm_go:
        print("DRY-RUN only (no sweep launched). Pass --confirm-go after the pilot and go-ahead.")
        return 0
    if remaining <= 0:
        print("REFUSING: no remaining budget", file=sys.stderr)
        return 2
    rc = subprocess.call(cmd, cwd=str(ROOT))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
