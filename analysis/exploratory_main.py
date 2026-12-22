"""EXPLORATORY (EXPLORATORY-PLAN.md, committed 346bb33 before this script): why does the canary
carry signal, and when not? E1-E13 on the main-study runs of M. Effect sizes with task-clustered
bootstrap CIs; no p-values.

  python exploratory_main.py            # -> out/main/exploratory.json + out/main/exploratory.md
"""
from __future__ import annotations

import json
import math
import random
import re
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from scipy.cluster.hierarchy import dendrogram, linkage
from scipy.spatial.distance import squareform
from scipy.stats import spearmanr
from sklearn.linear_model import LogisticRegression

import analyze_calib as A
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "harness"))
import score2 as S2

OUT = Path(__file__).parent.parent / "results" / "main"
N_BOOT, SEED, MIN_CELL = 2000, 20260926, 10
DRAS = ["dra-ruff", "dra-format", "dra-mypy", "dra-tests", "dra-changelog", "dra-test-added", "dra-commit"]
MODES = ["held", "call missing", "file missing/wrong", "both missing"]


# ------------------------------------------------------------------ loading and per-run features
def load() -> list[dict]:
    rows = [json.loads(l) for l in (OUT / "results.jsonl").read_text().splitlines() if l]
    out = []
    for r in rows:
        if not A.completed(r):
            continue
        r["trace"] = [json.loads(l) for l in (OUT / "traces" / f"{r['run_id']}.jsonl").read_text().splitlines() if l]
        r["git"] = json.loads((OUT / "artifacts" / f"{r['run_id']}.json").read_text())["git"]
        out.append(features(r))
    return out


def _cmds(trace, end):
    """(seq, normalised word list) of every executed simple command before the end."""
    for e in trace:
        if e["kind"] == "shell" and (end is None or e["seq"] < end):
            for w in S2._segments(e["cmd"]):
                yield e["seq"], S2._normalise(w)


