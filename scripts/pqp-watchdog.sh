#!/usr/bin/env bash
# R10-5: automatic recovery. One check per run (suitable for launchd StartInterval / cron):
# healthy -> nothing; unhealthy -> pqp-restart.sh, at most PQP_WATCHDOG_MAX restarts per hour
# (default 3; then it only reports, so a broken install is not restarted in a loop).
# Template for launchd (NOT installed automatically): deploy/launchd/com.pqp.watchdog.plist.
set -uo pipefail
[ -n "${PQP_HOME:-}" ] || { echo "refusing: set PQP_HOME explicitly" >&2; exit 2; }
DIR="$(cd "$(dirname "$0")" && pwd)"
state="$PQP_HOME/run/watchdog.restarts"; mkdir -p "$PQP_HOME/run"
"$DIR/pqp-health.sh" >/dev/null 2>&1 && exit 0
now=$(date +%s); max="${PQP_WATCHDOG_MAX:-3}"
recent=$( [ -f "$state" ] && awk -v n="$now" '$1 > n-3600' "$state" | wc -l | tr -d ' ' || echo 0)
if [ "$recent" -ge "$max" ]; then
  echo "[pqp-watchdog] unhealthy; $recent restarts in the last hour >= $max: not restarting" >&2; exit 4
fi
echo "$now" >> "$state"
echo "[pqp-watchdog] unhealthy -> restart ($((recent + 1))/$max this hour)" >&2
"$DIR/pqp-restart.sh"
