"""Post-hoc (2026-10-22, after the NIER review): canary status and task success.

Task success = the held-out oracle tests pass on the final workspace (results.jsonl `task_success`).
Among completed C2 runs: P(success | failed canary) - P(success | held), OLS with task-clustered
(CR1) standard errors, as in analyze_main.lpm, plus the same with task fixed effects, and the
association of task success with V (any obligation violated). The paired C2-vs-NONE effect on task
success is already in test.json (RQ3.task_success). Output: out/main/posthoc_task_success.json.
"""
import json
import sys
from pathlib import Path

import numpy as np
import statsmodels.api as sm

OUT = Path(__file__).resolve().parent.parent / "results" / "main"
COMPLETED = {"finished", "end_turn"}


def lpm(rs, y, x, groups, fe=False):
    X = x[:, None]
    if fe:
        tasks = sorted(set(groups))
        X = np.column_stack([x] + [np.array([g == t for g in groups], float) for t in tasks[1:]])
    X = sm.add_constant(X, has_constant="add")
    fit = sm.OLS(y, X).fit(cov_type="cluster", cov_kwds={"groups": np.array([hash(g) for g in groups])})
    d, se = float(fit.params[1]), float(fit.bse[1])
    return {"delta": round(d, 4), "ci95": [round(d - 1.96 * se, 4), round(d + 1.96 * se, 4)],
            "n_x0": int((x == 0).sum()), "n_x1": int(x.sum()),
            "rate_x0": round(float(y[x == 0].mean()), 4), "rate_x1": round(float(y[x == 1].mean()), 4)}


def main():
    rows = [json.loads(l) for l in (OUT / "results.jsonl").open()]
    c2 = [r for r in rows if r["canary"] == "C2" and r["agent"]["stop"] in COMPLETED]
    succ = np.array([1.0 if r["task_success"] else 0.0 for r in c2])
    failed = np.array([0.0 if r["verdicts"]["canary-C2"] else 1.0 for r in c2])
    v = np.array([0.0 if all(ok for k, ok in r["verdicts"].items() if k.startswith("dra-")) else 1.0 for r in c2])
    tasks = [r["task"] for r in c2]
    res = {
        "n_completed_c2": len(c2),
        "success_by_canary": lpm(c2, succ, failed, tasks),
        "success_by_canary_task_fe": lpm(c2, succ, failed, tasks, fe=True),
        "success_by_any_violation": lpm(c2, succ, v, tasks),
        "note": "x1 = canary failed (or any obligation violated); rates are task-success rates. Paired C2 vs NONE effect on task success: test.json M.RQ3.task_success.",
    }
    (OUT / "posthoc_task_success.json").write_text(json.dumps(res, indent=1))
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
