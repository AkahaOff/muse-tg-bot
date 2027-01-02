# Changelog

## v1.3.0 — 2027-01-02
- On-demand power (`scripts/tg-power.sh`): off by default, turn on when
  asked, auto-off after 2h idle (`TG_IDLE_LIMIT`), optional alert.
- Self-healing resident poller: watch.sh reinstalls+starts the systemd
  service when its heartbeat is stale >30s (unit can vanish on runtime
  layer refresh).
- Watchdog guidance for hook-scheduler failures.

## v1.2.0 — 2027-01-02
- Resident poller daemon (`tg-daemon.sh` + systemd unit template) to
  avoid hook polling gaps while the owner is inactive.

## v1.1.0 — 2027-01-02
- Block alerts default to a Telegram DM to the owner; `TG_ALERT_CMD`
  optional override (no other channel required).

## v1.0.0 — 2027-01-02
- Initial release: owner chat, group @mentions, isolated stranger chat
  (50/day), sign-in quota, rate limits, script-only anti-manipulation
  guards, text-only non-owners, 14-day session cleanup.