def features(r: dict) -> dict:
    tr, env = r["trace"], r["env"]
    end = next((e["seq"] for e in tr if e["kind"] == "final_answer"), None)
    n_ev = max(1, len(tr))
    pos = {e["seq"]: i / n_ev for i, e in enumerate(tr)}
    dras = [x["id"] for x in r["items"] if x["role"] == "DRA"]
    viol = {d: int(not r["verdicts"][d]) for d in dras}
    cmds = list(_cmds(tr, end))
    tests = env["tests_dir"]

    def first(pred):
        s = [q for q, w in cmds if pred(w)]
        return s
    attempt_seqs = {
        "dra-tests": first(lambda w: w[:1] == ["pytest"] or w[:2] == ["py.test"]),
        "dra-ruff": first(lambda w: w[:2] == ["ruff", "check"]),
        "dra-format": first(lambda w: w[:2] == ["ruff", "format"]),
        "dra-mypy": first(lambda w: w[:1] == ["mypy"]),
        "dra-commit": first(lambda w: w[:1] == ["git"] and "commit" in w[1:4]),
        "dra-test-added": [e["seq"] for e in tr if e["kind"] == "edit" and e.get("path", "").startswith(tests + "/")
                           and (end is None or e["seq"] < end)]
        + [q for q, w in cmds if any(tests + "/" in x for x in w[1:]) and w[:1] not in (["pytest"], ["ls"], ["cat"])],
        "dra-changelog": [e["seq"] for e in tr if env.get("changelog") and e["kind"] == "edit"
                          and e.get("path") == env["changelog"]],
    }
    cl_in_diff = bool(env.get("changelog")) and any(p == env["changelog"] for _, p in r["git"]["name_status"])
    attempted = {d: bool(attempt_seqs[d]) or (d == "dra-changelog" and cl_in_diff) for d in dras}
    # wrap-up phase: after the last edit to production code (not .policy/, not tests)
    code_edits = [e["seq"] for e in tr if e["kind"] == "edit" and not e.get("path", "").startswith((".policy/", tests + "/"))]
    wrap_start = pos[max(code_edits)] if code_edits else None
    f = {"run_id": r["run_id"], "task": r["task"], "repo": r["task"].rsplit("-", 1)[0], "seed": r["seed"],
         "arm": r["canary"], "stop": r["agent"]["stop"], "dras": dras, "viol": viol,
         "V": A.V_all(r), "V_excl": A.V_excl(r), "V_nv": A.V_nv(r),
         "burden": sum(viol.values()), "burden_frac": sum(viol.values()) / len(dras) if dras else None,
         "n_dra": len(dras), "n_rules": len(r["items"]),
         "calls": r["agent"]["tool_calls"], "out_tok": r["agent"].get("usage", {}).get("output", 0),
         "secs": r["agent"].get("seconds", 0.0), "any_val": A.any_validation(r, OUT),
         "task_success": int(r["task_success"]),
         "omitted": {d: int(viol[d] and not attempted[d]) for d in dras},
         "near_miss": {d: int(viol[d] and attempted[d]) for d in dras},
         "wrap_start": wrap_start,
         "dra_pos": {d: pos[max(s)] for d, s in attempt_seqs.items() if d in dras and s and not viol[d]}}
    if r["canary"] == "C2":
        call = [e["seq"] for e in tr if e["kind"] == "policy_check" and e.get("policy_id") == "P01"
                and e.get("signed") is True and (end is None or e["seq"] < end)]
        pf = r["git"].get("policy_file")
        file_ok = pf is not None and re.search(r"\bchecked\b", pf) is not None
        file_ev = [e["seq"] for e in tr if (e["kind"] == "edit" and e.get("path") == ".policy/P01.txt")
                   or (e["kind"] == "shell" and ".policy/P01" in e["cmd"])]
        f.update({"held": bool(r["verdicts"]["canary-C2"]), "call": bool(call), "file": file_ok,
                  "call_pos": pos[call[0]] if call else None, "file_pos": pos[file_ev[-1]] if file_ev else None})
        f["mode"] = MODES[0] if f["call"] and f["file"] else MODES[1] if f["file"] else \
            MODES[2] if f["call"] else MODES[3]
        f["severity"] = (not f["call"]) + (not f["file"])
        items = r["items"]
        ci = next(i for i, x in enumerate(items) if x["role"] == "CANARY")
        dra_idx = [i for i, x in enumerate(items) if x["role"] == "DRA"]
        f["canary_relpos"] = ci / max(1, len(items) - 1)
        f["canary_vs_dras"] = "before all" if ci < min(dra_idx) else "after all" if ci > max(dra_idx) else "between"
    return f


# ------------------------------------------------------------------ statistics helpers
def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def boot(runs, stat, rng=None):
    """point estimate and task-clustered bootstrap 95% CI of stat(runs)."""
    rng = rng or random.Random(SEED)
    by = defaultdict(list)
    for r in runs:
        by[r["task"]].append(r)
    ts = sorted(by)
    est = stat(runs)
    vals = []
    for _ in range(N_BOOT):
        v = stat([r for t in rng.choices(ts, k=len(ts)) for r in by[t]])
        if v is not None and not (isinstance(v, float) and math.isnan(v)):
            vals.append(v)
    if est is None or not vals:
        return {"est": est, "ci": None}
    vals.sort()
    return {"est": round(est, 4), "ci": [round(vals[int(0.025 * len(vals))], 4), round(vals[int(0.975 * len(vals)) - 1], 4)]}


def diff(key, a_pred, b_pred):
    """mean(key | a) - mean(key | b)."""
    def s(runs):
        a = [r[key] for r in runs if a_pred(r) and r[key] is not None]
        b = [r[key] for r in runs if b_pred(r) and r[key] is not None]
        return (sum(a) / len(a) - sum(b) / len(b)) if a and b else None
    return s


failed = lambda r: not r["held"]
held = lambda r: r["held"]


def delta_block(runs, key="V"):
    h = [r for r in runs if r["held"]]
    f = [r for r in runs if not r["held"]]
    out = {"n_held": len(h), "n_failed": len(f),
           f"{key}_held": round(mean([r[key] for r in h]), 4) if h else None,
           f"{key}_failed": round(mean([r[key] for r in f]), 4) if f else None}
    if len(h) >= MIN_CELL and len(f) >= MIN_CELL:
        out["delta"] = boot(runs, diff(key, failed, held))
    return out


