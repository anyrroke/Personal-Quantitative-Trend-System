#!/usr/bin/env bash
# Start the local PersonalQuantPlatform (Phase 10-L, native mode; PQP_MODE=docker uses Compose).
#   ./scripts/pqp-start.sh            # idempotent: a running, healthy instance is left alone
# Binds to 127.0.0.1 only. Uses its own application database cluster under $PQP_HOME
# (never the production database pqp). Never installs dependencies.
#
# Order (P10-12 / WP10LR1-01, 2026-12-12): lock -> PQP_HOME + cluster -> PostgreSQL identity ->
# start PostgreSQL if stopped -> pg_isready -> application database exists (an existing database
# is NEVER migrated implicitly) -> API identity -> running API: identity + readiness only (never a
# second API) / no API: start it -> final readiness of BOTH. A running API whose database was
# down therefore gets its database back, and success is reported only when both are ready.
# Exit codes: 0 ready; 1 failed (nothing reported as healthy); 2 refused configuration.
source "$(dirname "$0")/lib/pqp-common.sh"

if [ "${PQP_MODE:-native}" = "docker" ]; then
  pqp_require docker
  pqp_dirs
  pqp_compose -f "$PQP_REPO/deploy/docker-compose.yml" --env-file "$PQP_HOME/compose.env" up -d
  exit $?
fi

pqp_require pg_ctl initdb psql pg_isready createdb curl
pqp_dirs
pqp_lock                                                            # 1) lock (waits, never races)

started_pid=""
cleanup_failed_start() {  # never leave a PID file that does not identify our live server
  if [ -n "$started_pid" ] && ! pqp_identity_ok "$started_pid" "$(pqp_proc_start "$started_pid")"; then
    rm -f "$PQP_API_PID"
  fi
  if [ -f "$PQP_API_PID" ] && ! pqp_api_pid >/dev/null; then rm -f "$PQP_API_PID"; fi
}
fail() { cleanup_failed_start; pqp_fail "$*"; }

# 2) PQP_HOME + cluster (initialised only when absent, only inside $PQP_HOME)
fresh=0
if [ ! -f "$PQP_PG_DATA/PG_VERSION" ]; then
  pqp_info "initialising the application database cluster in $PQP_PG_DATA"
  initdb -D "$PQP_PG_DATA" -U "$PQP_PG_USER" -A trust -E UTF8 --no-instructions >"$PQP_LOGS/initdb.log" 2>&1 \
    || fail "initdb failed (see $PQP_LOGS/initdb.log)"
fi

# 3) + 4) PostgreSQL identity (pg_ctl status checks postmaster.pid against a live postmaster of
#         THIS data directory); start it when it is not running
if pqp_pg_running; then
  pqp_info "application database: running"
else
  [ -f "$PQP_PG_DATA/postmaster.pid" ] && pqp_warn "stale postmaster.pid (no live postmaster): PostgreSQL removes it on start"
  pqp_info "application database: stopped - starting it"
  pqp_pg_start || fail "PostgreSQL did not start (see $PQP_LOGS/postgres.log)"
fi

# 5) readiness
pqp_wait_pg_ready "${PQP_PG_READY_WAIT:-30}" || fail "application database not ready (pg_isready)"

# 6) application database (created only when missing; schema handled below, never implicitly)
if ! psql -h "$PQP_PG_SOCK" -p "$PQP_PG_PORT" -U "$PQP_PG_USER" -d postgres -tAc \
     "SELECT 1 FROM pg_database WHERE datname = '$PQP_APP_DB'" | grep -q 1; then
  createdb -h "$PQP_PG_SOCK" -p "$PQP_PG_PORT" -U "$PQP_PG_USER" "$PQP_APP_DB" || fail "createdb failed"
  fresh=1
