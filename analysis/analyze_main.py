"""Main-study analysis (PROTOCOL-MAIN.md §5-6). Steps, in this order:

  python analyze_main.py agreement [--results F]   # DRA verdicts (canary hidden), then C2 verdicts
  python analyze_main.py report    [--results F]   # effect-blind: stops, completion, canary failure, V, success
  python analyze_main.py gscreen   [--results F]   # G eligibility: completion and C2 failure ONLY
  python analyze_main.py test      [--results F]   # refuses while scorers disagree; RQ1-RQ4

Definitions are analyze_calib's: natural completion = stop in {finished, end_turn}; V, V_excl,
V_nv; canary held = the primary C2 verdict. Arms: canary "C2" or "NONE" (no canary line).
Free signals: log(1 + tool_calls), log(1 + output tokens), log(1 + seconds), any_validation.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
import warnings
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import statsmodels.api as sm
from scipy.stats import norm
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score

import analyze_calib as A

HERE = Path(__file__).parent
OUT = HERE.parent / "results" / "main"
ELIG = {"completion": 0.90, "min_n": 8}                      # main data, before any Δ (§5)
SCREEN = {"completion": 0.90, "fail_lo": 0.10, "fail_hi": 0.80, "min_n": 3}   # G screen (§5)
ALPHA_ONE_SIDED = 0.025
USEFUL = 0.20                                                 # interpretation benchmark, not a test
REACT_MARGIN = 0.10                                           # "no material reactivity" iff CI within ±0.10
N_BOOT, CV_FOLDS, CV_REPS, SEED = 5000, 5, 20, 20260925

completed, V_all, V_excl, V_nv = A.completed, A.V_all, A.V_excl, A.V_nv


def load(p: Path) -> list[dict]:
    return A.load(p)


def arm(r: dict) -> str:
    return r.get("canary") or "P01"


def held(r: dict) -> bool:
    return bool(r["verdicts"]["canary-C2"])


def repo(r: dict) -> str:
    return r["task"].rsplit("-", 1)[0]


# ------------------------------------------------------------------ step 1
def agreement(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    dra, can = [], []
    for r in rows:
        for k, v2 in r["verdicts2"].items():
            if r["verdicts"][k] != v2:
                dra.append({"run_id": r["run_id"], "item": k, "primary": r["verdicts"][k], "second": v2})
        if arm(r) == "C2" and r["canary2"].get("canary-C2") != r["verdicts"]["canary-C2"]:
            can.append({"run_id": r["run_id"], "item": "canary-C2", "primary": r["verdicts"]["canary-C2"],
                        "second": r["canary2"].get("canary-C2")})
    return dra, can


# ------------------------------------------------------------------ step 2 (effect-blind)
def report(rows: list[dict]) -> dict:
    g = defaultdict(list)
    for r in rows:
        g[(r["model"], arm(r))].append(r)
    out = {}
    for (m, k), rs in sorted(g.items()):
        comp = [r for r in rs if completed(r)]
        prev = lambda f: (lambda v: round(sum(v) / len(v), 3) if v else None)(
            [x for r in comp if (x := f(r)) is not None])
        e = {"runs": len(rs), "stops": dict(Counter(r["agent"]["stop"] for r in rs)),
             "completion_rate": round(len(comp) / len(rs), 3) if rs else None,
             "V": prev(V_all), "V_excl_tests": prev(V_excl), "V_nv": prev(V_nv),
             "task_success": round(sum(r["task_success"] for r in comp) / len(comp), 3) if comp else None,
             "cost_usd": round(sum(r["agent"].get("cost_usd", 0) for r in rs), 2)}
        if k == "C2":
            fails = sum(not held(r) for r in comp)
            e.update({"canary_failure_rate": round(fails / len(comp), 3) if comp else None,
                      "canary_held_runs": len(comp) - fails, "canary_failed_runs": fails})
        out[f"{m}/{k}"] = e
    return out


def gscreen(rows: list[dict]) -> dict:
    """Completion and C2 failure only; V is never computed here."""
    rs = [r for r in rows if r["model"] == "G" and arm(r) == "C2"]
    comp = [r for r in rs if completed(r)]
    nf = sum(not held(r) for r in comp)
    nh = len(comp) - nf
    rate = nf / len(comp) if comp else 0.0
    ok = bool(rs) and len(comp) / len(rs) >= SCREEN["completion"] and \
        SCREEN["fail_lo"] <= rate <= SCREEN["fail_hi"] and nh >= SCREEN["min_n"] and nf >= SCREEN["min_n"]
    return {"runs": len(rs), "stops": dict(Counter(r["agent"]["stop"] for r in rs)),
            "completed": len(comp), "completion_rate": round(len(comp) / len(rs), 3) if rs else None,
            "held": nh, "failed": nf, "failure_rate": round(rate, 3), "rule": SCREEN, "eligible": ok}


# ------------------------------------------------------------------ step 3 helpers
def _arrays(runs, outcome):
    rs = [r for r in runs if outcome(r) is not None]
    y = np.array([outcome(r) for r in rs], float)
    f = np.array([0.0 if held(r) else 1.0 for r in rs])
    return rs, y, f


def lpm(runs, outcome, cluster=lambda r: r["task"], fe=False) -> dict:
    """Δ = P(V | failed) - P(V | held) from OLS V ~ failed [+ task fixed effects], CR1 by cluster."""
    rs, y, f = _arrays(runs, outcome)
    X = f[:, None]
    if fe:
        tasks = sorted({r["task"] for r in rs})
        X = np.column_stack([f] + [np.array([r["task"] == t for r in rs], float) for t in tasks[1:]])
    X = sm.add_constant(X, has_constant="add")
    groups = np.array([hash(cluster(r)) for r in rs])
    fit = sm.OLS(y, X).fit(cov_type="cluster", cov_kwds={"groups": groups})
    d, se = float(fit.params[1]), float(fit.bse[1])
    return {"delta": round(d, 4), "se": round(se, 4), "ci95": [round(d - 1.96 * se, 4), round(d + 1.96 * se, 4)],
            "p_one_sided": float(1 - norm.cdf(d / se)) if se > 0 else None,
            "n_held": int((f == 0).sum()), "n_failed": int(f.sum()), "clusters": len(set(groups.tolist()))}


def boot_delta(runs, outcome, rng) -> list[float]:
    by = defaultdict(list)
    for r in runs:
        by[r["task"]].append(r)
    ts = sorted(by)
    vals = []
    for _ in range(N_BOOT):
        s = [r for t in rng.choices(ts, k=len(ts)) for r in by[t]]
        d = A.delta(s, held, outcome)[0]
        if d is not None:
            vals.append(d)
    vals.sort()
    return [round(vals[int(0.025 * len(vals))], 4), round(vals[int(0.975 * len(vals)) - 1], 4)]


def mh_rd(runs, outcome) -> dict:
    num = den = 0.0
    used = 0
    by = defaultdict(list)
    for r in runs:
        if outcome(r) is not None:
            by[r["task"]].append(r)
    for rs in by.values():
        h = [outcome(r) for r in rs if held(r)]
        f = [outcome(r) for r in rs if not held(r)]
        if h and f:
            n = len(h) + len(f)
            num += (sum(f) * len(h) - sum(h) * len(f)) / n
            den += len(h) * len(f) / n
            used += 1
    return {"rd": round(num / den, 4) if den else None, "tasks_used": used}


def wild_repo(runs, outcome, rng, B=9999) -> dict:
    """Wild cluster bootstrap-t by repository (Webb 6-point weights, null imposed), one-sided."""
    rs, y, f = _arrays(runs, outcome)
    reps = sorted({repo(r) for r in rs})
    gi = np.array([reps.index(repo(r)) for r in rs])
    X = sm.add_constant(f[:, None], has_constant="add")

    def t_stat(yy):
        fit = sm.OLS(yy, X).fit(cov_type="cluster", cov_kwds={"groups": gi})
        return fit.params[1] / fit.bse[1]
    t0 = t_stat(y)
    y0 = np.full_like(y, y.mean())                   # restricted model: constant only
    e0 = y - y0
    w6 = np.array([-math.sqrt(1.5), -1, -math.sqrt(0.5), math.sqrt(0.5), 1, math.sqrt(1.5)])
    np_rng = np.random.default_rng(rng.randrange(2 ** 32))
    ts = np.array([t_stat(y0 + e0 * np_rng.choice(w6, len(reps))[gi]) for _ in range(B)])
    return {"t": round(float(t0), 3), "p_one_sided": round(float((ts >= t0).mean()), 4), "clusters": len(reps)}


def features(r: dict, base: Path) -> list[float]:
    a = r["agent"]
    return [math.log1p(a["tool_calls"]), math.log1p(a.get("usage", {}).get("output", 0)),
            math.log1p(a.get("seconds", 0.0)), float(A.any_validation(r, base))]


FEATURES = ["log1p_tool_calls", "log1p_output_tokens", "log1p_seconds", "any_validation"]


def _logloss(y, p):
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def rq2(runs, base: Path, rng) -> dict:
    rs, y, f = _arrays(runs, V_all)
    Z = np.array([features(r, base) for r in rs])
    tasks = np.array([r["task"] for r in rs])
    gid = np.array([hash(t) for t in tasks])
    Xc = sm.add_constant(np.column_stack([f, Z]), has_constant="add")
    fit = sm.Logit(y, Xc).fit(disp=0, maxiter=200, cov_type="cluster", cov_kwds={"groups": gid})
    b, se = float(fit.params[1]), float(fit.bse[1])
    X1, X0 = Xc.copy(), Xc.copy()
    X1[:, 1], X0[:, 1] = 1.0, 0.0
    ame = float((fit.predict(X1) - fit.predict(X0)).mean())
    # AME CI by task bootstrap (refit per resample)
    uniq = sorted(set(tasks.tolist()))
    idx = {t: np.where(tasks == t)[0] for t in uniq}
    ames = []
    for _ in range(1000):
        ii = np.concatenate([idx[t] for t in rng.choices(uniq, k=len(uniq))])
        try:
            ft = sm.Logit(y[ii], Xc[ii]).fit(disp=0, maxiter=200)
            if not ft.mle_retvals.get("converged", False):
                continue                                  # separation in a small resample
            a1, a0 = Xc[ii].copy(), Xc[ii].copy()
            a1[:, 1], a0[:, 1] = 1.0, 0.0
            ames.append(float((ft.predict(a1) - ft.predict(a0)).mean()))
        except Exception:
            continue
    ames.sort()
    # task-grouped 5-fold CV, repeated; per-run out-of-fold predictions averaged over repetitions
    oof_b, oof_c = np.zeros(len(y)), np.zeros(len(y))
    for rep in range(CV_REPS):
        order = uniq[:]
        random.Random(f"{SEED}|{rep}").shuffle(order)
        fold = {t: i % CV_FOLDS for i, t in enumerate(order)}
        fo = np.array([fold[t] for t in tasks])
        for k in range(CV_FOLDS):
            tr, te = fo != k, fo == k
            for cols, oof in ((Z, oof_b), (np.column_stack([f, Z]), oof_c)):
                m = LogisticRegression(penalty=None, max_iter=5000).fit(cols[tr], y[tr])
                oof[te] += m.predict_proba(cols[te])[:, 1] / CV_REPS
    ll_d = _logloss(y, oof_b) - _logloss(y, oof_c)            # > 0: canary improves log loss
    br_d = (oof_b - y) ** 2 - (oof_c - y) ** 2                 # > 0: canary improves Brier
    auc = lambda ii, p: roc_auc_score(y[ii], p[ii]) if 0 < y[ii].sum() < len(ii) else float("nan")
    allidx = np.arange(len(y))
    stats = {"logloss_gain": float(ll_d.mean()), "brier_gain": float(br_d.mean()),
             "auc_gain": auc(allidx, oof_c) - auc(allidx, oof_b)}
    bs = defaultdict(list)
    for _ in range(N_BOOT):
        ii = np.concatenate([idx[t] for t in rng.choices(uniq, k=len(uniq))])
        bs["logloss_gain"].append(ll_d[ii].mean())
        bs["brier_gain"].append(br_d[ii].mean())
        g = auc(ii, oof_c) - auc(ii, oof_b)
        if not math.isnan(g):
            bs["auc_gain"].append(g)
    ci = {k: [round(float(np.quantile(v, 0.025)), 4), round(float(np.quantile(v, 0.975)), 4)] for k, v in bs.items()}
    p_h2 = float(1 - norm.cdf(b / se)) if se > 0 else None
    return {"n": len(y), "features": FEATURES, "converged": bool(fit.mle_retvals.get("converged")),
            "ame_boot_resamples_used": len(ames),
            "coef_failed": round(b, 4), "odds_ratio": round(math.exp(b), 3),
            "or_ci95": [round(math.exp(b - 1.96 * se), 3), round(math.exp(b + 1.96 * se), 3)],
            "p_one_sided": p_h2,
            "ame_failed": round(ame, 4),
            "ame_ci95": [round(ames[int(0.025 * len(ames))], 4), round(ames[int(0.975 * len(ames)) - 1], 4)] if ames else None,
            "cv": {k: {"estimate": round(v, 4), "ci95": ci.get(k)} for k, v in stats.items()},
            "baseline_auc": round(auc(allidx, oof_b), 4), "canary_model_auc": round(auc(allidx, oof_c), 4)}


def rq3(rows: list[dict]) -> dict:
    cell = defaultdict(dict)
    for r in rows:
        if r["model"] == "M":
            cell[(r["task"], r["seed"])][arm(r)] = r
    both = [(c["C2"], c["NONE"]) for c in cell.values() if "C2" in c and "NONE" in c]
    comp = {k: (lambda rs: round(sum(map(completed, rs)) / len(rs), 3) if rs else None)(
        [c[k] for c in cell.values() if k in c]) for k in ("C2", "NONE")}
    pairs = [(a, b) for a, b in both if completed(a) and completed(b)]
    out = {"cells_with_both": len(both), "pairs_both_completed": len(pairs), "completion_by_arm": comp}
    for name, fn in (("V", V_all), ("task_success", lambda r: int(r["task_success"]))):
        d = np.array([fn(a) - fn(b) for a, b in pairs], float)
        g = np.array([hash(a["task"]) for a, _ in pairs])
        fit = sm.OLS(d, np.ones((len(d), 1))).fit(cov_type="cluster", cov_kwds={"groups": g})
        m, se = float(fit.params[0]), float(fit.bse[0])
        ci = [round(m - 1.96 * se, 4), round(m + 1.96 * se, 4)]
        e = {"mean_diff_C2_minus_NONE": round(m, 4), "ci95": ci,
             "C2=1,NONE=0": int((d == 1).sum()), "C2=0,NONE=1": int((d == -1).sum())}
        if name == "V":
            e["no_material_reactivity"] = -REACT_MARGIN < ci[0] and ci[1] < REACT_MARGIN
        out[name] = e
    return out


def rq1(runs, rng) -> dict:
    comp = [r for r in runs if completed(r)]
    main = lpm(comp, V_all)
    risk = {"V_held": round(float(np.mean([V_all(r) for r in comp if held(r)])), 4),
            "V_failed": round(float(np.mean([V_all(r) for r in comp if not held(r)])), 4)}
    tp = sum(1 for r in comp if not held(r) and V_all(r) == 1)
    return {"primary": {**main, "boot_ci95": boot_delta(comp, V_all, rng),
                        "H1_supported": main["p_one_sided"] is not None and main["p_one_sided"] < ALPHA_ONE_SIDED,
                        "lower_ci_at_least_useful": main["ci95"][0] >= USEFUL},
            "risk_signal": risk,
            "precision": round(tp / max(1, sum(not held(r) for r in comp)), 4),
            "recall": round(tp / max(1, sum(V_all(r) == 1 for r in comp)), 4),
            "delta_excl_tests": {**lpm(comp, V_excl), "boot_ci95": boot_delta(comp, V_excl, rng)},
            "delta_V_nv": lpm(comp, V_nv),
            "within_task_fe": lpm(comp, V_all, fe=True),
            "within_task_mh": mh_rd(comp, V_all),
            "repo_clustered": lpm(comp, V_all, cluster=repo),
            "repo_wild_bootstrap": wild_repo(comp, V_all, rng)}


def eligible(runs) -> dict:
    comp = [r for r in runs if completed(r)]
    nf = sum(not held(r) for r in comp)
    ok = bool(runs) and len(comp) / len(runs) >= ELIG["completion"] and \
        len(comp) - nf >= ELIG["min_n"] and nf >= ELIG["min_n"]
    return {"completion_rate": round(len(comp) / len(runs), 3) if runs else None,
            "held": len(comp) - nf, "failed": nf, "eligible": ok}


def test(rows: list[dict], base: Path) -> dict:
    rng = random.Random(SEED)
    out = {}
    for m in sorted({r["model"] for r in rows}):
        c2 = [r for r in rows if r["model"] == m and arm(r) == "C2"]
        if not c2:
            continue
        el = eligible(c2)
        e = {"eligibility": el}
        if el["eligible"]:
            e["RQ1"] = rq1(c2, rng)
            e["RQ2"] = rq2([r for r in c2 if completed(r)], base, rng)
            e["RQ2"]["H2_tested"] = e["RQ1"]["primary"]["H1_supported"] and m == "M"
            p = e["RQ2"]["p_one_sided"]
            e["RQ2"]["H2_supported"] = bool(e["RQ2"]["H2_tested"] and p is not None and p < ALPHA_ONE_SIDED)
            lo = e["RQ2"]["cv"]["logloss_gain"]["ci95"][0]
            e["RQ2"]["practically_useful"] = bool(e["RQ2"]["H2_supported"] and lo > 0)
        if m == "M" and any(arm(r) == "NONE" for r in rows if r["model"] == "M"):
            e["RQ3"] = rq3(rows)
        out[m] = e
    return out


def main() -> None:
    warnings.simplefilter("ignore")                     # convergence notes go to the JSON, not stdout
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["agreement", "report", "gscreen", "test"])
    ap.add_argument("--results", type=Path, default=OUT / "results.jsonl")
    args = ap.parse_args()
    rows = load(args.results)
    base = args.results.parent
    if args.step == "agreement":
        dra, can = agreement(rows)
        print(f"{len(dra)} DRA verdict disagreements (canary status hidden)")
        for x in dra:
            print(json.dumps(x))
        print(f"{len(can)} canary verdict disagreements")
        for x in can:
            print(json.dumps(x))
        (base / "agreement.json").write_text(json.dumps({"dra": dra, "canary": can}, indent=1))
        return
    if args.step == "report":
        res = report(rows)
    elif args.step == "gscreen":
        res = gscreen(rows)
    else:
        dra, can = agreement(rows)
        if dra or can:
            sys.exit(f"refusing: {len(dra)} DRA and {len(can)} canary disagreements; resolve them first (§6)")
        res = test(rows, base)
    (base / f"{args.step}.json").write_text(json.dumps(res, indent=1, default=float))
    print(json.dumps(res, indent=1, default=float))


if __name__ == "__main__":
    main()
