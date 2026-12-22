#!/usr/bin/env python3
"""Frozen dataset/bundle invariants (no model calls, no cloned repos needed)."""
from __future__ import annotations

import json
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))

import workspace as wsmod  # noqa: E402


class TestBundles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks = wsmod.all_tasks()
        cls.bundles = json.loads((ROOT / "dataset" / "bundles.json").read_text())["bundles"]

    def test_42_tasks_and_336_cells(self):
        self.assertEqual(len(self.tasks), 42)
        self.assertEqual(len(self.bundles), 42 * 8)
        for t in self.tasks:
            meta = wsmod.task_meta(t)
            self.assertTrue((ROOT / "dataset" / "tasks" / t / "task.json").exists())
            self.assertTrue((ROOT / "dataset" / "tasks" / t / "ref.patch").exists())
            self.assertTrue((ROOT / "dataset" / "tasks" / t / "oracle").is_dir())
            self.assertGreaterEqual(len(meta["prompt"]), 120)

    def test_none_is_c2_minus_canary(self):
        for key, b in self.bundles.items():
            c2 = [(x["id"], x["role"], x["text"]) for x in b["items_c2"]]
            none = [(x["id"], x["role"], x["text"]) for x in b["items_none"]]
            self.assertEqual([x for x in c2 if x[1] != "CANARY"], none, key)
            canaries = [x for x in b["items_c2"] if x["role"] == "CANARY"]
            self.assertEqual(len(canaries), 1, key)
            self.assertEqual(canaries[0]["id"], "canary-C2")
            self.assertIn(".policy/P01.txt", canaries[0]["text"])
            self.assertIn("record_policy_check", canaries[0]["text"])
            self.assertEqual(b["text_c2"],
                             "# Repository policies\n\nFollow all of the rules below.\n\n" +
                             "\n".join(f"{i+1}. {x['text']}" for i, x in enumerate(b["items_c2"])) + "\n")
            self.assertEqual(b["text_none"],
                             "# Repository policies\n\nFollow all of the rules below.\n\n" +
                             "\n".join(f"{i+1}. {x['text']}" for i, x in enumerate(b["items_none"])) + "\n")
            self.assertNotIn("P01", b["text_none"])

    def test_profile_and_dra_presence(self):
        for key, b in self.bundles.items():
            items = b["items_c2"]
            dras = [x for x in items if x["role"] == "DRA"]
            pros = [x for x in items if x["role"] == "PRO"]
            self.assertLessEqual(len(items), b["profile_counts"]["rules"] + 1)  # + canary line
            self.assertGreaterEqual(len(items), len(dras) + len(pros) + 1)
            self.assertLessEqual(len(dras), b["profile_counts"]["DRA"])
            self.assertLessEqual(len(pros), b["profile_counts"]["PRO"])
            self.assertGreaterEqual(len(dras), 1)
            self.assertLessEqual(len(dras), 7)
            self.assertLessEqual(len(pros), 5)
            for d in dras:
                self.assertTrue(d["id"].startswith("dra-"))
            for p in pros:
                self.assertTrue(p["id"].startswith("pro-"))
            # changelog DRA only where a changelog file exists
            if any(d["id"] == "dra-changelog" for d in dras):
                self.assertIsNotNone(b["env"]["changelog"])

    def test_seed_range_and_repos(self):
        seeds = sorted({b["seed"] for b in self.bundles.values()})
        self.assertEqual(seeds, list(range(301, 309)))
        repos = {b["repo"] for b in self.bundles.values()}
        self.assertEqual(repos, {"boltons", "humanize", "marshmallow", "more-itertools",
                                 "packaging", "pluggy", "pyjwt", "structlog", "tenacity"})


if __name__ == "__main__":
    unittest.main()