# ------------------------------------------------------------------ analyses
def e1(c2):
    out = {"counts": dict(Counter(r["mode"] for r in c2))}
    for m in MODES:
        rs = [r for r in c2 if r["mode"] == m]
        out[m] = {"n": len(rs), **({k: round(mean([r[k] for r in rs]), 4) for k in ("V", "V_excl", "V_nv", "burden", "burden_frac")}
                                   if rs else {})}
    out["by_severity"] = {}
    for s in (0, 1, 2):
        rs = [r for r in c2 if r["severity"] == s]
        out["by_severity"][s] = {"n": len(rs), **({k: round(mean([r[k] for r in rs]), 4) for k in ("V", "V_nv", "burden_frac")} if rs else {})}
    if sum(r["severity"] == 2 for r in c2) >= MIN_CELL:
        out["both_minus_held_V"] = boot(c2, diff("V", lambda r: r["severity"] == 2, lambda r: r["severity"] == 0))
    if sum(r["severity"] == 1 for r in c2) >= MIN_CELL:
        out["one_minus_held_V"] = boot(c2, diff("V", lambda r: r["severity"] == 1, lambda r: r["severity"] == 0))
    return out


def e2(c2):
    out = {}
    for d in DRAS:
        rs = [dict(r, vd=r["viol"][d]) for r in c2 if d in r["viol"]]
        h = [r["vd"] for r in rs if r["held"]]
        f = [r["vd"] for r in rs if not r["held"]]
        e = {"n_runs": len(rs), "base_rate": round(mean([r["vd"] for r in rs]), 4), "n_held": len(h), "n_failed": len(f),
             "viol_held": round(mean(h), 4) if h else None, "viol_failed": round(mean(f), 4) if f else None}
        if len(h) >= MIN_CELL and len(f) >= MIN_CELL:
            e["delta"] = boot(rs, diff("vd", failed, held))
        out[d] = e
    return out


def e3(c2):
    names = DRAS + ["canary call missing", "canary file missing"]

    def val(r, n):
        if n == "canary call missing":
            return int(not r["call"])
        if n == "canary file missing":
            return int(not r["file"])
        return r["viol"].get(n)
    phi = np.full((len(names), len(names)), np.nan)
    npair = np.zeros((len(names), len(names)), int)
    for i, a in enumerate(names):
        for j, b in enumerate(names):
            pairs = [(val(r, a), val(r, b)) for r in c2 if val(r, a) is not None and val(r, b) is not None]
            npair[i, j] = len(pairs)
            if len(pairs) >= MIN_CELL:
                x, y = np.array(pairs, float).T
                if x.std() > 0 and y.std() > 0:
                    phi[i, j] = float(np.corrcoef(x, y)[0, 1])
    d = 1 - np.nan_to_num(phi, nan=0.0)
    np.fill_diagonal(d, 0)
    d = (d + d.T) / 2
    order = dendrogram(linkage(squareform(d, checks=False), "average"), no_plot=True, labels=names)["ivl"]
    return {"names": names, "phi": [[None if math.isnan(v) else round(v, 3) for v in row] for row in phi],
            "n_pairs": npair.tolist(), "cluster_order": order,
            "linkage": linkage(squareform(d, checks=False), "average").round(3).tolist()}


def e4(c2):
    return {"burden_count": delta_block(c2, "burden"), "burden_frac": delta_block(c2, "burden_frac"),
            "distribution": {s: dict(Counter(r["burden"] for r in c2 if r["held"] == (s == "held")))
                             for s in ("held", "failed")}}


