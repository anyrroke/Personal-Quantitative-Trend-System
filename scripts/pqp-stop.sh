#!/usr/bin/env bash
# Stop the local PersonalQuantPlatform gracefully (SIGTERM, then the database). Never deletes
# data: the database cluster, backups and logs under $PQP_HOME are kept.
#   ./scripts/pqp-stop.sh [--keep-db]
source "$(dirname "$0")/lib/pqp-common.sh"

if [ "${PQP_MODE:-native}" = "docker" ]; then
  pqp_compose -f "$PQP_REPO/deploy/docker-compose.yml" --env-file "$PQP_HOME/compose.env" stop
  exit $?
fi

pqp_dirs
pqp_lock
timeout="${PQP_STOP_TIMEOUT:-25}"
if rec="$(pqp_read_api_pid)"; then
  pid="${rec%%$(printf '\t')*}"; start="${rec#*$(printf '\t')}"
  if pqp_identity_ok "$pid" "$start"; then
    kill -TERM "$pid" 2>/dev/null || true
    waited=0
    # keep waiting only while the SAME process (pid + start time + command) is alive
    while [ "$waited" -lt $((timeout * 2)) ] && pqp_identity_ok "$pid" "$start"; do
      sleep 0.5; waited=$((waited + 1))
    done
    if pqp_identity_ok "$pid" "$start"; then  # re-verified immediately before SIGKILL
      pqp_warn "API did not stop within ${timeout} s; sending SIGKILL"
      kill -KILL "$pid" 2>/dev/null || true
      for _ in 1 2 3 4 5 6 7 8 9 10; do pqp_identity_ok "$pid" "$start" || break; sleep 0.5; done
    fi
    pqp_info "API stopped"
  else
    pqp_info "API not running (stale PID file: process gone or PID reused by another program - nothing signalled)"
  fi
  # remove the PID file only if it is still the record we acted on (a new start keeps its own)
  [ "$(pqp_read_api_pid 2>/dev/null)" = "$rec" ] && ! pqp_identity_ok "$pid" "$start" && rm -f "$PQP_API_PID"
  true
else
  [ -f "$PQP_API_PID" ] && pqp_warn "unreadable PID file (old format) - nothing signalled; removing it" && rm -f "$PQP_API_PID"
  pqp_info "API not running"
fi
if [ "${1:-}" != "--keep-db" ] && [ -f "$PQP_PG_DATA/PG_VERSION" ] && pqp_pg_running; then
  pg_ctl -D "$PQP_PG_DATA" -w -t 60 -m fast stop >/dev/null && pqp_info "application database stopped (data kept)"
fi
