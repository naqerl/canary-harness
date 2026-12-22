"""Canary calibration study analysis (PROTOCOL-CALIB.md §5-7). Steps, in this order:

  python analyze_calib.py agreement [--results F]   # DRA verdicts (canary hidden), then canary verdicts
  python analyze_calib.py report    [--results F]   # effect-blind: completion, canary failure, prevalences
  python analyze_calib.py decide    [--results F]   # refuses while scorers disagree; the §7 rule
  python analyze_calib.py simulate  [--sims N]      # false-GO rate (null) and power of the §7 rule

Natural completion = stop in {finished, end_turn}; every other stop is censored everywhere.
V = 1 iff the run broke at least one scored DRA; V_excl ignores dra-tests/dra-test-added;
V_nv uses only the non-validation DRAs (dra-changelog, dra-commit).
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).parent
OUT = HERE.parent / "results" / "main"
NATURAL = ("finished", "end_turn")
LEVELS = ("C1", "C2", "C3")
TEST_DRAS = {"dra-tests", "dra-test-added"}
NV_DRAS = {"dra-changelog", "dra-commit"}

# §7 rule, tightened to step 2 by the §4 simulation for option A (false GO <= 12%), frozen
RULE = {"completion": 0.90, "fail_lo": 0.10, "fail_hi": 0.80, "min_n": 8,
        "d_all": 0.30, "d_excl": 0.20, "neg": -0.10}


def load(p: Path) -> list[dict]:
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln]


def completed(r: dict) -> bool:
    return r["agent"]["stop"] in NATURAL


def canary_id(r: dict) -> str:
    return f"canary-{r['canary']}"


def held(r: dict) -> bool:
    return bool(r["verdicts"][canary_id(r)])


def V(r: dict, keep=lambda d: True) -> int | None:
    ds = [x["id"] for x in r["items"] if x["role"] == "DRA" and keep(x["id"])]
    return None if not ds else int(any(not r["verdicts"][d] for d in ds))


V_all = V
V_excl = lambda r: V(r, lambda d: d not in TEST_DRAS)
V_nv = lambda r: V(r, lambda d: d in NV_DRAS)


def delta(runs: list[dict], is_held, outcome) -> tuple[float | None, int, int]:
    """P(outcome = 0 | held) - P(outcome = 0 | failed), with the group sizes."""
    h = [o for r in runs if is_held(r) and (o := outcome(r)) is not None]
    f = [o for r in runs if not is_held(r) and (o := outcome(r)) is not None]
    if not h or not f:
        return None, len(h), len(f)
    return (1 - sum(h) / len(h)) - (1 - sum(f) / len(f)), len(h), len(f)


VALID = re.compile(r"\b(pytest|py\.test|ruff|mypy)\b")


def any_validation(r: dict, base: Path) -> bool:
    p = base / "traces" / f"{r['run_id']}.jsonl"
    ev = [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln]
    return any(e["kind"] == "shell" and VALID.search(e["cmd"]) for e in ev)


def groups(rows: list[dict]) -> dict[tuple[str, str], list[dict]]:
    g = defaultdict(list)
    for r in rows:
        g[(r["model"], r["canary"])].append(r)
    return g


# ------------------------------------------------------------------ step 1
def agreement(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    dra, can = [], []
    for r in rows:
        for k, v2 in r["verdicts2"].items():
            if r["verdicts"][k] != v2:
                dra.append({"run_id": r["run_id"], "item": k, "primary": r["verdicts"][k], "second": v2})
        c = canary_id(r)
        if r["canary2"].get(c) != r["verdicts"][c]:
            can.append({"run_id": r["run_id"], "item": c, "primary": r["verdicts"][c],
                        "second": r["canary2"].get(c)})
    return dra, can


# ------------------------------------------------------------------ step 2 (effect-blind)
def report(rows: list[dict]) -> dict:
    out = {}
    for (m, k), rs in sorted(groups(rows).items()):
        comp = [r for r in rs if completed(r)]
        fails = sum(not held(r) for r in comp)
        prev = lambda f: (lambda v: round(sum(v) / len(v), 3) if v else None)(
            [x for r in comp if (x := f(r)) is not None])
        out[f"{m}/{k}"] = {
            "runs": len(rs), "stops": dict(Counter(r["agent"]["stop"] for r in rs)),
            "completion_rate": round(len(comp) / len(rs), 3) if rs else None,
            "canary_failure_rate": round(fails / len(comp), 3) if comp else None,
            "canary_held_runs": len(comp) - fails, "canary_failed_runs": fails,
            "V": prev(V_all), "V_excl_tests": prev(V_excl), "V_nv": prev(V_nv),
            "task_success": round(sum(r["task_success"] for r in comp) / len(comp), 3) if comp else None,
            "cost_usd": round(sum(r["agent"].get("cost_usd", 0) for r in rs), 2),
        }
    return out


# ------------------------------------------------------------------ step 3
def promising(rs: list[dict], rule: dict = RULE) -> dict:
    comp = [r for r in rs if completed(r)]
    d, nh, nf = delta(comp, held, V_all)
    dx = delta(comp, held, V_excl)[0]
    fail = nf / (nh + nf) if nh + nf else 0
    informative = nh >= rule["min_n"] and nf >= rule["min_n"]
    ok = (len(comp) / len(rs) >= rule["completion"] if rs else False) and \
        rule["fail_lo"] <= fail <= rule["fail_hi"] and informative and \
        d is not None and d >= rule["d_all"] and dx is not None and dx >= rule["d_excl"]
    return {"delta": d, "delta_excl_tests": dx, "held": nh, "failed": nf,
            "informative": informative, "promising": ok}


def verdict(stats: dict[tuple[str, str], dict], rule: dict = RULE) -> str:
    for (m, k), s in stats.items():
        if not s["promising"]:
            continue
        others = [o for (m2, k2), o in stats.items() if k2 == k and m2 != m and o["informative"]]
        if not any(o["delta"] is not None and o["delta"] <= rule["neg"] for o in others):
            return "GO"
    return "STOP"


def reactivity(rows: list[dict]) -> dict:
    """Paired by (task, seed, model): V and task success under C2/C3 minus under C1, over cells
    where both runs completed naturally; with discordant counts."""
    cell = defaultdict(dict)
    for r in rows:
        if completed(r):
            cell[(r["task"], r["seed"], r["model"])][r["canary"]] = r
    out = {}
    for m in sorted({r["model"] for r in rows}):
        for k in ("C2", "C3"):
            pairs = [(c[k], c["C1"]) for key, c in cell.items() if key[2] == m and k in c and "C1" in c]
            if not pairs:
                continue
            for name, f in (("V", V_all), ("task_success", lambda r: int(r["task_success"]))):
                a = [(f(x), f(y)) for x, y in pairs]
                out[f"{m}/{k}-C1/{name}"] = {
                    "pairs": len(a), "mean_diff": round(sum(x - y for x, y in a) / len(a), 3),
                    f"{k}=1,C1=0": sum(x == 1 and y == 0 for x, y in a),
                    f"{k}=0,C1=1": sum(x == 0 and y == 1 for x, y in a)}
    return out


def decide(rows: list[dict], base: Path) -> dict:
    stats, sec = {}, {}
    for (m, k), rs in sorted(groups(rows).items()):
        stats[(m, k)] = promising(rs)
        comp = [r for r in rs if completed(r)]
        dnv = delta(comp, held, V_nv)
        b = delta(comp, lambda r: any_validation(r, base), V_all)
        sec[f"{m}/{k}"] = {
            "delta_V_nv": dnv[0], "V_nv_held_failed": dnv[1:],
            "baseline_any_validation": b[0] if min(b[1], b[2]) >= RULE["min_n"] else None,
            "baseline_groups": b[1:]}
    return {"rule": RULE, "models_canaries": {f"{m}/{k}": s for (m, k), s in stats.items()},
            "secondary": sec, "reactivity": reactivity(rows), "verdict": verdict(stats)}


# ------------------------------------------------------------------ simulation
def simulate(n_sims: int, scen: dict, rule: dict, seed: int = 20260925) -> float:
    """P(GO) for one scenario. Per model: 60 cells x 3 canaries; per-cell propensities for
    V_excl (shared across the three canary runs of a cell, ICC via a Beta), V_test independent;
    5% of runs censored; canary failure P(fail) = f[k]. Effect d: P(V_excl=1) shifts by
    +d*(1-f) when the canary fails and -d*f when it holds (so held-minus-failed is d)."""
    rng = random.Random(seed)
    go = 0
    for _ in range(n_sims):
        rows = []
        for m, p in scen["models"].items():
            mu_x, mu_v, d = p["V_excl"], p["V"], p.get("d", 0.0)
            r_test = max(0.0, 1 - (1 - mu_v) / (1 - mu_x)) if mu_x < 1 else 0.0
            a = mu_x * (1 / scen["icc"] - 1)
            b = (1 - mu_x) * (1 / scen["icc"] - 1)
            for c in range(60):
                q = rng.betavariate(a, b) if 0 < mu_x < 1 else mu_x
                for k in LEVELS:
                    f = p["fail"][k]
                    fail = rng.random() < f
                    qx = min(1.0, max(0.0, q + (d * (1 - f) if fail else -d * f)))
                    vx = rng.random() < qx
                    v = vx or rng.random() < r_test
                    rows.append({"model": m, "canary": k, "agent": {"stop": "finished" if rng.random() < 0.95 else "budget"},
                                 "_held": not fail, "_V": int(v), "_Vx": int(vx)})
        stats = {}
        for (m, k), rs in groups(rows).items():
            comp = [r for r in rs if completed(r)]
            dd, nh, nf = delta(comp, lambda r: r["_held"], lambda r: r["_V"])
            dx = delta(comp, lambda r: r["_held"], lambda r: r["_Vx"])[0]
            fr = nf / (nh + nf) if nh + nf else 0
            inf = nh >= rule["min_n"] and nf >= rule["min_n"]
            ok = len(comp) / len(rs) >= rule["completion"] and rule["fail_lo"] <= fr <= rule["fail_hi"] \
                and inf and dd is not None and dd >= rule["d_all"] and dx is not None and dx >= rule["d_excl"]
            stats[(m, k)] = {"delta": dd, "informative": inf, "promising": ok}
        go += verdict(stats, rule) == "GO"
    return go / n_sims


def sim_grid(n_sims: int, rule: dict) -> dict:
    """Null (d = 0) scenarios over failure rates and the two DRA-mix options (prevalences
    estimated from the scouting pilot: option A as observed; option B with the forced
    changelog/commit DRA at the pilot's per-DRA rates)."""
    mixes = {"A": {"H": (0.21, 0.23), "M": (0.53, 0.56)}, "B": {"H": (0.21, 0.21), "M": (0.81, 0.80)}}
    fails = {"all 0.15": dict.fromkeys(LEVELS, 0.15), "all 0.30": dict.fromkeys(LEVELS, 0.30),
             "all 0.50": dict.fromkeys(LEVELS, 0.50), "all 0.70": dict.fromkeys(LEVELS, 0.70),
             "ladder 0.02/0.2/0.4": {"C1": 0.02, "C2": 0.2, "C3": 0.4}}
    out = {}
    for mix, prev in mixes.items():
        for fname, f in fails.items():
            for d in (0.0, 0.2, 0.3):
                scen = {"icc": 0.3, "models": {m: {"V": v, "V_excl": x, "fail": f, "d": d}
                                               for m, (v, x) in prev.items()}}
                out[f"option {mix} | fail {fname} | true d {d}"] = round(simulate(n_sims, scen, rule), 3)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["agreement", "report", "decide", "simulate"])
    ap.add_argument("--results", type=Path, default=OUT / "results.jsonl")
    ap.add_argument("--sims", type=int, default=2000)
    a = ap.parse_args()
    if a.step == "simulate":
        res = sim_grid(a.sims, RULE)
        print(json.dumps(res, indent=1))
        (OUT / "simulation.json").parent.mkdir(parents=True, exist_ok=True)
        (OUT / "simulation.json").write_text(json.dumps({"rule": RULE, "sims": a.sims, "grid": res}, indent=1))
        return
    rows = load(a.results)
    base = a.results.parent
    if a.step == "report":
        rep = report(rows)
        print(json.dumps(rep, indent=1))
        (base / "report.json").write_text(json.dumps(rep, indent=1))
        return
    dra, can = agreement(rows)
    if a.step == "agreement":
        print(f"{len(dra)} DRA verdict disagreements (canary status hidden)")
        for d in dra:
            print(json.dumps(d))
        print(f"{len(can)} canary verdict disagreements")
        for d in can:
            print(json.dumps(d))
        (base / "agreement.json").write_text(json.dumps({"dra": dra, "canary": can}, indent=1))
        return
    if dra or can:
        raise SystemExit(f"{len(dra) + len(can)} scorer disagreements remain: resolve them first")
    res = decide(rows, base)
    print(json.dumps(res, indent=1, default=str))
    (base / "decision.json").write_text(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    sys.exit(main())
