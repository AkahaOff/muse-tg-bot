#!/usr/bin/env bash
# Telegram bridge hook: long-poll via tg.py, wake Muse only for queued
# owner messages. Script-only polling burns no tokens.
set -euo pipefail
umask 077
if [ -z "${HATCH_HOOK_RUNTIME:-}" ] || [ ! -r "$HATCH_HOOK_RUNTIME" ]; then
  echo "tg-watch: HATCH_HOOK_RUNTIME unset/unreadable" >&2
  exit 1
fi
source "$HATCH_HOOK_RUNTIME"

BRIDGE="${TG_BRIDGE_DIR:-$HOME/workspace/tools/telegram-bridge}"
export TG_DATA_DIR="${TG_DATA_DIR:-$HOME/workspace/tools/telegram-data}"
export TG_STATE_DIR="${TG_STATE_DIR:-$HOME/workspace/tools/telegram-state}"
mkdir -p "$TG_STATE_DIR"
# Isolation: the group hook (telegram-group-watch) watches the stranger
# queue and delivers to its own side chat; the owner hook watches only
# the owner's queue. Same script, chosen by hook script filename.
case "${TG_QUEUE:-$(basename "$0")}" in
  *group*)
    PENDING="$TG_STATE_DIR/pending-group.json"
    PROC="$TG_STATE_DIR/processing-group.json"
    WAKE_REASON="telegram_group_messages"
    IS_GROUP=1
    ;;
  *)
    PENDING="$TG_STATE_DIR/pending.json"
    PROC="$TG_STATE_DIR/processing.json"
    WAKE_REASON="telegram_messages"
    IS_GROUP=0
    ;;
esac
DRY=${HATCH_HOOK_DRY_RUN:-0}
NOW=$(date +%s)

touch "$TG_STATE_DIR/heartbeat"

# Self-heal resident poller: the /etc unit can vanish (runtime layer
# refresh) while bot is ON. Reinstall+start it, throttled to 1/min.
if [ ! -f "$TG_STATE_DIR/bot-off" ]; then
  HB="$TG_STATE_DIR/daemon-heartbeat"
  hb_age=$((NOW - $(stat -c %Y "$HB" 2>/dev/null || echo 0)))
  heal_file="$TG_STATE_DIR/daemon-heal-last"
  heal_age=$((NOW - $(stat -c %Y "$heal_file" 2>/dev/null || echo 0)))
  if [ "$hb_age" -gt 30 ] && [ "$heal_age" -gt 60 ] && command -v systemctl >/dev/null 2>&1; then
    touch "$heal_file"
    cp "$BRIDGE/muse-telegram-poll.service" /etc/systemd/system/ 2>/dev/null || true
    systemctl daemon-reload >/dev/null 2>&1 || true
    systemctl enable --now muse-telegram-poll.service >/dev/null 2>&1 || true
    log "self-heal: reinstalled resident telegram poller"
  fi
fi

# On-demand power: bot-off file = off. Auto-off after TG_IDLE_LIMIT
# (default 7200s) with no messages, only when tg-power.sh is in use
# (power-on-at present), so always-on setups are unaffected.
if [ -f "$TG_STATE_DIR/bot-off" ]; then
  silent "bot powered off (on-demand mode)"
fi
if [ -f "$TG_STATE_DIR/power-on-at" ]; then
  IDLE_LIMIT=${TG_IDLE_LIMIT:-7200}
  last_act=$(python3 - "$TG_STATE_DIR" <<'PYEOF2' 2>/dev/null || echo 0
import json,sys,os
state=sys.argv[1]; last=0
try: last=max([u.get("last_seen",0) for u in json.load(open(os.path.join(state,"users.json"))).values()]+[0])
except Exception: pass
try: last=max(last,int(open(os.path.join(state,"power-on-at")).read().strip() or 0))
except Exception: pass
print(last)
PYEOF2
  )
  if [ "$last_act" -gt 0 ] && [ $((NOW - last_act)) -gt $IDLE_LIMIT ]; then
    date +%s > "$TG_STATE_DIR/bot-off"
    systemctl disable --now muse-telegram-poll.service >/dev/null 2>&1 || true
    if [ -n "${TG_ALERT_CMD:-}" ]; then
      echo "Telegram bot idle ${IDLE_LIMIT}s, auto-off. Say the word to turn it back on." | "$TG_ALERT_CMD" >/dev/null 2>&1 || true
    fi
    silent "bot auto-off after idle limit"
  fi
