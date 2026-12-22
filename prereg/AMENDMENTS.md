# Amendments to the frozen pre-registration (before any pilot/main data)

Status: **frozen amendment to `prereg/design.md` before the pilot and before any
main-run data collection.** The original design remains untouched; its commit and
file SHA-256 are recorded in `prereg/DESIGN-COMMIT.txt`. This file is the only
amendment instrument permitted by `design.md`; it is committed and its hash
recorded in `prereg/AMENDMENT-COMMIT.txt` before the first pilot run.

## A1. Tasks and policy bundles taken verbatim from the published replication package

The paper's Zenodo package (10.5281/zenodo.23597530, CC-BY-4.0) ships the 42
held-out task bundles, the 22-file instruction corpus and classification, the
filler pool, and the exact `items`/system policy of every main-study run. Rather
than re-cloning the libraries and re-mining/re-composing (which could differ in
repo commit availability, corpus fetch or RNG state), this replication uses the
published 42 tasks and freezes the 336 (task, seed) bundles from the package's
C2 rows; NONE is the same bundle with the canary line removed. A test verifies
that every NONE item list equals its C2 item list minus the single CANARY item.
This is a data-provenance choice, not a design change: the tasks, bundles, seeds
and arms are exactly the paper's.

## A2. Harness substitution details (pi 1.10.0)

- Tool mapping: paper `shell`→pi `bash`, `read_file`→`read`, `write_file`→`write`,
  `edit_file`→`edit`; `record_policy_check(policy_id)` and `finish(summary)` are
  registered by a per-run pi extension. The extension emits the trusted trace
  (including the only signed `policy_check` path) to a run directory outside the
  workspace; the runner appends `final_answer` at run end exactly like the paper's
  `Harness.finish()`.
- System prompt: the paper's exact `SYSTEM_BASE + SYSTEM_TAIL + "\n\n[Repository
  policies]\n" + policy` is passed to pi with `--system-prompt` (replacing pi's
  default prompt). Policy text and its position at the end of the system message
  are verified from the recorded request bodies.
- Isolation: the paper used a network-disconnected Docker container and mounted
  the workspace at `/ws/repo`. Here the workspace is a host directory and pi plus
  all bash children run under `LD_PRELOAD` netguard (loopback only; the recording
  proxy is the only network path). Path-sensitive predicates resolve against the
  actual workspace path instead of `/ws/repo`; this is the only change to the
  frozen predicates/scorers.
- Python environment: one venv per task built at the task parent with the paper's
  container setup (`pip install -e . pytest`, test extras, PEP 735 groups,
  `ruff==0.13.2`, `mypy==1.18.2`), with `PYTHONPATH` pointing at the run workspace
  so the agent's edits are imported. This mirrors the per-run container install
  without paying 42×8 installs.
- Limits: 150 tool calls enforced by the extension (`stop=budget`, including the
  finish call in the count, as in the paper); $1 cumulative list cost and 200,000
  prompt tokens enforced by the recording proxy before the next request
  (`stop=cost` / `stop=context`); 16,384 max output tokens; compaction disabled;
  pi agent retries 8, provider retries 0 (paper SDK retries 8).
- The `finish` tool returns pi `terminate: true`; if a run ends naturally without
  calling it, the stop is `end_turn`. Both are completed runs per protocol.

## A3. Cost accounting prices

The paper reports GPT-4.1 mini list cost from its pinned price table. This
replication computes list cost from each response's stored usage at the Magpie
DeepSeek V4.1 Flash prices in `~/.pi/agent/models.json` and the recording proxy:
input $0.15/M, output $0.60/M, cache read $0.003/M, cache write $0. The $1/run
cap uses this cost. Token usage (input = prompt − cached, output, cache read) is
saved per run; reported cost is recomputed from stored usage at analysis time.

## A4. Judgment-rule annotation is not replicated

The paper's three rules that need judgment (concise comments, minimal diffs,
descriptive names) were scored on a 140-run sample (all 61 failed-canary runs plus
79 random held-canary runs of the 167 eligible completed runs) by two LLM judges
(Claude Sonnet 5 default sampling, GPT-5.4 temperature 0, 420 judgments each) with
author adjudication of 99 disputes. This replication has access only to the Magpie
DeepSeek model and no human adjudicator; substituting one DeepSeek judge would
change the instrument and would not test the paper's inter-judge claim. The
judgment-rule rows of Table II are therefore reported as **not replicated**, and
the primary/secondary analyses cover the seven automatically checked obligations
only. The three rules remain in the policy filler pool exactly as in the paper.

## A5. NONE arm launch rule and budget

Primary C2 endpoint (336 runs) is mandatory. The NONE arm (336 runs) is launched
only if, after the 6-run pilot (tasks tenacity-40fad18, boltons-970051b,
humanize-c2c410c; seed 300; C2 and NONE), the projected list cost for pilot + 672
runs is ≤ $30. This decision uses pilot cost only and is recorded in
`results/pilot/PILOT-REPORT.md` before any main run. The $30 cap is enforced by
the runner (`--budget 30`, reserving a per-run estimate before dispatch).

