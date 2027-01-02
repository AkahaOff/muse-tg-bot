#!/bin/bash
# On-demand power: bot off by default, turn on when asked, auto-off
# after TG_IDLE_LIMIT seconds (default 2h) with no messages (watch.sh).
STATE="${TG_STATE_DIR:-$HOME/workspace/tools/telegram-state}"; mkdir -p "$STATE"
BRIDGE="${TG_BRIDGE_DIR:-$(cd "$(dirname "$0")" && pwd)}"
case "$1" in
  on) rm -f "$STATE/bot-off"; date +%s > "$STATE/power-on-at"
      cp "$BRIDGE/muse-telegram-poll.service" /etc/systemd/system/ 2>/dev/null || true
      systemctl daemon-reload >/dev/null 2>&1 || true
      systemctl enable --now muse-telegram-poll.service >/dev/null 2>&1 || true
      echo "ON";;
  off) date +%s > "$STATE/bot-off"
      systemctl disable --now muse-telegram-poll.service >/dev/null 2>&1 || true
      echo "OFF";;
  status) [ -f "$STATE/bot-off" ] && echo "OFF" || echo "ON";;
  *) echo "usage: tg-power.sh on|off|status"; exit 1;;
esac
