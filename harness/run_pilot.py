#!/usr/bin/env python3
"""Orchestrate a pilot or main batch of isolated pi canary runs.

Starts the recording proxy, expands (task x seed x arm), runs with a bounded thread
pool, appends one row per run to <results-dir>/results.jsonl, and writes traces and
artifacts in the paper replication-package layout so the frozen analysis scripts run
unchanged.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import pathlib
import sys
import threading
import time
import traceback

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import proxy as proxymod  # noqa: E402
import runner  # noqa: E402
import workspace as wsmod  # noqa: E402


def load_bundles() -> dict:
    return json.loads((ROOT / "dataset" / "bundles.json").read_text(encoding="utf-8"))["bundles"]


def done_keys(results_path: pathlib.Path) -> set[tuple]:
    done = set()
    if results_path.exists():
        for ln in results_path.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                try:
                    r = json.loads(ln)
                except Exception:
                    continue
                if r.get("agent", {}).get("stop") == "harness_error":
                    continue
                done.add((r["task"], r["seed"], r.get("canary") or "NONE"))
    return done


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", default="all")
    ap.add_argument("--seeds", default="301-308")
    ap.add_argument("--arms", default="C2")
    ap.add_argument("--results-dir", default=str(ROOT / "results" / "pilot"))
    ap.add_argument("--work-root", default="/work/canary-work")
    ap.add_argument("--repos-dir", default="/root/canary/repos")
    ap.add_argument("--venvs-root", default="/opt/canary-venvs")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--timeout", type=int, default=3600)
    ap.add_argument("--proxy-port", type=int, default=18080)
    ap.add_argument("--budget", type=float, default=30.0)
    ap.add_argument("--reserve-per-run", type=float, default=0.30)
    ap.add_argument("--max-runs", type=int, default=0)
    ap.add_argument("--keep-workspaces", action="store_true")
    ap.add_argument("--no-proxy", action="store_true", help="do not start proxy (external proxy)")
    args = ap.parse_args()

    results_dir = pathlib.Path(args.results_dir).resolve()
    work_root = pathlib.Path(args.work_root).resolve()
    repos_dir = pathlib.Path(args.repos_dir).resolve()
    venvs_root = pathlib.Path(args.venvs_root).resolve()
    results_dir.mkdir(parents=True, exist_ok=True)
    work_root.mkdir(parents=True, exist_ok=True)

    bundles = load_bundles()
    tasks = wsmod.all_tasks() if args.tasks == "all" else [t.strip() for t in args.tasks.split(",") if t.strip()]
    if "-" in args.seeds and "," not in args.seeds:
        a, b = args.seeds.split("-")
        seeds = list(range(int(a), int(b) + 1))
    else:
        seeds = [int(x) for x in args.seeds.split(",") if x.strip()]
    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    for a in arms:
        if a not in ("C2", "NONE"):
            raise SystemExit(f"unknown arm {a}")
    cells = [{"task": t, "seed": s, "arm": a} for a in arms for t in tasks for s in seeds]

    results_path = results_dir / "results.jsonl"
    done = done_keys(results_path)
    pending = [c for c in cells if (c["task"], c["seed"], c["arm"]) not in done]
    if args.max_runs:
        pending = pending[: args.max_runs]

    api_key = os.environ.get("CANARY_API_KEY") or proxymod.load_magpie_key()
    proxy = None
    proxy_port = args.proxy_port
    if not args.no_proxy:
        proxy = proxymod.RecordingProxy(proxy_port, results_dir, "https://magpie.naqerl.com", api_key)
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        proxy_port = proxy.port

    plan = {
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "tasks": tasks, "seeds": seeds, "arms": arms, "cells": len(cells),
        "pending": len(pending), "workers": args.workers, "timeout_s": args.timeout,
        "model": runner.MODEL_FULL, "thinking": runner.THINKING,
        "max_tool_calls": runner.MAX_TOOL_CALLS, "max_cost_usd": runner.MAX_COST_USD,
        "max_context_tokens": runner.CONTEXT_WINDOW, "max_tokens": runner.MAX_TOKENS,
        "budget_usd": args.budget, "results_dir": str(results_dir),
    }
    (results_dir / "plan.json").write_text(json.dumps(plan, indent=2))

    ctx = {
        "proxy_port": proxy_port, "results_dir": str(results_dir),
        "work_root": str(work_root), "repos_dir": repos_dir,
        "venvs_root": venvs_root, "api_key": api_key,
        "timeout_s": args.timeout, "keep_workspaces": args.keep_workspaces,
        "bundles": bundles,
    }
    lock = threading.Lock()
    state = {"spent": 0.0, "stop": False, "fails": 0}
    # resume spend from existing rows (sum recorded list cost)
    if results_path.exists():
        for ln in results_path.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                try:
                    state["spent"] += float(json.loads(ln)["agent"].get("cost_usd", 0.0))
                except Exception:
                    pass
    t_start = time.time()
    done_n = 0

    def work(cell: dict) -> None:
        nonlocal done_n
        with lock:
            if state["stop"] or state["spent"] + args.workers * args.reserve_per_run > args.budget:
                state["stop"] = True
                return
        try:
            row = runner.run_one(ctx, cell["task"], cell["seed"], cell["arm"])
            with lock:
                with results_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row) + "\n")
                state["spent"] += float(row.get("agent", {}).get("cost_usd", 0.0) or 0.0)
                if row.get("agent", {}).get("stop") == "harness_error":
                    state["fails"] += 1
                else:
                    state["fails"] = 0
                done_n += 1
                print(f"[{done_n}/{len(pending)}] {row['run_id']} stop={row['agent']['stop']} "
                      f"calls={row['agent']['tool_calls']} ok={row['task_success']} "
                      f"cost=${row['agent'].get('cost_usd', 0):.4f} (total ${state['spent']:.2f}) "
                      f"t={row['agent']['seconds']:.1f}s", flush=True)
        except Exception as e:
            print(f"FAILED {cell}: {str(e)[-300:]}", flush=True)
            with lock:
                state["fails"] += 1
                if state["fails"] >= 6:
                    state["stop"] = True
                    print("FAILURE STOP", flush=True)

    if pending:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
            list(ex.map(work, pending))
    elapsed = time.time() - t_start
    summary = {
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "elapsed_s": round(elapsed, 2), "planned": len(cells),
        "completed_now": done_n, "spent_usd": round(state["spent"], 6),
        "budget_usd": args.budget, "stopped_by_budget": state["stop"],
        "plan": plan,
    }
    (results_dir / "run_summary.json").write_text(json.dumps(summary, indent=2))
    print(f"done: {done_n} runs in {elapsed:.1f}s, spent ${state['spent']:.4f} -> {results_dir}", flush=True)
    if proxy:
        proxy.shutdown()


if __name__ == "__main__":
    main()
