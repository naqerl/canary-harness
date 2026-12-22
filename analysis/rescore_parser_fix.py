#!/usr/bin/env python3
"""Apply the A12 shell-parser fix to already-collected rows.

The frozen paper predicates split shell commands line-by-line with shlex and fell
back to whitespace when a quote was left open across a newline (e.g. a multiline
`git commit -m "..."`). In a compound command using attached semicolons
(`cd ...; git add ...; git commit ...`), the fallback merged commands and the
primary `dra-commit` predicate missed the commit while the independent second
scorer saw it. The fallback now closes the open quote before tokenization.

This script backs up results.jsonl, re-evaluates `dra-commit` (the only predicate
whose command set is affected) from the saved trace and artifact heads using the
fixed parser, updates primary verdicts, and prints the exact changes.
"""
from __future__ import annotations

import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "harness"))
import scoring  # noqa: E402

MAIN = ROOT / "results" / "main"


def main() -> None:
    res = MAIN / "results.jsonl"
    raw = MAIN / "results.jsonl"
    rows = [json.loads(l) for l in res.read_text().splitlines() if l.strip()]
    changed = []
    for r in rows:
        items = r.get("items") or []
        if not any(x.get("id") == "dra-commit" for x in items):
            continue
        art = json.loads((MAIN / "artifacts" / f"{r['run_id']}.json").read_text())
        tr = [json.loads(l) for l in (MAIN / "traces" / f"{r['run_id']}.jsonl").read_text().splitlines() if l.strip()]
        end = next((e["seq"] for e in tr if e.get("kind") == "final_answer"), None)
        issued = any((end is None or e.get("seq", 0) < end) and scoring._git_sub(e.get("cmd", ""), "commit")
                     for e in tr if e.get("kind") == "shell")
        new = bool(issued and art["git"]["end_head"] != art["git"]["start_head"])
        old = r["verdicts"].get("dra-commit")
        if bool(old) != new:
            changed.append({"run_id": r["run_id"], "old": old, "new": new,
                            "second": r["verdicts2"].get("dra-commit")})
            r["verdicts"]["dra-commit"] = new
    backup = MAIN / "results.preparserfix.jsonl"
    if not backup.exists():
        backup.write_text(res.read_text())
    res.write_text("".join(json.dumps(r) + "\n" for r in rows))
    (MAIN / "parser_fix_changes.json").write_text(json.dumps(changed, indent=1))
    print(json.dumps(changed, indent=1))


if __name__ == "__main__":
    main()