fi

queue_count() {
  [ -s "$1" ] || { echo 0; return; }
  jq -r '[.msgs[]?] | length' "$1" 2>/dev/null || echo 0
}

# Recycle a claim older than 10 min (worker died) back into pending.
if [ -f "$PROC" ] && [ -n "$(find "$PROC" -cmin +10 2>/dev/null || true)" ]; then
  proc_mtime=$(stat -c %Y "$PROC" 2>/dev/null || echo 0)
  if [ $((NOW - proc_mtime)) -ge 60 ]; then
    if [ "$(queue_count "$PENDING")" -eq 0 ]; then
      mv "$PROC" "$PENDING"
    else
      python3 - "$PROC" "$PENDING" <<'PYEOF' || true
import json, os, sys
proc, pend = sys.argv[1], sys.argv[2]
try:
    pm = json.load(open(proc)).get("msgs", [])
    cur = json.load(open(pend))
except Exception:
    sys.exit(1)
seen, merged = set(), []
for m in pm + cur.get("msgs", []):
    uid = m.get("update_id")
    if uid in seen:
        continue
    seen.add(uid)
    merged.append(m)
cur["msgs"] = merged
tmp = f"{pend}.merge.{os.getpid()}"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    json.dump(cur, f, ensure_ascii=False)
os.replace(tmp, pend)
os.unlink(proc)
PYEOF
    fi
    log "recovered stale telegram processing file"
  fi
fi

proc_active() {
  [ -s "$PROC" ] || return 1
  local pm
  pm=$(stat -c %Y "$PROC" 2>/dev/null || echo 0)
  [ "$pm" -gt 0 ] && [ $(($(date +%s) - pm)) -lt 90 ]
}

cnt=$(queue_count "$PENDING")
if [ "$cnt" -eq 0 ]; then
  if [ "$DRY" = "1" ]; then
    silent "dry-run: queue empty, poll skipped"
  fi
  # Resident daemon polls continuously; when its heartbeat is fresh the
  # hook only checks the queue (wake path), no duplicate Telegram poll.
  HB="$TG_STATE_DIR/daemon-heartbeat"
  if [ -f "$HB" ] && [ $((NOW - $(stat -c %Y "$HB" 2>/dev/null || echo 0))) -lt 30 ]; then
    silent "daemon polling, queue empty"
  fi
  # Only one hook polls Telegram at a time (single getUpdates cursor);
  # the other stays silent and wakes on its own queue next round.
  exec 9>"$TG_STATE_DIR/poll.lock"
  if ! flock -n 9; then
    silent "poll in progress by other telegram hook"
  fi
  out=$(timeout 60 python3 "$BRIDGE/tg.py" poll 2>/dev/null || echo "POLL_ERROR:crash")
  case "$out" in
    QUEUED:*)
      rm -f "$TG_STATE_DIR/poll-failing-since"
      cnt=$(queue_count "$PENDING")
      if [ "$cnt" -gt 0 ]; then
        python3 "$BRIDGE/tg.py" fetch-media >/dev/null 2>&1 || true
      fi
      ;;
    NO_TOKEN)
      silent "no telegram token yet"
      ;;
    *)
      # Alert only after 10 min of continuous failure, then hourly.
      since_file="$TG_STATE_DIR/poll-failing-since"
      [ -f "$since_file" ] || date +%s > "$since_file"
      since=$(cat "$since_file" 2>/dev/null || echo "$NOW")
      last_file="$TG_STATE_DIR/poll-alert-last"
      last=$(cat "$last_file" 2>/dev/null || echo 0)
      if [ "$IS_GROUP" = "0" ] && [ $((NOW - since)) -ge 600 ] && [ $((NOW - last)) -ge 3600 ]; then
        date +%s > "$last_file"
        wake "telegram_poll_failing" "{\"minutes\":$(( (NOW - since) / 60 ))}"
      fi
      silent "telegram poll error: $out"
      ;;
  esac
fi

if [ "$cnt" -gt 0 ]; then
  if proc_active; then
    silent "worker actively processing telegram queue"
  fi
  wake "$WAKE_REASON" "{\"count\":$cnt,\"pending_file\":\"$PENDING\"}"
fi
silent "no new telegram messages"
