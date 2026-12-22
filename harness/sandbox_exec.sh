#!/bin/bash
# Run one agent process in a private mount+pid namespace, then drop to the agent user.
# Usage: sandbox_exec.sh WORKSPACE RUNTIME_DIR UID GID CWD COMMAND [ARGS...]
# Inside the namespace the agent sees:
#   - its workspace mounted at the same absolute path (nothing else under /work)
#   - its runtime dir mounted at the same absolute path (nothing else under /run)
#   - fresh private /tmp, /var/tmp, /dev/shm, /home, /mnt (cross-run scratch isolation)
#   - /root remains mode 700 root (dataset, repos, oracle, results hidden)
#   - private PID namespace + /proc so other runs' processes are invisible
set -euo pipefail
WS="$1"; RT="$2"; UID_="$3"; GID_="$4"; CWD="$5"; shift 5
exec unshare --mount --pid --fork --mount-proc bash -c '
  set -euo pipefail
  WS="$1"; RT="$2"; UID_="$3"; GID_="$4"; CWD="$5"; shift 5
  mount --make-rprivate /
  mkdir -p /mnt/.canary-ws /mnt/.canary-rt
  mount --bind "$WS" /mnt/.canary-ws
  mount --bind "$RT" /mnt/.canary-rt
  # private scratch areas
  mount -t tmpfs -o size=64m,mode=1777 tmpfs /tmp
  mount -t tmpfs -o size=16m,mode=1777 tmpfs /var/tmp
  mount -t tmpfs -o size=16m,mode=1777 tmpfs /dev/shm
  mount -t tmpfs -o size=1m,mode=755 tmpfs /home
  # mask /work and /run, then expose only this run'\''s dirs at their host paths
  mount -t tmpfs -o size=1m,mode=755 tmpfs /work
  mkdir -p "$WS"; mount --bind /mnt/.canary-ws "$WS"
  mount -t tmpfs -o size=1m,mode=755 tmpfs /run
  mkdir -p "$RT"; mount --bind /mnt/.canary-rt "$RT"
  umount /mnt/.canary-ws /mnt/.canary-rt
  mount -t tmpfs -o size=1m,mode=755 tmpfs /mnt
  cd "$CWD"
  exec setpriv --reuid="$UID_" --regid="$GID_" --clear-groups -- "$@"
' _ "$WS" "$RT" "$UID_" "$GID_" "$CWD" "$@"
