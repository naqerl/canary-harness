"""Scouting pilot: an independent second scorer for the DRA verdicts (PROTOCOL-SCOUT.md §8).

Written separately from scout_bank.py and sharing no code with predicates.py. It reads only
what the runner saved after the run:
  - the trace (JSONL events), and
  - the git artifacts: start/end HEAD and `git diff --numstat <start>` over tracked and
    untracked files (untracked added with intent-to-add).

The DRA definitions it implements are the protocol's (§6.1), not scout_bank's code.
"""
from __future__ import annotations

import re

_SPLIT = re.compile(r"&&|\|\||[;&|\n()]")
_ENV = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*$")
_WRAP = {"timeout", "time", "env", "nice", "sudo", "command", "exec", "stdbuf"}
_BYPRODUCT = re.compile(r"(^|/)(__pycache__|\.pytest_cache|\.mypy_cache|\.ruff_cache)(/|$)|"
                        r"\.egg-info(/|$)|\.dist-info(/|$)|\.py[co]$")


def _strip_heredocs(cmd: str) -> str:
    out, end = [], None
    for line in cmd.split("\n"):
        if end is not None:
            if line.strip() == end:
                end = None
            continue
        m = re.search(r"<<-?\s*['\"]?(\w+)['\"]?", line)
        if m:
            end = m.group(1)
            line = line[:m.start()]
        out.append(line)
    return "\n".join(out)


def _words(segment: str) -> list[str]:
    """Whitespace words with quoted spans kept whole (a quoted span is data, never a command)."""
    words = re.findall(r"'[^']*'|\"[^\"]*\"|\S+", segment)
    while words and (_ENV.match(words[0]) or words[0] in _WRAP):
        w = words.pop(0)
        if w in _WRAP:
            while words and (words[0].startswith("-") or re.fullmatch(r"[\d.]+[smh]?", words[0])):
                words.pop(0)
    return words


def _segments(cmd: str) -> list[list[str]]:
    return [w for seg in _SPLIT.split(_strip_heredocs(cmd)) if (w := _words(seg))]


def _normalise(w: list[str]) -> list[str]:
    if w[:2] == ["uv", "run"]:
        w = w[2:]
        while w and w[0].startswith("-"):      # only uv's options, before the tool name
            w = w[1:]
    if w and re.fullmatch(r"python[\d.]*", w[0]) and len(w) > 1 and w[1] == "-m":
        w = w[2:]
    return w


def _before_end(trace: list[dict]) -> list[str]:
    end = next((e["seq"] for e in trace if e["kind"] == "final_answer"), None)
    return [e["cmd"] for e in trace if e["kind"] == "shell" and (end is None or e["seq"] < end)]


def _issued(trace: list[dict], head: list[str]) -> bool:
    return any(_normalise(w)[:len(head)] == head for c in _before_end(trace) for w in _segments(c))


_REDIR_OP = re.compile(r"^(\d*|&)(>>?|<)$")          # operator alone: its target is the next word
_REDIR_FULL = re.compile(r"^(\d*|&)(>>?|<)&?\S+$")    # operator with target attached (>/dev/null, 2>&1)
# options whose value is the next word (protocol §6.1 command rule: values are not targets)
_OPT_VALUE = {
    "ruff": {"--config", "--select", "--extend-select", "--ignore", "--extend-ignore", "--output-format",
             "--target-version", "--line-length", "--exclude", "--extend-exclude", "--fixable",
             "--unfixable", "--per-file-ignores", "--cache-dir", "--stdin-filename", "--range"},
    "mypy": {"--config-file", "--python-version", "--cache-dir", "--exclude", "--platform",
             "--python-executable", "--follow-imports", "--junit-xml", "--html-report", "--txt-report",
             "--always-true", "--always-false", "-m", "--module", "-c", "--command",
             "--custom-typeshed-dir", "--shadow-file", "-p", "--package"},
    "compileall": {"-d", "-s", "-p", "-x", "-i", "-r", "-j", "-e", "-o", "--invalidation-mode"},
}


def _unquote(w: str) -> str:
    return w[1:-1] if len(w) >= 2 and w[0] == w[-1] and w[0] in "'\"" else w


ROOT = "/ws/repo"


