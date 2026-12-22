#!/usr/bin/env bash
# State of the local PersonalQuantPlatform, each part shown separately (WP10LR1-02):
# database process, database readiness, API process identity, API liveness, API readiness.
# A live process is never reported as healthy on its own.
# Exit: 0 everything ready; 3 API stopped; 4 running but degraded (database or readiness).
source "$(dirname "$0")/lib/pqp-common.sh"

if [ -f "$PQP_PG_DATA/PG_VERSION" ] && pqp_pg_running; then db_proc=running; else db_proc=stopped; fi
if pqp_pg_ready; then db_ready=ready; else db_ready=not-ready; fi
pqp_info "database process  : $db_proc (data $PQP_PG_DATA)"
pqp_info "database readiness: $db_ready (socket $PQP_PG_SOCK, database $PQP_APP_DB)"

rc=0
if pid="$(pqp_api_pid)"; then
  pqp_info "API process       : running (pid $pid, identity verified: pid + start time + command)"
  live="$(pqp_http_code "$PQP_URL/api/v1/health/live")"
  ready="$(pqp_http_code "$PQP_URL/api/v1/health/ready")"
  pqp_info "API liveness      : $live"
  pqp_info "API readiness     : $ready"
  if [ "$live" != 200 ] || [ "$ready" != 200 ] || [ "$db_ready" != ready ]; then rc=4; fi
else
  if [ -f "$PQP_API_PID" ]; then
    pqp_info "API process       : stopped (stale or foreign PID record - never signalled)"
  else
    pqp_info "API process       : stopped"
  fi
  rc=3
fi
case "$rc" in
  0) pqp_info "overall           : READY ($PQP_URL)";;
  3) pqp_info "overall           : STOPPED";;
  4) pqp_info "overall           : DEGRADED (process alive but not ready - not healthy)";;
esac

if [ -f "$PQP_BACKUPS/status/last_success.json" ]; then
  pqp_info "last backup       : $(grep -o '"at": "[^"]*"' "$PQP_BACKUPS/status/last_success.json" | cut -d'"' -f4)"
else
  pqp_info "last backup       : none"
fi
[ -f "$PQP_BACKUPS/status/last_failure.json" ] && pqp_warn "a backup failure is recorded in $PQP_BACKUPS/status/last_failure.json"
exit $rc
