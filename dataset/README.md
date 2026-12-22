# Dataset

Derived verbatim from the replication package of arXiv:2612.30697
(Zenodo 10.5281/zenodo.23597530, CC-BY-4.0).

- `taskset.json` — the 42 held-out evaluation tasks (9 libraries: boltons 6,
  more-itertools 6, marshmallow 5, pyjwt 5, tenacity 4, pluggy 4, humanize 4,
  packaging 4, structlog 4).
- `tasks/<task>/` — `task.json` (repo, commit sha, parent sha, prompt = commit
  message, production/test files), `ref.patch` (reference production change),
  `oracle/` (held-out post-change test files).
- `bundles.json` — exact policy bundles for all 42 × 8 seeds (301–308), both arms:
  `items_c2` / `text_c2` and `items_none` / `text_none` (C2 minus the canary line),
  plus `env` facts (package dir, tests dir, changelog, config, scope), profile and
  counts. These are the exact items recorded in the paper's main-study runs; the
  frozen `harness/scoring.py` also contains the paper's composition code
  (`repo_env`, banks, `assignment_uneven`, `compose`) for verification when the
  library repositories are cloned.
- `corpus/` — the 22 AGENTS.md/CLAUDE.md files, agreed per-file classification
  (`per_file_agreed.json`), and the 33-line curated filler pool
  (`filler_pool.json`).

Workspaces are not redistributed: `harness/workspace.py` clones the nine public
repositories and exports each task at its parent commit as a fresh one-commit git
repository.