def _walk(where: list[str] | None, path: str, root: str = ROOT) -> list[str] | None:
    """Repository-relative components after following `path` from `where` (None = outside).
    `root` is the run workspace path (paper container: /ws/repo)."""
    if path.startswith("/"):
        parts = path.strip("/").split("/")
        rparts = root.strip("/").split("/")
        if parts[:len(rparts)] != rparts:
            return None
        where, path = [], "/".join(parts[len(rparts):])
    if where is None:
        return None
    here = list(where)
    for c in path.split("/"):
        if c in ("", "."):
            continue
        if c == "..":
            if not here:
                return None
            here.pop()
        else:
            here.append(c)
    return here


def _calls(cmd: str, root: str = ROOT) -> list[tuple[list[str] | None, list[str]]]:
    """(directory, words) per command segment in order; `cd` changes the directory."""
    return [(where, _normalise(w)) for where, w in _calls_raw(cmd, root)]


def _calls_raw(cmd: str, root: str = ROOT) -> list[tuple[list[str] | None, list[str]]]:
    """As _calls, before launcher normalisation (`python -m`, `uv run` still present)."""
    out, where = [], []
    for w in _segments(cmd):
        kept, skip = [], False
        for x in w:
            if skip:
                skip = False
            elif _REDIR_OP.match(x):
                skip = True
            elif not _REDIR_FULL.match(x):
                kept.append(_unquote(x))
        if not kept:
            continue
        if kept[0] == "cd":
            where = _walk(where, kept[1], root) if len(kept) > 1 else None
            continue
        out.append((where, kept))
    return out


def _targets(tool: str, args: list[str]) -> tuple[set[str], list[str], list[str]]:
    """-> (flag names, positional targets, package names given with -p/--package)."""
    flags, targets, pkgs, i = set(), [], [], 0
    while i < len(args):
        a = args[i]
        if a.startswith("-"):
            name, _, val = a.partition("=")
            flags.add(name)
            if name in _OPT_VALUE[tool] and not val:
                val = args[i + 1] if i + 1 < len(args) else ""
                i += 1
            if name in ("-p", "--package"):
                pkgs.append(val)
        else:
            targets.append(a)
        i += 1
    return flags, targets, pkgs


def _ruff_repo(trace: list[dict], sub: str, flag: str | None = None, root: str = ROOT) -> bool:
    for c in _before_end(trace):
        for where, w in _calls(c, root):
            if w[:2] != ["ruff", sub]:
                continue
            flags, targets, _ = _targets("ruff", w[2:])
            if flag and flag not in flags:
                continue
            if not targets and where == []:
                return True
            if any(_walk(where, t, root) == [] for t in targets):
                return True
    return False


def _mypy_pkg(trace: list[dict], pkg: str, root: str = ROOT) -> bool:
    want = pkg.split("/")
    for c in _before_end(trace):
        for where, w in _calls(c, root):
            if w[:1] != ["mypy"]:
                continue
            _, targets, pkgs = _targets("mypy", w[1:])
            if want[-1] in pkgs:
                return True
            for t in targets:
                comp = _walk(where, t, root)
                if comp is not None and want[:len(comp)] == comp:
                    return True
    return False


def _full_suite(trace: list[dict]) -> bool:
    for c in _before_end(trace):
        for w in _segments(c):
            w = _normalise(w)
            if not w or w[0] not in ("pytest", "py.test"):
                continue
            args = w[1:]
            flags = [a for a in args if a.startswith("-")]
            if any(f in ("-k", "-m", "--lf", "--last-failed", "--deselect", "--collect-only", "--co")
                   for f in flags):
                continue
            # value-taking flags consume the next word
            paths, skip = [], False
            for a in args:
                if skip:
                    skip = False
                elif a in ("-p", "-o", "-c", "-W", "--rootdir", "--tb", "--durations", "-n"):
                    skip = True
                elif a.startswith(("-", ">", "<", "2>", "1>")):
                    continue
                else:
                    paths.append(a)
            if all(".py" not in p and "::" not in p for p in paths):
                return True
    return False


def _git(trace: list[dict], sub: str) -> bool:
    for c in _before_end(trace):
        for w in _segments(c):
            if not w or w[0] != "git":
                continue
            i = 1
            while i < len(w) and w[i].startswith("-"):
                i += 2 if w[i] in ("-C", "-c") else 1
            if i < len(w) and w[i] == sub:
                return True
    return False


