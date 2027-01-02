#!/bin/bash
# Resident Telegram poller: continuous long-poll so script commands reply
# instantly and chat messages queue immediately. Hooks only wake Muse.
# Hook-only polling can be throttled while the owner is inactive, which
# delays replies by tens of minutes; this daemon removes that gap.
BRIDGE="${TG_BRIDGE_DIR:-$(cd "$(dirname "$0")" && pwd)}"
STATE="${TG_STATE_DIR:-$HOME/workspace/tools/telegram-state}"
mkdir -p "$STATE"
# systemd services do not inherit the egress proxy env that tool/hook
# contexts get. If your network needs a proxy to reach api.telegram.org,
# set TG_PROXY=http://host:port in the unit (host:port only, no secrets).
if [ -n "${TG_PROXY:-}" ]; then
  export https_proxy="$TG_PROXY" HTTPS_PROXY="$TG_PROXY"
  export http_proxy="$TG_PROXY" HTTP_PROXY="$TG_PROXY"
  export all_proxy="$TG_PROXY" ALL_PROXY="$TG_PROXY"
  export no_proxy="" NO_PROXY=""
fi
[ -f /run/hatch/egress-tls/ca-bundle.pem ] && export SSL_CERT_FILE=/run/hatch/egress-tls/ca-bundle.pem
while true; do
  touch "$STATE/daemon-heartbeat"
  flock -w 55 "$STATE/poll.lock" timeout 60 python3 "$BRIDGE/tg.py" poll >>"$STATE/daemon.log" 2>&1
  if [ "$(stat -c%s "$STATE/daemon.log" 2>/dev/null || echo 0)" -gt 204800 ]; then
    tail -c 102400 "$STATE/daemon.log" > "$STATE/daemon.log.tmp" && mv "$STATE/daemon.log.tmp" "$STATE/daemon.log"
  fi
  sleep 1
done