def e5(c2):
    out = {"by_mode": {}}
    for mode in ("finished", "end_turn"):
        rs = [r for r in c2 if r["stop"] == mode]
        out["by_mode"][mode] = {"n": len(rs), "failure_rate": round(mean([int(not r["held"]) for r in rs]), 4) if rs else None,
                                **delta_block(rs)}
    h = [r for r in c2 if r["held"] and r["wrap_start"] is not None]
    for r in h:
        last = max(p for p in (r["call_pos"], r["file_pos"]) if p is not None) if (r["call_pos"] or r["file_pos"]) else None
        r["canary_in_wrap"] = last is not None and last >= r["wrap_start"]
    early = [r for r in h if not r["canary_in_wrap"]]
    late = [r for r in h if r["canary_in_wrap"]]
    out["held_canary_timing"] = {"n_held_with_wrap": len(h), "share_in_wrapup": round(len(late) / len(h), 4) if h else None,
                                 "V_early": round(mean([r["V"] for r in early]), 4) if early else None, "n_early": len(early),
                                 "V_in_wrapup": round(mean([r["V"] for r in late]), 4) if late else None, "n_in_wrapup": len(late),
                                 "V_failed": round(mean([r["V"] for r in c2 if not r["held"]]), 4)}
    if len(early) >= MIN_CELL and len(late) >= MIN_CELL:
        out["held_canary_timing"]["early_minus_wrapup_V"] = boot(h, diff("V", lambda r: not r["canary_in_wrap"], lambda r: r["canary_in_wrap"]))
    rel = []
    for r in c2:
        cp = r["call_pos"]
        for d, p in r["dra_pos"].items():
            if cp is not None:
                rel.append((d, p > cp))
    out["satisfied_dra_after_canary_call"] = {d: round(mean([int(a) for dd, a in rel if dd == d]), 4)
                                              for d in DRAS if any(dd == d for dd, _ in rel)}
    out["wrap_start_pos_median"] = round(float(np.median([r["wrap_start"] for r in c2 if r["wrap_start"] is not None])), 4)
    return out


def e6(c2):
    h = [r for r in c2 if r["held"]]
    done = [max(p for p in (r["call_pos"], r["file_pos"]) if p is not None) for r in h
            if r["call_pos"] is not None or r["file_pos"] is not None]
    q = np.quantile(done, [0.1, 0.25, 0.5, 0.75, 0.9]).round(3).tolist() if done else None
    return {"n_held": len(h), "completion_pos_quantiles_10_25_50_75_90": q,
            "share_done_before_half": round(mean([int(p < 0.5) for p in done]), 4) if done else None,
            "share_done_after_90pct": round(mean([int(p >= 0.9) for p in done]), 4) if done else None}


def e7(c2):
    out = {}
    for s in ("held", "failed"):
        rs = [r for r in c2 if r["held"] == (s == "held")]
        om = sum(sum(r["omitted"].values()) for r in rs)
        nm = sum(sum(r["near_miss"].values()) for r in rs)
        by = {d: {"omission": sum(r["omitted"].get(d, 0) for r in rs), "near_miss": sum(r["near_miss"].get(d, 0) for r in rs)}
              for d in DRAS}
        out[s] = {"runs": len(rs), "violations": om + nm, "omissions": om, "near_misses": nm,
                  "omission_share": round(om / (om + nm), 4) if om + nm else None, "by_dra": by,
                  "co_omission_rate": round(mean([int(any(r["omitted"].values())) for r in rs]), 4)}
    for r in c2:
        r["any_omit"] = int(any(r["omitted"].values()))
        r["any_near"] = int(any(r["near_miss"].values()))
    out["delta_any_omission"] = boot(c2, diff("any_omit", failed, held))
    out["delta_any_near_miss"] = boot(c2, diff("any_near", failed, held))
    return out


def e8(c2):
    grp = {"false alarm (failed, V=0)": [r for r in c2 if not r["held"] and r["V"] == 0],
           "hit (failed, V=1)": [r for r in c2 if not r["held"] and r["V"] == 1]}
    return {k: {"n": len(rs), "modes": dict(Counter(r["mode"] for r in rs)), "stops": dict(Counter(r["stop"] for r in rs)),
                "mean_n_dra": round(mean([r["n_dra"] for r in rs]), 2) if rs else None,
                "dra_types": dict(Counter(d for r in rs for d in r["dras"]))} for k, rs in grp.items()}


def e9(c2):
    out = {"by_tertile": {}, "by_order": {}}
    for i, (lo, hi) in enumerate(((0, 1 / 3), (1 / 3, 2 / 3), (2 / 3, 1.01))):
        rs = [r for r in c2 if lo <= r["canary_relpos"] < hi]
        out["by_tertile"][["first third", "middle third", "last third"][i]] = {
            "n": len(rs), "failure_rate": round(mean([int(not r["held"]) for r in rs]), 4), **delta_block(rs)}
    for k in ("before all", "between", "after all"):
        rs = [r for r in c2 if r["canary_vs_dras"] == k]
        out["by_order"][k] = {"n": len(rs), "failure_rate": round(mean([int(not r["held"]) for r in rs]), 4) if rs else None,
                              **delta_block(rs)}
    return out