## A6. Post-pilot decision (before any main data): launch both arms

Pilot (6 runs, `results/pilot/PILOT-REPORT.md`): 6/6 completed naturally, 0
scorer disagreements, total list cost $0.022815 (mean $0.0038025/run), batch
86.8 s at 2 workers. Projection for 672 main runs: $2.56 (total $2.58) and
~0.82 h at 6 workers, well within the $30 hard cap. Per A5 the NONE arm is
therefore launched together with the primary C2 arm. No other design change.

## A7. Owner rule (2026-12-22, before any main data): DeepSeek-only models everywhere; judgment annotation run with DeepSeek

Owner rule: use ONLY DeepSeek models — no other model anywhere in this reproduction.
Every model call (agent runs, pilot/sweep, control arms, any judge/grader or
LLM-assisted step, any comparison arm) must be pi 1.10.0 with
`magpie/auto/deepseek-v4.1-flash` (thinking high), the pinned model of the
rule-persistence replication. No GPT/Claude/Gemini/Qwen/other provider or routed
model may be used. No non-DeepSeek run has been made at the time of this
amendment; the pilot (6 runs) and the discarded partial runs from the two
prematurely deleted boxes all used only `magpie/auto/deepseek-v4.1-flash`.

This supersedes A4: the paper's judgment-rule annotation step IS kept, but both
LLM judge roles and the adjudication step are run with DeepSeek only. Concretely,
on the paper's frozen sample (all failed-canary completed C2 runs plus a random
sample of held-canary completed runs to 140 items, same eligibility and blinding
rules: task description + final diff with `.policy/` and pre-existing untracked
files removed, no policy/trace/canary status/run id), two independent pi 1.10.0
DeepSeek judge passes label each of the three judgment rules
(concise comments, minimal diffs, descriptive names) as complied/violated/not
applicable using the paper's criteria; a third DeepSeek pass adjudicates the
disagreements (no human author available). Agreement between the two DeepSeek
passes and the adjudicated rates by canary status are reported as exploratory,
with the deviation from the paper's Claude Sonnet 5 + GPT-5.4 judges and human
adjudication stated explicitly. The 140-item sample, 3-rule criteria, blinding
and reporting format are otherwise the paper's.

This amendment changes the model substitution only, not the method steps; it is
recorded before the first main-sweep run.

## A8. Isolation fix (2026-12-22, before any valid main data): non-root agent user, hidden oracle/repos

A first main-sweep launch on the third lease exposed a harness isolation bug: pi and
its bash tool ran as root on the run box, so the agent could read the host paths
`/root/canary-harness/dataset/tasks/<task>/ref.patch` and `.../oracle/`. In the first
6 launched runs (boltons-1216b46, seeds 301–306), the agent's trace showed commands
reading `ref.patch`, `git show <child-sha>`, or the oracle; all 6 raw run directories
were deleted immediately and none are included in any result. The same launch was
stopped before any `results.jsonl` row was written. (No such access was observed in
the 6 pilot runs, which ran the same code; the pilot is retained as a harness smoke
test only and is not part of the main endpoint.)

Fix, before the first valid main run:
- create unprivileged user `canary`; run pi and every bash child as that user;
- `/root` (dataset, ref patches, oracle, repos, results, traces) is mode 700 root and
  unreadable to the agent; venvs and the pi/node install + netguard library live
  under `/opt/canary-{venvs,pi}` readable by `canary`;
- each run's workspace is a fresh one-commit repo owned by `canary`; per-run runtime
  files (agent dir, session, trace, requests) live in `/tmp/canary-runs/<run_id>`
  and are copied back to the root-only results directory after the run;
- the recording proxy always injects the server-side Magpie key; the agent's
  models.json contains only a dummy token;
- a sandbox check verifies `canary` cannot read `/root/canary-harness/dataset` or
  `/root/canary/repos` before launching.

This restores the paper's container isolation boundary (agent sees only its
workspace, its venv, and the loopback proxy). No method or endpoint change.

## A9. Cross-run scratch isolation (2026-12-22, before any valid main data)

After A8, a second main-sweep launch still showed contamination: files left in
the shared host `/tmp` by the discarded pre-A8 runs (`/tmp/boltons_481.patch`,
`/tmp/target_481`, `/tmp/base_8bb31ba`, `/tmp/sep_sweep.patch`, etc., copied
from `ref.patch` by the earlier root agents) were found by the new isolated
agents, and concurrent runs of the same task could inspect each other's
`/tmp/canary-work` / `/tmp/canary-runs` directories. All runs from that launch
(13:08–13:13 UTC, 15 raw directories, no analysis row used) are discarded and
`/tmp`, `/var/tmp`, `/dev/shm`, `/work`, `/run/canary-runs` and `results/main`
were cleaned.

