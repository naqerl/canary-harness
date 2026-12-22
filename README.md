# Canaries in the Harness — replication with pi + DeepSeek V4.1 Flash

Replication of the preliminary study in **"Canaries in the Harness: Investigating
Instruction Compliance in Coding Agents"** (Christoph Treude, arXiv:2612.30697,
<https://arxiv.org/abs/2612.30697>) with two substitutions only:

- **Model:** `magpie/auto/deepseek-v4.1-flash`, thinking `high` (Magpie gateway)
- **Harness:** pi 1.10.0 print mode, with a small per-run extension providing the
  paper's `record_policy_check` and `finish` tools

Everything else follows the paper and its replication package (Zenodo
10.5281/zenodo.23597530, CC-BY-4.0): the exact 42 held-out tasks, the exact
336 (task, seed 301–308) policy bundles, the C2 canary, the seven automatically
checked obligations, the 150-tool-call / $1 / 200k-token limits, the system-prompt
policy delivery, the frozen scorers, and the frozen analysis definitions. The
no-canary arm (NONE, same bundles minus the canary line) is the paper package's
paired reactivity control and is run if the $30 budget allows (see
`prereg/AMENDMENTS.md` A5). The paper's judgment-rule annotation is run with DeepSeek only: two
independent pi 1.10.0 DeepSeek judge passes and a DeepSeek adjudication pass
substitute for the paper's Claude Sonnet 5 + GPT-5.4 judges and human adjudicator
(AMENDMENTS A4/A7). Every model call in this repository uses
`magpie/auto/deepseek-v4.1-flash` via pi 1.10.0 — no other model or provider.
The paper's M (gpt-4.1-mini), G (gpt-4.1) and H (claude-haiku) model roles are
all substituted by this single DeepSeek model; the primary endpoint runs the M
role and a separate G cross-model arm is not run because it would be identical
to M (AMENDMENTS A7/A11).

**Status:** see `results/pilot/PILOT-REPORT.md` and `results/main/` for the current
pilot/sweep status. Design frozen before data in `prereg/design.md` +
`prereg/AMENDMENTS.md`.

## Repo layout

- `prereg/` — frozen design, pre-data amendments, method extraction and commit/hash
  records (`DESIGN-COMMIT.txt`, `AMENDMENT-COMMIT.txt`).
- `dataset/` — 42 held-out task bundles (`tasks/`), exact frozen policy bundles
  (`bundles.json`), corpus/filler pool used to compose them (`corpus/`), task list.
- `harness/` — pi runner, recording proxy (cost/context caps, request logs),
  netguard, pi extension, task workspaces/venvs, primary scorer (`scoring.py`,
  from the paper's `scout_bank.py` with dynamic workspace root), independent second
  scorer (`score2.py`, from `scout_score2.py`), tests, orchestration.
- `analysis/` — the paper replication package's frozen analysis scripts
  (`analyze_main.py`, `analyze_calib.py`, `posthoc_nier.py`,
  `posthoc_task_success.py`, `exploratory_main.py`) adapted only for result paths,
  plus `table2.py` (paper Table II replication).
- `results/` — pilot and main results (rows, traces, artifacts, analysis JSON,
  reports). Raw per-run request logs are kept locally on the run box; large
  archives are zstd-compressed.

## Reproducing

Requirements: Python 3, git, gcc, node ≥22, `pi` 1.10.0, a Magpie API key in
`~/.pi/agent/models.json` (or `CANARY_API_KEY`). The runner expects the paper-layout
row schema and result tree, so the frozen analysis scripts run unchanged.

```bash
# on the run box (Ubuntu 24.04, root)
bash harness/setup_box.sh                      # apt deps, clone 9 repos, build netguard,
                                               # create per-task venvs, pi + node sync assumed
python3 harness/preflight.py                   # 42/42 oracle fail/parent pass/ref + tool launch
python3 harness/run_pilot.py --tasks tenacity-40fad18,boltons-970051b,humanize-c2c410c \
    --seeds 300 --arms C2,NONE --results-dir results/pilot --budget 30 --workers 2
python3 harness/run_sweep.py --endpoint primary --confirm-go    # C2, 336 runs
python3 harness/run_sweep.py --endpoint reactivity --confirm-go # NONE, 336 runs (budget allowing)
# analysis
cd analysis
python3 analyze_main.py agreement && python3 analyze_main.py report && python3 analyze_main.py test
python3 table2.py
python3 posthoc_nier.py && python3 posthoc_task_success.py
```

Unit tests (no API calls):

```bash
python3 -m unittest discover -s harness/tests -p 'test_*.py'
```

## Attribution and license

Task bundles, instruction-file corpus, policy bundles, predicates, scorers and
analysis scripts are derived from the replication package of arXiv:2612.30697,
Zenodo 10.5281/zenodo.23597530, licensed CC-BY-4.0. This replication adds the pi
harness adaptation, runner, proxy limits, extension and replication report.
