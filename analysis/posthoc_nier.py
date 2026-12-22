"""POST HOC (added 2026-09-26 after the NIER red team, paper-nier/REDTEAM-NIER-2026-09-26.md).
Not part of the frozen main-study analysis or the exploratory plan.

  B1  Δ adjusted for canary position, number of DRAs and policy length (OLS, task-clustered SE),
      with and without task fixed effects;
  B2  Δ on validation obligations only (ruff check, ruff format, mypy, full test suite);
  B3  sensitivity: the 25 canary runs that hit a limit, added back under two assumptions;
  B4  triage metrics at the canary's flag rate (precision, recall, lift).

  python posthoc_nier.py   # -> out/main/posthoc_nier.json
"""
from __future__ import annotations

import json
import random
from collections import defaultdict
from pathlib import Path

import numpy as np
import statsmodels.api as sm

import analyze_calib as A

OUT = Path(__file__).parent.parent / "results" / "main"
VALIDATION = {"dra-ruff", "dra-format", "dra-mypy", "dra-tests"}


def feats(r):
    items = r["items"]
    ci = next(i for i, x in enumerate(items) if x["role"] == "CANARY")
    return {"task": r["task"], "failed": 0.0 if r["verdicts"]["canary-C2"] else 1.0, "V": A.V_all(r),
            "relpos": ci / max(1, len(items) - 1), "n_dra": sum(x["role"] == "DRA" for x in items),
            "n_rules": len(items),
            "V_val": (lambda ds: None if not ds else int(any(not r["verdicts"][d] for d in ds)))(
                [x["id"] for x in items if x["role"] == "DRA" and x["id"] in VALIDATION])}


def ols(rows, y, xs, fe=False):
    rows = [r for r in rows if r[y] is not None]
    X = np.column_stack([[r[x] for r in rows] for x in xs])
    if fe:
        tasks = sorted({r["task"] for r in rows})
        X = np.column_stack([X] + [np.array([r["task"] == t for r in rows], float) for t in tasks[1:]])
    X = sm.add_constant(X, has_constant="add")
    g = np.array([hash(r["task"]) for r in rows])
    fit = sm.OLS(np.array([r[y] for r in rows], float), X).fit(cov_type="cluster", cov_kwds={"groups": g})
    b, se = float(fit.params[1]), float(fit.bse[1])
    return {"delta": round(b, 4), "ci95": [round(b - 1.96 * se, 4), round(b + 1.96 * se, 4)], "n": len(rows)}


def boot_diff(rows, y, rng, n=2000):
    by = defaultdict(list)
    for r in rows:
        if r[y] is not None:
            by[r["task"]].append(r)
    ts = sorted(by)

    def d(rs):
        f = [r[y] for r in rs if r["failed"]]
        h = [r[y] for r in rs if not r["failed"]]
        return sum(f) / len(f) - sum(h) / len(h) if f and h else None
    est = d([r for t in ts for r in by[t]])
    vals = sorted(v for v in (d([r for t in rng.choices(ts, k=len(ts)) for r in by[t]]) for _ in range(n)) if v is not None)
    return {"delta": round(est, 4), "ci95": [round(vals[int(.025 * len(vals))], 4), round(vals[int(.975 * len(vals)) - 1], 4)],
            "n": sum(len(v) for v in by.values())}


def main():
    rows_all = [json.loads(l) for l in (OUT / "results.jsonl").read_text().splitlines() if l]
    c2 = [r for r in rows_all if r["canary"] == "C2"]
    comp = [feats(r) for r in c2 if A.completed(r)]
    rng = random.Random(20260926)
    res = {}
    res["B1"] = {
        "unadjusted": ols(comp, "V", ["failed"]),
        "adj_position_ndra_length": ols(comp, "V", ["failed", "relpos", "n_dra", "n_rules"]),
        "adj_plus_task_fe": ols(comp, "V", ["failed", "relpos", "n_dra", "n_rules"], fe=True),
        "burden_frac_adj": None,
    }
    for r, raw in zip(comp, [r for r in c2 if A.completed(r)]):
        ds = [x["id"] for x in raw["items"] if x["role"] == "DRA"]
        r["burden_frac"] = sum(not raw["verdicts"][d] for d in ds) / len(ds) if ds else None
    res["B1"]["burden_frac_adj"] = ols(comp, "burden_frac", ["failed", "relpos", "n_dra", "n_rules"])
    # Which covariate does the adjusting: each one alone next to the canary.
    res["B1_decomposition"] = {k: ols(comp, "V", ["failed", k]) for k in ("relpos", "n_dra", "n_rules")}
    res["B1_decomposition_note"] = ("position adjustment alone raises delta (0.19); n_dra alone 0.06 [-0.03,0.15]; "
                                    "n_rules alone 0.01; confounder = policy load")
    # Per obligation, among completed runs whose policy contained it: violated that obligation,
    # unadjusted and adjusted for position and policy load (same model as B1).
    raw_comp = [r for r in c2 if A.completed(r)]
    per = {}
    for d in sorted({x["id"] for r in raw_comp for x in r["items"] if x["role"] == "DRA"}):
        rs = [dict(f, y=int(not r["verdicts"][d])) for f, r in zip(comp, raw_comp)
              if any(x["id"] == d and x["role"] == "DRA" for x in r["items"])]
        per[d] = {"unadj": ols(rs, "y", ["failed"]), "adj": ols(rs, "y", ["failed", "relpos", "n_dra", "n_rules"])}
    res["B1_per_obligation_adjusted"] = per
    res["B2"] = {"validation_only_unadjusted": boot_diff(comp, "V_val", rng),
                 "validation_only_adjusted": ols(comp, "V_val", ["failed", "relpos", "n_dra", "n_rules"])}
    cens = [r for r in c2 if not A.completed(r)]
    extra = []
    for r in cens:
        f = feats(r)
        extra.append(f)
    # (a) censored runs counted as canary failed AND violated; (b) as canary failed, V as recorded is undefined -> violated only
    a = comp + [dict(f, failed=1.0, V=1) for f in extra]
    b = comp + [dict(f, failed=0.0, V=1) for f in extra]
    res["B3"] = {"n_censored": len(cens), "stops": dict(__import__("collections").Counter(r["agent"]["stop"] for r in cens)),
                 "as_failed_and_violated": boot_diff(a, "V", rng),
                 "as_held_and_violated": boot_diff(b, "V", rng)}
    flagged = [r for r in comp if r["failed"]]
    viol = [r for r in comp if r["V"] == 1]
    tp = sum(1 for r in flagged if r["V"] == 1)
    rate = len(flagged) / len(comp)
    res["B4"] = {"flag_rate": round(rate, 4), "precision": round(tp / len(flagged), 4),
                 "base_rate": round(len(viol) / len(comp), 4), "recall": round(tp / len(viol), 4),
                 "lift_recall_over_flag_rate": round((tp / len(viol)) / rate, 3), "tp": tp,
                 "flagged": len(flagged), "violating": len(viol)}
    (OUT / "posthoc_nier.json").write_text(json.dumps(res, indent=1))
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