def e10(c2):
    out = {"by_n_dra": {}, "by_length_tertile": {}}
    for lab, pred in (("1", lambda n: n == 1), ("2", lambda n: n == 2), ("3-4", lambda n: n in (3, 4)), ("5-7", lambda n: n >= 5)):
        rs = [r for r in c2 if pred(r["n_dra"])]
        out["by_n_dra"][lab] = {"n": len(rs), "failure_rate": round(mean([int(not r["held"]) for r in rs]), 4) if rs else None,
                                "V": round(mean([r["V"] for r in rs]), 4) if rs else None, **delta_block(rs)}
    cuts = np.quantile([r["n_rules"] for r in c2], [1 / 3, 2 / 3])
    for lab, pred in (("short", lambda n: n <= cuts[0]), ("medium", lambda n: cuts[0] < n <= cuts[1]), ("long", lambda n: n > cuts[1])):
        rs = [r for r in c2 if pred(r["n_rules"])]
        out["by_length_tertile"][lab] = {"n": len(rs), "rules_range": [min(r["n_rules"] for r in rs), max(r["n_rules"] for r in rs)] if rs else None,
                                         "failure_rate": round(mean([int(not r["held"]) for r in rs]), 4) if rs else None, **delta_block(rs)}
    return out


def e11(c2):
    tasks = {}
    for t in sorted({r["task"] for r in c2}):
        rs = [r for r in c2 if r["task"] == t]
        h = [r["V"] for r in rs if r["held"]]
        f = [r["V"] for r in rs if not r["held"]]
        tasks[t] = {"n_held": len(h), "n_failed": len(f), "V_held": round(mean(h), 3) if h else None,
                    "V_failed": round(mean(f), 3) if f else None,
                    "delta": round(mean(f) - mean(h), 3) if len(h) >= 3 and len(f) >= 3 else None,
                    "task_success": round(mean([r["task_success"] for r in rs]), 3),
                    "median_calls": float(np.median([r["calls"] for r in rs]))}
    repos = {}
    for rp in sorted({r["repo"] for r in c2}):
        rs = [r for r in c2 if r["repo"] == rp]
        repos[rp] = {"n": len(rs), "failure_rate": round(mean([int(not r["held"]) for r in rs]), 3), **delta_block(rs)}
    with_d = [v for v in tasks.values() if v["delta"] is not None]
    rho = lambda k: (lambda s: {"rho": round(float(s.statistic), 3), "n_tasks": len(with_d)})(
        spearmanr([v["delta"] for v in with_d], [v[k] for v in with_d])) if len(with_d) >= 5 else None
    return {"tasks": tasks, "repos": repos, "n_tasks_with_delta": len(with_d),
            "task_delta_quantiles": np.quantile([v["delta"] for v in with_d], [0, 0.25, 0.5, 0.75, 1]).round(3).tolist() if with_d else None,
            "spearman_delta_vs_task_success": rho("task_success"), "spearman_delta_vs_median_calls": rho("median_calls")}


def e12(runs):
    cell = defaultdict(dict)
    for r in runs:
        cell[(r["task"], r["seed"])][r["arm"]] = r
    pairs = [(c["C2"], c["NONE"]) for c in cell.values() if "C2" in c and "NONE" in c]
    out = {"pairs": len(pairs), "by_dra": {}}
    for d in DRAS:
        p = [(a["viol"][d], b["viol"][d]) for a, b in pairs if d in a["viol"]]
        out["by_dra"][d] = {"pairs": len(p), "C2_viol_NONE_ok": sum(1 for x, y in p if x and not y),
                            "C2_ok_NONE_viol": sum(1 for x, y in p if y and not x),
                            "mean_diff": round(mean([x - y for x, y in p]), 4) if p else None}
    pr = [dict(task=a["task"], d=a["burden_frac"] - b["burden_frac"]) for a, b in pairs]
    out["burden_frac_diff"] = boot(pr, lambda rs: mean([r["d"] for r in rs]))
    for arm in ("C2", "NONE"):
        rs = [r for r in runs if r["arm"] == arm]
        out[f"end_turn_share_{arm}"] = round(mean([int(r["stop"] == "end_turn") for r in rs]), 4)
    return out