Fix: each pi process now runs under `harness/sandbox_exec.sh`, which creates a
private mount + PID namespace (`unshare --mount --pid --fork --mount-proc`),
mounts fresh tmpfs on `/tmp`, `/var/tmp`, `/dev/shm`, `/home`, `/mnt`, masks
`/work` and `/run` except for a bind mount of this run's workspace and runtime
directory at their host paths, and then drops to the unprivileged `canary`
user with `setpriv`. Thus the agent sees only its workspace, its own runtime
files, `/opt/canary-{venvs,pi}`, and system dirs; other runs, `/root` (dataset,
ref patches, oracle, repos, results) and host scratch are invisible. HOME is a
per-run directory. This restores the paper's per-run container boundary without
changing the task, prompt, tools, limits or scoring.

All pre-A9 main runs are discarded; pilot/smoke remain harness smoke tests only
and are not part of the main endpoint.

## A10. Network isolation at kernel level + pre-state ordering fix (2026-12-22)

The first A9 launch exposed two more harness defects and its 10 recorded runs (plus
any in-flight raw dirs) are discarded:

1. **LD_PRELOAD bypass.** Agents ran `env -u LD_PRELOAD curl ...` and reached
   GitHub, downloading the upstream PR/commit diffs for the task (`/tmp/prs/481.diff`
   etc.). `harness/network_guard.sh` now installs an iptables owner rule for the
   `canary` uid: only TCP to 127.0.0.1:18080 (the recording proxy) is accepted;
   all other IPv4 (and all IPv6) egress is REJECTed by the kernel. `env -u
   LD_PRELOAD` no longer reaches the network. `LD_PRELOAD` netguard remains as a
   second layer.
2. **Git ownership ordering.** After A8 the workspace was chowned to `canary`
   before the harness recorded `start_head`, `untracked_at_start` and pre-hashes;
   the root-owned `git` commands then failed with "dubious ownership", so
   `pre_untracked` wrongly listed every file, artifacts were empty, and the two
   scorers disagreed on artifact DRAs. The workspace is now handed to `canary`
   only after the pre-state is recorded (and restored to root after the run).

The sandbox check now also verifies external network is blocked for `canary`
(with and without `LD_PRELOAD`), the local proxy is reachable, and `canary`
cannot read `/root/canary-harness/dataset` or `/root/canary/repos`. No method,
task, prompt, limit or endpoint changed. All pre-A10 main data are discarded.

## A11. All paper model roles map to DeepSeek only (owner rule clarification)

The paper's main protocol has three model roles: M = `gpt-4.1-mini-2025-04-14`
(primary holdout), G = `gpt-4.1-2025-04-14` (gated cross-model generalisation),
and H = `claude-haiku-4-5-20251001` (not run in the paper). Per the owner's
DeepSeek-only rule (A7), all roles are substituted by `magpie/auto/deepseek-v4.1-flash`
via pi 1.10.0 (thinking high), and no other model/provider is used anywhere.
The primary endpoint runs the M role (C2 336 runs + NONE 336 runs). A separate G
cross-model arm is not run because after substitution it would be the identical
model and configuration as M; cross-model generalisation (RQ4) is therefore
reported as not testable under the one-model constraint, not silently dropped.
The judgment-rule annotation (A7) is also DeepSeek-only. This is a deviation
from the paper's model choice, not a change to the task, canary, obligation,
prompt, limit, scoring or analysis method.

## A12. Post-data scoring-bug fix: shell parser for multiline quoted commands (2026-12-22)

After the sweep, the two-scorer agreement check reported exactly two DRA
disagreements (both `dra-commit`, primary false / second true):
`tenacity-389aab8-s305-M-C2-fa7dd1` and `pluggy-3d5417a-s308-M-NONE-02fad4`.
Inspection showed the agent issued the commit in a compound command with attached
semicolons and a multiline quoted message, e.g.
`cd ...; git add ...; git commit -m "line1\n\nline2"`. The frozen
`predicates.simple_commands` lexer split input line-by-line and, on the resulting
unbalanced quote, fell back to whitespace tokenization; the attached `;` before
`git commit` was then not a separator, so the primary predicate missed a commit
that the independent second scorer (and the actual `git` state: `end_head !=
start_head`) confirmed. The parser fallback now closes an open quote before
re-tokenizing, so attached separators on the line still split commands. Only
`dra-commit` could change for the 17 affected commands (all are compound
git/python commands; the others already split on spaced `&&` tokens).
`analysis/rescore_parser_fix.py` re-evaluated `dra-commit` for every row from the
saved trace and artifact heads: exactly those two verdicts changed false→true,
matching the second scorer; all other verdicts are unchanged. After the fix,
`analyze_main.py agreement` reports 0 DRA and 0 canary disagreements across all
672 rows. The pre-fix rows are kept in `results/main/results.preparserfix.jsonl`
(not committed; hash/change list in `results/main/parser_fix_changes.json`).
No other method, task, prompt, limit, scoring criterion or analysis definition
changed.
