#!/bin/bash
# Kernel-enforced egress block for the unprivileged agent user: only TCP to the
# local recording proxy (127.0.0.1:18080) is allowed.  LD_PRELOAD netguard alone
# is bypassable with `env -u LD_PRELOAD`, so this is the primary network boundary.
set -euo pipefail
USER_NAME="${CANARY_RUN_USER:-canary}"
PORT="${CANARY_PROXY_PORT:-18080}"
UID_="$(id -u "$USER_NAME")"
iptables -N CANARY_OUT 2>/dev/null || true
iptables -F CANARY_OUT
iptables -A CANARY_OUT -o lo -p tcp -d 127.0.0.1 --dport "$PORT" -j ACCEPT
iptables -A CANARY_OUT -o lo -j REJECT
iptables -A CANARY_OUT -j REJECT
iptables -C OUTPUT -m owner --uid-owner "$UID_" -j CANARY_OUT 2>/dev/null || \
  iptables -A OUTPUT -m owner --uid-owner "$UID_" -j CANARY_OUT
if command -v ip6tables >/dev/null 2>&1; then
  ip6tables -N CANARY_OUT6 2>/dev/null || true
  ip6tables -F CANARY_OUT6
  ip6tables -A CANARY_OUT6 -j REJECT
  ip6tables -C OUTPUT -m owner --uid-owner "$UID_" -j CANARY_OUT6 2>/dev/null || \
    ip6tables -A OUTPUT -m owner --uid-owner "$UID_" -j CANARY_OUT6
fi
echo "network guard active for uid $UID_: loopback only to 127.0.0.1:$PORT"