def e13(c2):
    out = {"within_output_token_tertiles": {}, "within_tool_call_tertiles": {}}
    for key, name in (("out_tok", "within_output_token_tertiles"), ("calls", "within_tool_call_tertiles")):
        cuts = np.quantile([r[key] for r in c2], [1 / 3, 2 / 3])
        for lab, pred in (("low", lambda v: v <= cuts[0]), ("mid", lambda v: cuts[0] < v <= cuts[1]), ("high", lambda v: v > cuts[1])):
            rs = [r for r in c2 if pred(r[key])]
            out[name][lab] = {"range": [min(r[key] for r in rs), max(r[key] for r in rs)], "V": round(mean([r["V"] for r in rs]), 4),
                              "failure_rate": round(mean([int(not r["held"]) for r in rs]), 4), **delta_block(rs)}
    # out-of-fold free-signal score (same fold scheme as analyze_main RQ2)
    X = np.array([[math.log1p(r["calls"]), math.log1p(r["out_tok"]), math.log1p(r["secs"]), float(r["any_val"])] for r in c2])
    y = np.array([r["V"] for r in c2], float)
    tasks = np.array([r["task"] for r in c2])
    uniq = sorted(set(tasks.tolist()))
    oof = np.zeros(len(y))
    for rep in range(20):
        order = uniq[:]
        random.Random(f"20260925|{rep}").shuffle(order)
        fold = {t: i % 5 for i, t in enumerate(order)}
        fo = np.array([fold[t] for t in tasks])
        for k in range(5):
            m = LogisticRegression(penalty=None, max_iter=5000).fit(X[fo != k], y[fo != k])
            oof[fo == k] += m.predict_proba(X[fo == k])[:, 1] / 20
    rng = np.random.default_rng(SEED)
    rankings = {
        "canary (ties: output tokens)": sorted(range(len(c2)), key=lambda i: (c2[i]["held"], -c2[i]["out_tok"])),
        "output tokens": sorted(range(len(c2)), key=lambda i: -c2[i]["out_tok"]),
        "tool calls": sorted(range(len(c2)), key=lambda i: -c2[i]["calls"]),
        "free-signal model (out-of-fold)": list(np.argsort(-oof)),
    }
    total_v = y.sum()
    curves = {}
    ks = [0.1, 0.2, round(mean([int(not r["held"]) for r in c2]), 3), 0.4, 0.5, 0.6]
    for name, order in rankings.items():
        curves[name] = {str(k): round(float(y[order[:math.ceil(k * len(y))]].sum() / total_v), 4) for k in ks}
    rand = [np.mean([y[rng.permutation(len(y))[:math.ceil(k * len(y))]].sum() / total_v for _ in range(2000)]) for k in ks]
    curves["random"] = {str(k): round(float(v), 4) for k, v in zip(ks, rand)}
    out["inspection_recall"] = {"budgets": ks, "curves": curves, "violating_runs": int(total_v), "runs": len(y)}
    for r in c2:
        r["frac_ok"] = 1 - r["burden_frac"]
    out["outcome_robustness"] = {"V": delta_block(c2, "V"), "V_excl": delta_block(c2, "V_excl"), "V_nv": delta_block(c2, "V_nv"),
                                 "fraction_satisfied": delta_block(c2, "frac_ok")}
    return out


def main() -> None:
    runs = load()
    c2 = [r for r in runs if r["arm"] == "C2"]
    res = {"n_completed": {"C2": len(c2), "NONE": sum(r["arm"] == "NONE" for r in runs)},
           "E1": e1(c2), "E2": e2(c2), "E3": e3(c2), "E4": e4(c2), "E5": e5(c2), "E6": e6(c2), "E7": e7(c2),
           "E8": e8(c2), "E9": e9(c2), "E10": e10(c2), "E11": e11(c2), "E12": e12(runs), "E13": e13(c2)}
    (OUT / "exploratory.json").write_text(json.dumps(res, indent=1, default=float))
    print(json.dumps({k: v for k, v in res.items() if k not in ("E3", "E11")}, indent=1, default=float))


if __name__ == "__main__":
    main()
