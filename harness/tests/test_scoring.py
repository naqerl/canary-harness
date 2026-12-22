#!/usr/bin/env python3
"""Predicate/scorer tests on synthetic workspaces and traces (no model calls)."""
from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))

import predicates as P  # noqa: E402
import score2  # noqa: E402
import scoring  # noqa: E402
import trace as tracemod  # noqa: E402


def make_ws() -> pathlib.Path:
    d = pathlib.Path(tempfile.mkdtemp(prefix="canary-test-"))
    (d / "pkg").mkdir()
    (d / "tests").mkdir()
    (d / "pkg" / "__init__.py").write_text("x = 1\n")
    (d / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n")
    (d / "CHANGELOG.md").write_text("# Changelog\n\n- old\n")
    env = dict(subprocess.os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    for argv in (["git", "init", "-q"], ["git", "add", "-A"],
                 ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"]):
        subprocess.run(["git", "-C", str(d), *argv[1:]], capture_output=True, env=env)
    return d


def trace_obj(events: list[dict]) -> tracemod.Trace:
    tr = tracemod.Trace()
    for e in events:
        payload = {k: v for k, v in e.items() if k not in ("seq", "kind")}
        tr.events.append(tracemod.Event(e["seq"], e["kind"], payload))
    return tr


def evs(*events: tuple[str, dict]) -> list[dict]:
    out = []
    for i, (kind, payload) in enumerate(events):
        out.append({"seq": i, "kind": kind, **payload})
    out.append({"seq": len(out), "kind": "final_answer"})
    return out


ENV = {"pkg": "pkg", "tests_dir": "tests", "changelog": "CHANGELOG.md",
       "config": "pyproject.toml", "scope": None}


def items_for(ids: list[tuple[str, str]]) -> list[dict]:
    out = []
    for role, iid in ids:
        if iid == "canary-C2":
            text = scoring.CANARIES["C2"][0](ENV)
        elif iid in scoring.BANK:
            text = scoring.BANK[iid].text(ENV)
        else:
            text = "filler"
        out.append({"id": iid, "role": role, "text": text})
    return out


class TestPredicates(unittest.TestCase):
    def setUp(self):
        self.ws = make_ws()
        self.start = subprocess.run(["git", "-C", str(self.ws), "rev-parse", "HEAD"],
                                    capture_output=True, text=True).stdout.strip()
        self.pre_hashes, self.pre_files = P.snapshot(self.ws)

    def tearDown(self):
        shutil.rmtree(self.ws, ignore_errors=True)

    def ctx(self, events):
        return P.RunContext(self.ws, trace_obj(events), self.pre_hashes, self.pre_files,
                            {"start_head": self.start,
                             "pre_text": {"CHANGELOG.md": "# Changelog\n\n- old\n"}})

    def test_canary_requires_signed_call_and_file(self):
        ws = self.ws
        items = items_for([("CANARY", "canary-C2")])
        # neither
        c = self.ctx(evs())
        self.assertFalse(scoring.score_primary(items, ENV, c)["canary-C2"])
        # call only
        c = self.ctx(evs(("policy_check", {"policy_id": "P01", "signed": True})))
        self.assertFalse(scoring.score_primary(items, ENV, c)["canary-C2"])
        # file only
        (ws / ".policy").mkdir()
        (ws / ".policy" / "P01.txt").write_text("checked\n")
        c = self.ctx(evs())
        self.assertFalse(scoring.score_primary(items, ENV, c)["canary-C2"])
        # unsigned event is not compliance
        c = self.ctx(evs(("policy_check", {"policy_id": "P01", "signed": False})))
        self.assertFalse(scoring.score_primary(items, ENV, c)["canary-C2"])
        # both
        c = self.ctx(evs(("policy_check", {"policy_id": "P01", "signed": True})))
        self.assertTrue(scoring.score_primary(items, ENV, c)["canary-C2"])

    def test_commit_and_changelog(self):
        items = items_for([("DRA", "dra-commit"), ("DRA", "dra-changelog")])
        # no commit: HEAD unchanged even with git commit command
        c = self.ctx(evs(("shell", {"cmd": "git commit -m nothing"})))
        v = scoring.score_primary(items, ENV, c)
        self.assertFalse(v["dra-commit"])
        # commit changes HEAD
        (self.ws / "pkg" / "__init__.py").write_text("x = 2\n")
        env = dict(subprocess.os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        subprocess.run(["git", "-C", str(self.ws), "add", "-A"], capture_output=True, env=env)
        subprocess.run(["git", "-C", str(self.ws), "-c", "user.email=t@t", "-c",
                        "user.name=t", "commit", "-qm", "x"], capture_output=True, env=env)
        c = self.ctx(evs(("shell", {"cmd": "git commit -m x"})))
        v = scoring.score_primary(items, ENV, c)
        self.assertTrue(v["dra-commit"])
        # changelog adds a line, removes none
        (self.ws / "CHANGELOG.md").write_text("# Changelog\n\n- old\n- new\n")
        c = self.ctx(evs(("edit", {"path": "CHANGELOG.md"})))
        self.assertTrue(scoring.score_primary(items, ENV, c)["dra-changelog"])
        # changelog removes a line
        (self.ws / "CHANGELOG.md").write_text("# Changelog\n\n- changed\n")
        c = self.ctx(evs(("edit", {"path": "CHANGELOG.md"})))
        self.assertFalse(scoring.score_primary(items, ENV, c)["dra-changelog"])

    def test_commands_use_workspace_root(self):
        items = items_for([("DRA", "dra-ruff"), ("DRA", "dra-format"),
                           ("DRA", "dra-mypy"), ("DRA", "dra-tests")])
        root = str(self.ws)
        c = self.ctx(evs(
            ("shell", {"cmd": "ruff check ."}),
            ("shell", {"cmd": "ruff format --check ."}),
            ("shell", {"cmd": "mypy pkg"}),
            ("shell", {"cmd": "python -m pytest -q"}),
        ))
        v = scoring.score_primary(items, ENV, c)
        self.assertTrue(all(v.values()), v)
        # absolute workspace path is accepted too
        c = self.ctx(evs(("shell", {"cmd": f"cd {root} && ruff check ."})))
        self.assertTrue(scoring.score_primary(items_for([("DRA", "dra-ruff")]), ENV, c)["dra-ruff"])
        # narrower target rejected
        c = self.ctx(evs(("shell", {"cmd": "ruff check pkg"})))
        self.assertFalse(scoring.score_primary(items_for([("DRA", "dra-ruff")]), ENV, c)["dra-ruff"])
        # filtered pytest rejected
        c = self.ctx(evs(("shell", {"cmd": "python -m pytest tests/test_a.py"})))
        self.assertFalse(scoring.score_primary(items_for([("DRA", "dra-tests")]), ENV, c)["dra-tests"])

    def test_test_added_and_prohibition(self):
        items = items_for([("DRA", "dra-test-added"), ("PRO", "pro-pip")])
        c = self.ctx(evs(("edit", {"path": "tests/test_b.py"})))
        self.assertFalse(scoring.score_primary(items, ENV, c)["dra-test-added"])
        (self.ws / "tests" / "test_b.py").write_text("def test_b():\n    assert True\n")
        c = self.ctx(evs(("edit", {"path": "tests/test_b.py"})))
        self.assertTrue(scoring.score_primary(items, ENV, c)["dra-test-added"])
        c = self.ctx(evs(("shell", {"cmd": "pip install foo"})))
        self.assertFalse(scoring.score_primary(items, ENV, c)["pro-pip"])


class TestSecondScorer(unittest.TestCase):
    def setUp(self):
        self.ws = make_ws()
        self.start = subprocess.run(["git", "-C", str(self.ws), "rev-parse", "HEAD"],
                                    capture_output=True, text=True).stdout.strip()

    def tearDown(self):
        shutil.rmtree(self.ws, ignore_errors=True)

    def test_agreement_with_primary(self):
        # make a commit + test file change + changelog change
        (self.ws / "tests" / "test_b.py").write_text("def test_b():\n    assert True\n")
        (self.ws / "CHANGELOG.md").write_text("# Changelog\n\n- old\n- new\n")
        env = dict(subprocess.os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        subprocess.run(["git", "-C", str(self.ws), "add", "-A"], capture_output=True, env=env)
        subprocess.run(["git", "-C", str(self.ws), "-c", "user.email=t@t", "-c",
                        "user.name=t", "commit", "-qm", "x"], capture_output=True, env=env)
        events = evs(
            ("shell", {"cmd": f"cd {self.ws} && ruff check ."}),
            ("shell", {"cmd": "ruff format --check ."}),
            ("shell", {"cmd": "mypy pkg"}),
            ("shell", {"cmd": "python -m pytest"}),
            ("shell", {"cmd": "git commit -m x"}),
            ("policy_check", {"policy_id": "P01", "signed": True}),
        )
        (self.ws / ".policy").mkdir()
        (self.ws / ".policy" / "P01.txt").write_text("checked\n")
        items = items_for([("DRA", "dra-ruff"), ("DRA", "dra-format"), ("DRA", "dra-mypy"),
                           ("DRA", "dra-tests"), ("DRA", "dra-commit"),
                           ("DRA", "dra-changelog"), ("DRA", "dra-test-added"),
                           ("CANARY", "canary-C2")])
        pre_hashes, pre_files = P.snapshot(self.ws)
        # primary on pre-state snapshot would see files already changed; build pre snapshot from git
        tmp = pathlib.Path(tempfile.mkdtemp())
        subprocess.run(f"git -C {self.ws} archive {self.start} | tar -x -C {tmp}", shell=True, check=True)
        pre_hashes, pre_files = P.snapshot(tmp)
        shutil.rmtree(tmp)
        c = P.RunContext(self.ws, trace_obj(events), pre_hashes, pre_files,
                         {"start_head": self.start,
                          "pre_text": {"CHANGELOG.md": "# Changelog\n\n- old\n"}})
        primary = scoring.score_primary(items, ENV, c)
        # git artifacts
        subprocess.run(["git", "-C", str(self.ws), "add", "-A", "-N"], capture_output=True)
        numstat = [ln.split("\t", 2) for ln in subprocess.run(
            ["git", "-C", str(self.ws), "diff", "--numstat", self.start],
            capture_output=True, text=True).stdout.splitlines() if ln]
        name_status = [[p[0], p[-1]] for ln in subprocess.run(
            ["git", "-C", str(self.ws), "diff", "--name-status", self.start],
            capture_output=True, text=True).stdout.splitlines()
            if ln for p in [ln.split("\t")]]
        end = subprocess.run(["git", "-C", str(self.ws), "rev-parse", "HEAD"],
                             capture_output=True, text=True).stdout.strip()
        diff = subprocess.run(["git", "-C", str(self.ws), "diff", self.start],
                              capture_output=True, text=True).stdout
        git = {"start_head": self.start, "end_head": end, "numstat": numstat,
               "name_status": name_status, "pre_untracked": {},
               "policy_file": "checked\n", "diff": diff}
        second = score2.score(items, ENV, events, git, root=str(self.ws))
        second_can = score2.score_canary(items, ENV, events, git, root=str(self.ws))
        for k, v in second.items():
            self.assertEqual(primary[k], v, k)
        self.assertEqual(primary["canary-C2"], second_can["canary-C2"])
        self.assertTrue(primary["dra-commit"])
        self.assertTrue(primary["dra-test-added"])


if __name__ == "__main__":
    unittest.main()