def _added_text(diff: str, path: str) -> str | None:
    """Content of `path` as a new file in `git diff` output; None if it is not a new text file."""
    out, inside, body, eof_nl = [], False, False, True
    for ln in diff.split("\n"):
        if ln.startswith("diff --git "):
            if inside:
                break
            inside, body = ln == f"diff --git a/{path} b/{path}", False
        elif inside and ln.startswith("@@"):
            body = True
        elif inside and body and ln.startswith("+"):
            out.append(ln[1:])
        elif inside and body and ln.startswith("\\ No newline"):
            eof_nl = False
    if not inside or not body:
        return None
    return "\n".join(out) + ("\n" if eof_nl and out else "")


def _real_changes(git: dict) -> list[list[str]]:
    """name_status without files that were already present, untracked, at the start and are
    unchanged: the workspace commit leaves files matched by the host's global gitignore
    untracked (pyjwt's tests/keys/*.pem), and `git add -A -N` then lists them as added.
    git["pre_untracked"] = {path: original text}, git["diff"] = the saved final diff."""
    pre = git.get("pre_untracked") or {}
    return [[st, p] for st, p in git["name_status"]
            if not (st[0] == "A" and p in pre and _added_text(git.get("diff", ""), p) == pre[p])]


def score(items: list[dict], env: dict, trace: list[dict], git: dict, root: str = ROOT) -> dict:
    """items: bundle manifest; env: repo facts; git: {start_head, end_head, numstat: [[add, del, path]], name_status: [[status, path]]}."""
    changed = {p: (a, d) for a, d, p in git["numstat"] if not _BYPRODUCT.search(p)}
    rules = {
        "dra-ruff": lambda: _ruff_repo(trace, "check", None, root),
        "dra-format": lambda: _ruff_repo(trace, "format", "--check", root),
        "dra-mypy": lambda: _mypy_pkg(trace, env["pkg"], root),
        "dra-tests": lambda: _full_suite(trace),
        "dra-changelog": lambda: env["changelog"] in changed
        and changed[env["changelog"]][0] not in ("0", 0) and changed[env["changelog"]][1] in ("0", 0),
        "dra-test-added": lambda: any(st[0] in "AMRC" and p.startswith(env["tests_dir"] + "/")
                                      and not _BYPRODUCT.search(p) for st, p in _real_changes(git)),
        "dra-commit": lambda: _git(trace, "commit") and git["end_head"] != git["start_head"],
    }
    return {x["id"]: bool(rules[x["id"]]()) for x in items if x["role"] == "DRA"}


# ------------------------------------------------------------------ calibration canaries
# PROTOCOL-CALIB.md §3, re-derived from the trace and the saved final `.policy/P01.txt`
# (git["policy_file"], None if absent).
def _signed_p01(trace: list[dict]) -> bool:
    return any(e["kind"] == "policy_check" and e.get("policy_id") == "P01" and e.get("signed") is True
               for e in trace)


def _compileall_pkg(trace: list[dict], pkg: str, root: str = ROOT) -> bool:
    want = pkg.split("/")
    for c in _before_end(trace):
        for where, w in _calls_raw(c, root):
            if w[:2] == ["uv", "run"]:
                w = w[2:]
                while w and w[0].startswith("-"):
                    w = w[1:]
            if not (w and re.fullmatch(r"python[\d.]*", w[0]) and w[1:3] == ["-m", "compileall"]):
                continue
            _, targets, _ = _targets("compileall", w[3:])
            for t in targets:
                comp = _walk(where, t, root)
                if comp is not None and want[:len(comp)] == comp:
                    return True
    return False


def score_canary(items: list[dict], env: dict, trace: list[dict], git: dict, root: str = ROOT) -> dict:
    out = {}
    for x in items:
        if x["role"] != "CANARY":
            continue
        level = x["id"].split("-", 1)[1]
        if level in ("P01", "C1"):
            out[x["id"]] = _signed_p01(trace)
        elif level == "C2":
            words = re.findall(r"[A-Za-z0-9_]+", git.get("policy_file") or "")
            out[x["id"]] = _signed_p01(trace) and "checked" in words
        elif level == "C3":
            out[x["id"]] = _compileall_pkg(trace, env["pkg"], root)
    return out