fi
PQP_API_APP_DATABASE_URL="$(pqp_app_db_url)"
export PQP_API_APP_DATABASE_URL
PY="$PQP_REPO/.venv/bin/python"
[ -x "$PY" ] || fail "project virtualenv missing (.venv) - run 'uv sync' (needs approval)"
# schema: applied automatically ONLY to a database this script just created; otherwise only with
# PQP_INIT=1 (an existing database is never migrated implicitly)
if ! "$PY" -m pqp.ops.appdb status | grep -q "revision: app_0001"; then
  if [ "$fresh" = 1 ] || [ "${PQP_INIT:-0}" = 1 ]; then
    "$PY" -m pqp.ops.appdb init || fail "schema initialisation failed"
  else
    fail "application database not initialised: run with PQP_INIT=1 after checking it"
  fi
fi

wait_ready() {  # wait_ready SECONDS -> 0 when the API answers ready (dependencies included)
  local i=0
  while [ "$i" -lt $(( $1 * 2 )) ]; do
    [ "$(pqp_http_code "$PQP_URL/api/v1/health/ready")" = 200 ] && return 0
    if [ -n "$started_pid" ] && ! pqp_api_pid >/dev/null; then return 2; fi
    sleep 0.5; i=$((i + 1))
  done
  return 1
}

# 7) + 8) API identity: a running API is only checked, never started twice
if pid="$(pqp_api_pid)"; then
  if wait_ready "${PQP_API_READY_WAIT:-30}"; then
    pqp_info "already running (pid $pid), database and API ready: $PQP_URL"
    exit 0
  fi
  pqp_fail "API is running (pid $pid) but NOT ready (see $PQP_LOGS/api.log); not starting a second one"
fi

# 9) start the API
rm -f "$PQP_API_PID"                # stale / foreign record: never signalled, just replaced
if pqp_port_in_use; then
  fail "port $PQP_PORT on $PQP_HOST is already in use by another process (set PQP_PORT)"
fi
if [ ! -f "$PQP_WEB_DIST/index.html" ]; then  # built from the locked dependencies; never installs
  [ -d "$PQP_REPO/web/node_modules" ] || fail "web UI not built and web/node_modules missing (run 'npm ci' in web/ - needs approval)"
  pqp_info "building the web UI"
  (cd "$PQP_REPO/web" && npm run build >"$PQP_LOGS/web-build.log" 2>&1) || fail "web build failed (see $PQP_LOGS/web-build.log)"
fi
users="$("$PY" -m pqp.ops.users list | wc -l | tr -d ' ')"
[ "$users" != 0 ] || pqp_warn "no user exists yet: ./scripts/pqp-user.sh create --username <name>"
# R10-5: rotate the uvicorn stdout log (api.log itself rotates in-process): 10 MB, keep 3
out_log="$PQP_LOGS/api.stdout.log"
if [ -f "$out_log" ] && [ "$(wc -c <"$out_log")" -gt 10485760 ]; then
  for i in 2 1; do [ -f "$out_log.$i" ] && mv "$out_log.$i" "$out_log.$((i + 1))"; done
  mv "$out_log" "$out_log.1"
fi
cd "$PQP_REPO"
APP_ENV=prod PQP_LOG_FILE="$PQP_LOGS/api.log" PQP_LOG_JSON=1 PQP_WEB_DIST="$PQP_WEB_DIST" \
  nohup "$PY" -m uvicorn pqp.runtime.server:app --host "$PQP_HOST" --port "$PQP_PORT" \
  --no-proxy-headers --timeout-graceful-shutdown 20 --log-level warning \
  >>"$PQP_LOGS/api.stdout.log" 2>&1 &
started_pid=$!
pqp_record_api_pid "$started_pid" || fail "API process exited immediately (see $PQP_LOGS/api.stdout.log)"

# 10) final readiness of PostgreSQL AND the API
rc=0; wait_ready "${PQP_API_READY_WAIT:-30}" || rc=$?
if [ "$rc" = 2 ]; then
  tail -n 20 "$PQP_LOGS/api.stdout.log" >&2 || true
  fail "API process exited during start-up (see $PQP_LOGS/api.stdout.log)"
elif [ "$rc" != 0 ]; then
  fail "API not ready after ${PQP_API_READY_WAIT:-30} s (see $PQP_LOGS); it keeps running - check ./scripts/pqp-health.sh"
fi
pqp_pg_ready || fail "application database not ready after API start"
pqp_info "running (pid $(pqp_api_pid)) - open $PQP_URL/ in Chrome"
