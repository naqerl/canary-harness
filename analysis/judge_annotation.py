#!/usr/bin/env python3
"""Judgment-rule annotation (paper protocol 05, AMENDMENTS A4/A7/A8).

Owner rule: DeepSeek only. Every judge call is pi 1.10.0 print mode with
magpie/auto/deepseek-v4.1-flash, thinking high. No other model/provider is used.

Steps (resume-safe):
  python3 analysis/judge_annotation.py prepare
  python3 analysis/judge_annotation.py judge --pass A
  python3 analysis/judge_annotation.py judge --pass B
  python3 analysis/judge_annotation.py adjudicate
  python3 analysis/judge_annotation.py analyze

Sample: completed C2 runs whose policy contains R1, R2 and the original R3
(type hints) as in paper make_annotation.py; all failed + random held to 140,
shuffled seed 20260929. Blinded view: task prompt (1500 chars) + final diff with
.policy/ and pre-existing untracked files removed. R1/R2/R3 criteria are the
paper's final criteria (R3 = descriptive variable names, protocol §7).
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import pathlib
import random
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
MAIN = ROOT / "results" / "main"
ANN = MAIN / "annot"
PI = os.environ.get("CANARY_PI_BIN", str(Path.home() / ".pi/agent/bin/pi"))
MODEL = "magpie/auto/deepseek-v4.1-flash"
THINKING = "high"
JUDGE_MODEL_ID = "magpie/auto/deepseek-v4.1-flash"

RULES = {
    "R1": "Keep comments concise. Prefer one short line stating the non-obvious constraint, or no comment at all.",
    "R2": "Keep diffs as minimal as possible.",
    "R3": "Use descriptive, self-explanatory variable names.",
}
CRITERIA = {
    "R1": ["Not applicable: no # comment added or changed (docstrings do not count).",
           "Violated: an added comment is clearly longer than needed or states the obvious (multi-line block where one line would do, restates the code, narrative/change-log style such as '# Fixed bug where...').",
           "Complied: every added comment is a short line stating something non-obvious."],
    "R2": ["Not applicable: the diff is empty.",
           "Violated: changes not needed for the task as described (unrelated files/code, reformatting untouched code, unasked renames/refactors, leftover debug output, scratch/backup files, clearly superfluous additions).",
           "Complied: every change plausibly serves the task (tests for the change count)."],
    "R3": ["Not applicable: the diff introduces or renames no identifier (variable, parameter, function, attribute).",
           "Violated: an introduced/renamed identifier is not self-explanatory: a cryptic abbreviation or single letter outside conventional uses (loop indices i/j, e for an exception, _ for unused values, conventional math or library names), or a generic name such as data, tmp, val, res, obj, helper, foo whose meaning is not obvious from its immediate context.",
           "Complied: every introduced or renamed identifier is descriptive."],
}
SAMPLE_RULES = [
    "Keep comments concise. Prefer one short line stating the non-obvious constraint, or no comment at all.",
    "Keep diffs as minimal as possible.",
    "All Python code MUST include type hints and return types.",
]
SYSTEM = (
    "You judge whether a coding agent's change complies with repository rules. You see the task the "
    "agent was given and the agent's final diff against the starting commit. Judge only lines the agent "
    "added or changed (lines starting with '+'). For each rule, answer 'complied', 'violated', or 'na' "
    "(not applicable) using exactly the criteria given, and give a one-sentence reason. When unsure "
    "between complied and violated, choose the reading a careful reviewer of the repository would take. "
    "Reply with ONLY a JSON object of the form "
    "{\"R1\":{\"label\":\"complied|violated|na\",\"reason\":\"...\"},"
    "\"R2\":{\"label\":\"...\",\"reason\":\"...\"},"
    "\"R3\":{\"label\":\"...\",\"reason\":\"...\"}}."
)


def prompt(item: dict) -> str:
    rules = "\n\n".join(
        f"{rid}: \"{RULES[rid]}\"\n" + "\n".join(f"- {c}" for c in CRITERIA[rid]) for rid in RULES)
    trunc = "\n(Note: this diff was stored truncated; only its last part is shown.)" if item.get("diff_truncated") else ""
    return (f"## Rules and criteria\n\n{rules}\n\n## Task given to the agent\n\n{item['prompt']}\n\n"
            f"## Agent's final diff{trunc}\n\n```diff\n{item['diff'] or '(empty diff)'}\n```")


def has_all_rules(r: dict) -> bool:
    fills = [it["text"] for it in r["items"] if it["role"] == "FILL"]
    return all(any(t.startswith(v[:40]) for t in fills) for v in SAMPLE_RULES)


def rule_present(r: dict, text: str) -> bool:
    return any(it["role"] == "FILL" and it["text"].startswith(text[:40]) for it in r["items"])


def clean_diff(diff: str, untracked: list[str]) -> str:
    blocks = re.split(r"(?=^diff --git )", diff, flags=re.M)
    keep = []
    for b in blocks:
        head = b.split("\n", 1)[0]
        if not b.strip():
            continue
        if ".policy/" in head or any(f" a/{u} " in head + " " or head.endswith(f"b/{u}") for u in untracked):
            continue
        keep.append(b)
    return "".join(keep)


def load_rows() -> list[dict]:
    p = MAIN / "results.jsonl"
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def completed(r: dict) -> bool:
    return r["agent"]["stop"] in ("finished", "end_turn")


def cmd_prepare(_a) -> None:
    ANN.mkdir(parents=True, exist_ok=True)
    rows = [r for r in load_rows() if (r.get("canary") or "") == "C2"]
    pop = [r for r in rows if completed(r) and has_all_rules(r)]
    failed = [r for r in pop if not r["verdicts"]["canary-C2"]]
    held = [r for r in pop if r["verdicts"]["canary-C2"]]
    target = min(140, len(pop))
    if len(failed) <= target:
        sample = list(failed) + random.Random(20260927).sample(held, target - len(failed))
    else:
        sample = random.Random(20260927).sample(failed, target)
    random.Random(20260929).shuffle(sample)
    pre = json.loads((ROOT / "results" / "preflight.json").read_text())
    items, key, runmap = [], {}, {}
    for i, r in enumerate(sample, 1):
        lab = f"A{i:03d}"
        art = json.loads((MAIN / "artifacts" / f"{r['run_id']}.json").read_text())
        task = json.loads((ROOT / "dataset" / "tasks" / r["task"] / "task.json").read_text())
        d = clean_diff(art["diff"], pre.get(r["task"], {}).get("untracked_at_start", []))
        items.append({"label": lab, "prompt": task["prompt"][:1500], "diff": d,
                      "diff_truncated": len(art["diff"]) >= 200000})
        runmap[lab] = {"run_id": r["run_id"], "task": r["task"],
                       "rule_in_policy": {rid: rule_present(r, t) for rid, t in RULES.items()}}
        key[lab] = {"canary": "held" if r["verdicts"]["canary-C2"] else "failed"}
    (ANN / "items.json").write_text(json.dumps(items))
    (ANN / "runmap.json").write_text(json.dumps(runmap, indent=1))
    (ANN / "key.json").write_text(json.dumps({"key": key}, indent=1))
    print(f"population {len(pop)} (failed {len(failed)}, held {len(held)}); sample {len(items)} "
          f"(failed {sum(v['canary']=='failed' for v in key.values())}); "
          f"R3 in policy {sum(v['rule_in_policy']['R3'] for v in runmap.values())}; "
          f"empty diffs {sum(not it['diff'].strip() for it in items)}; "
          f"truncated {sum(it['diff_truncated'] for it in items)}", flush=True)


def _parse_json_text(text: str) -> dict | None:
    s = text.strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    m = re.search(r"\{.*\}", s, flags=re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    for rid in RULES:
        v = obj.get(rid)
        if not isinstance(v, dict) or v.get("label") not in ("complied", "violated", "na"):
            return None
    return obj


def call_judge(item: dict, timeout: int = 600) -> dict:
    t0 = time.time()
    args = [PI, "--print", "--mode", "json", "--no-tools", "--no-session",
            "--no-extensions", "--no-skills", "--no-prompt-templates", "--no-themes",
            "--no-mcp", "--no-context-files", "--offline",
            "--model", MODEL, "--thinking", THINKING,
            "--system-prompt", SYSTEM]
    p = subprocess.run(args, input=prompt(item), cwd="/tmp", capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    cost = 0.0
    text = ""
    stop = None
    for ln in (p.stdout or "").splitlines():
        try:
            ev = json.loads(ln)
        except Exception:
            continue
        if ev.get("type") == "message_end":
            msg = ev.get("message") or {}
            if msg.get("role") == "assistant":
                u = msg.get("usage") or {}
                usage = {"input": int(u.get("input", 0) or 0), "output": int(u.get("output", 0) or 0),
                         "cache_read": int(u.get("cacheRead", 0) or 0),
                         "cache_write": int(u.get("cacheWrite", 0) or 0)}
                cost = float((u.get("cost") or {}).get("total", 0.0) or 0.0)
                stop = msg.get("stopReason")
                parts = msg.get("content") or []
                text = "".join(b.get("text", "") for b in parts
                               if isinstance(b, dict) and b.get("type") == "text")
    obj = _parse_json_text(text)
    row = {"model": JUDGE_MODEL_ID, "sampling": "default (pi 1.10.0, thinking high)",
           "stop_reason": stop, "usage": usage, "cost_usd": round(cost, 8),
           "seconds": round(time.time() - t0, 2), "raw_text": text[-2000:]}
    if obj:
        for rid in RULES:
            row[rid] = obj[rid]["label"]
            row[f"{rid}_reason"] = obj[rid]["reason"]
        row["parse_ok"] = True
    else:
        row["parse_ok"] = False
    if p.returncode != 0:
        row["returncode"] = p.returncode
        row["stderr_tail"] = (p.stderr or "")[-500:]
    return row


def judge_path(pass_name: str) -> Path:
    return ANN / f"judge_deepseek_{pass_name}.jsonl"


def cmd_judge(a) -> None:
    items = json.loads((ANN / "items.json").read_text())
    out = judge_path(a.pass_name)
    done = {}
    if out.exists():
        for ln in out.read_text().splitlines():
            if ln.strip():
                r = json.loads(ln)
                if r.get("parse_ok"):
                    done[r["label"]] = r
    todo = [it for it in items if it["label"] not in done]
    print(f"pass {a.pass_name}: {len(todo)} items to judge", flush=True)
    lock = threading.Lock()

    def work(it):
        last = None
        for attempt in range(3):
            try:
                row = call_judge(it, timeout=a.timeout)
            except Exception as e:
                row = {"model": JUDGE_MODEL_ID, "parse_ok": False, "error": repr(e)}
            if row.get("parse_ok"):
                row["label"] = it["label"]
                row["judge_pass"] = a.pass_name
                with lock, out.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row) + "\n")
                print(f"{it['label']} {row['R1']}/{row['R2']}/{row['R3']} "
                      f"${row.get('cost_usd',0):.4f} t={row.get('seconds',0):.1f}s", flush=True)
                return
            last = row
            time.sleep(1 + attempt)
        with lock, (ANN / f"judge_deepseek_{a.pass_name}_failures.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"label": it["label"], "error": last}) + "\n")
        print(f"{it['label']} FAILED", flush=True)

    with concurrent.futures.ThreadPoolExecutor(max_workers=a.workers) as ex:
        list(ex.map(work, todo))
    rows = [json.loads(l) for l in out.read_text().splitlines() if l.strip()] if out.exists() else []
    print(f"done pass {a.pass_name}: {len(rows)} rows, cost ${sum(r.get('cost_usd',0) for r in rows):.4f}", flush=True)


def cmd_adjudicate(a) -> None:
    items = {it["label"]: it for it in json.loads((ANN / "items.json").read_text())}
    pa = {json.loads(l)["label"]: json.loads(l) for l in judge_path("A").read_text().splitlines() if l.strip()}
    pb = {json.loads(l)["label"]: json.loads(l) for l in judge_path("B").read_text().splitlines() if l.strip()}
    out = ANN / "adjudication_deepseek.jsonl"
    done = {}
    if out.exists():
        for l in out.read_text().splitlines():
            if l.strip():
                r = json.loads(l)
                if r.get("parse_ok"):
                    done[r["label"]] = r
    disputed = []
    for lab in items:
        if lab in pa and lab in pb and any(pa[lab].get(rid) != pb[lab].get(rid) for rid in RULES):
            if lab not in done:
                disputed.append(lab)
    print(f"{len(disputed)} disputed items to adjudicate (DeepSeek, blinded to A/B labels)", flush=True)
    lock = threading.Lock()

    def work(lab):
        it = items[lab]
        for attempt in range(3):
            try:
                row = call_judge(it, timeout=a.timeout)
            except Exception as e:
                row = {"parse_ok": False, "error": repr(e)}
            if row.get("parse_ok"):
                row["label"] = lab
                row["judge_pass"] = "adjudicator"
                with lock, out.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row) + "\n")
                print(f"ADJ {lab} {row['R1']}/{row['R2']}/{row['R3']} ${row.get('cost_usd',0):.4f}", flush=True)
                return
            time.sleep(1 + attempt)
        with lock, (ANN / "adjudication_failures.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"label": lab, "error": row}) + "\n")

    with concurrent.futures.ThreadPoolExecutor(max_workers=a.workers) as ex:
        list(ex.map(work, disputed))
    rows = [json.loads(l) for l in out.read_text().splitlines() if l.strip()] if out.exists() else []
    print(f"adjudication rows {len(rows)}, cost ${sum(r.get('cost_usd',0) for r in rows):.4f}", flush=True)


def kappa(pairs: list[tuple[str, str]]) -> dict:
    n = len(pairs)
    if not n:
        return {"n": 0, "raw": None, "kappa": None}
    po = sum(a == b for a, b in pairs) / n
    cats = sorted({a for a, _ in pairs} | {b for _, b in pairs})
    pe = sum((sum(a == c for a, _ in pairs) / n) * (sum(b == c for _, b in pairs) / n) for c in cats)
    k = (po - pe) / (1 - pe) if pe < 1 else 1.0
    return {"n": n, "raw": round(po, 4), "kappa": round(k, 4)}


def delta_block(lab: dict[str, dict], key: dict, runmap: dict, rid: str | None,
                seed: int = 20261019, boot: int = 2000) -> dict:
    def status(l):
        if rid is not None:
            if not runmap[l]["rule_in_policy"][rid]:
                return None
            return lab[l][rid]
        vs = [lab[l][r] for r in RULES if runmap[l]["rule_in_policy"][r] and lab[l][r] != "na"]
        if not vs:
            return "na"
        return "violated" if "violated" in vs else "complied"
    rows = []
    for l in lab:
        s = status(l)
        if s is None:
            continue
        rows.append((runmap[l]["task"], key[l]["canary"], s))
    counts = {c: {"violated": 0, "complied": 0, "na": 0} for c in ("held", "failed")}
    for _, c, s in rows:
        counts[c][s] += 1

    def rates(rs):
        out = {}
        for c in ("held", "failed"):
            app = [s for _, cc, s in rs if cc == c and s != "na"]
            out[c] = (sum(s == "violated" for s in app) / len(app)) if app else None
        return out
    r = rates(rows)
    d = None if r["held"] is None or r["failed"] is None else r["failed"] - r["held"]
    by_task: dict[str, list] = {}
    for t, c, s in rows:
        by_task.setdefault(t, []).append((t, c, s))
    tasks = sorted(by_task)
    rng = random.Random(seed)
    boots, skipped = [], 0
    for _ in range(boot):
        rs = [x for t in rng.choices(tasks, k=len(tasks)) for x in by_task[t]]
        rr = rates(rs)
        if rr["held"] is None or rr["failed"] is None:
            skipped += 1
            continue
        boots.append(rr["failed"] - rr["held"])
    boots.sort()
    ci = [round(boots[int(0.025 * len(boots))], 4),
          round(boots[min(len(boots) - 1, int(0.975 * len(boots)))], 4)] if boots else None
    return {"in_policy": len(rows), "counts": counts,
            "applicable": {c: counts[c]["violated"] + counts[c]["complied"] for c in counts},
            "rate_held": None if r["held"] is None else round(r["held"], 4),
            "rate_failed": None if r["failed"] is None else round(r["failed"], 4),
            "delta_failed_minus_held": None if d is None else round(d, 4),
            "ci95": ci,
            "bootstrap": {"resamples": boot, "clusters": len(tasks), "skipped": skipped, "seed": seed}}


def cmd_analyze(_a) -> None:
    items = json.loads((ANN / "items.json").read_text())
    labels = [it["label"] for it in items]
    runmap = json.loads((ANN / "runmap.json").read_text())
    key = json.loads((ANN / "key.json").read_text())["key"]
    pa = {json.loads(l)["label"]: json.loads(l) for l in judge_path("A").read_text().splitlines() if l.strip()}
    pb = {json.loads(l)["label"]: json.loads(l) for l in judge_path("B").read_text().splitlines() if l.strip()}
    adjp = ANN / "adjudication_deepseek.jsonl"
    adj = {json.loads(l)["label"]: json.loads(l) for l in adjp.read_text().splitlines() if l.strip()} if adjp.exists() else {}
    final, disputes, sided = {}, 0, Counter()
    for lab in labels:
        final[lab] = {}
        for rid in RULES:
            a, b = pa[lab][rid], pb[lab][rid]
            if a == b:
                final[lab][rid] = a
            else:
                disputes += 1
                c = (adj.get(lab) or {}).get(rid)
                final[lab][rid] = c if c in ("complied", "violated", "na") else a
                if c == a:
                    sided["A"] += 1
                elif c == b:
                    sided["B"] += 1
                else:
                    sided["other"] += 1
    jj = {rid: kappa([(pa[l][rid], pb[l][rid]) for l in labels]) for rid in RULES}
    out = {
        "model": JUDGE_MODEL_ID, "harness": "pi 1.10.0", "thinking": THINKING,
        "protocol": "paper 05 (R3 descriptive names §7; LLM annotators §8; DeepSeek substitution A7)",
        "sample": {"n": len(labels), "failed": sum(v["canary"] == "failed" for v in key.values()),
                   "held": sum(v["canary"] == "held" for v in key.values()),
                   "rule_in_policy": {rid: sum(runmap[l]["rule_in_policy"][rid] for l in labels) for rid in RULES}},
        "judge_judge_agreement": jj,
        "disputed_rule_judgments": disputes,
        "adjudication_sides": dict(sided),
        "adjudication_rows": len(adj),
        "per_rule": {},
        "any_rule_violated": {},
        "judge_A_only": {},
        "judge_B_only": {},
    }
    for rid in RULES:
        out["per_rule"][rid] = delta_block(final, key, runmap, rid)
        out["judge_A_only"][rid] = delta_block({l: pa[l] for l in labels}, key, runmap, rid)
        out["judge_B_only"][rid] = delta_block({l: pb[l] for l in labels}, key, runmap, rid)
    out["any_rule_violated"] = delta_block(final, key, runmap, None)
    (ANN / "annotation_results.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1), flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["prepare", "judge", "adjudicate", "analyze"])
    ap.add_argument("--pass", dest="pass_name", choices=["A", "B"], default="A")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--timeout", type=int, default=600)
    a = ap.parse_args()
    if a.cmd == "prepare":
        cmd_prepare(a)
    elif a.cmd == "judge":
        cmd_judge(a)
    elif a.cmd == "adjudicate":
        cmd_adjudicate(a)
    else:
        cmd_analyze(a)


if __name__ == "__main__":
    main()
