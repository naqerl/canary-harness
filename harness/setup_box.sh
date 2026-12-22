#!/usr/bin/env bash
# One-time setup for the canary replication run box (Ubuntu 24.04, root).
# Assumes pi 1.10.0 + node >=22 are present at /root/.pi/agent and /usr/local/bin/node
# (synced from the development host) and ~/.pi/agent/models.json carries the Magpie gateway config.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
REPOS_DIR="${CANARY_REPOS_DIR:-/root/canary/repos}"
VENVS_ROOT="${CANARY_VENVS_ROOT:-/opt/canary-venvs}"

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip gcc libc6-dev git curl ca-certificates \
  jq rsync zstd >/dev/null

# network guard shared library
gcc -shared -fPIC -O2 -o harness/libnetguard.so harness/netguard.c -ldl

# analysis python packages (system python, no model calls)
python3 -m pip install --quiet --break-system-packages -r harness/requirements.txt

mkdir -p "$REPOS_DIR" "$VENVS_ROOT"
python3 - <<'PY'
import sys, os, pathlib, concurrent.futures
sys.path.insert(0, str(pathlib.Path("harness").resolve()))
import workspace as w
repos = pathlib.Path(os.environ.get("CANARY_REPOS_DIR", "/root/canary/repos"))
venvs = pathlib.Path(os.environ.get("CANARY_VENVS_ROOT", "/opt/canary-venvs"))
w.ensure_repos(repos)
tasks = w.all_tasks()
print(f"installing {len(tasks)} task venvs ...", flush=True)
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
    futs = {ex.submit(w.install_task_venv, t, repos, venvs): t for t in tasks}
    bad = 0
    for fut in concurrent.futures.as_completed(futs):
        t = futs[fut]
        try:
            r = fut.result()
        except Exception as e:
            r = {"task": t, "status": "ERROR", "detail": repr(e)}
        print(t, r["status"], flush=True)
        if r["status"] not in ("OK", "exists"):
            bad += 1
    if bad:
        print(f"{bad} task venvs failed", flush=True)
        sys.exit(1)
PY
bash harness/network_guard.sh
echo "setup done"
