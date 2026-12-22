#!/usr/bin/env bash
# Shared settings for the Phase 10-L local operation scripts (sourced, not executed).
# Native mode: a dedicated PostgreSQL cluster for the APPLICATION database (Unix socket only,
# never the production database `pqp` / test database `pqp_test`) + one uvicorn process that
# serves the API and the built web UI on 127.0.0.1. Works with macOS bash 3.2 and Linux bash.
set -euo pipefail

PQP_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PQP_HOME="${PQP_HOME:-$HOME/.pqp-local}"
PQP_HOST="${PQP_HOST:-127.0.0.1}"
PQP_PORT="${PQP_PORT:-8000}"
PQP_APP_DB="${PQP_APP_DB:-pqp_local_app}"
PQP_PG_USER="${PQP_PG_USER:-pqp_local}"
PQP_PG_DATA="$PQP_HOME/pg/data"
PQP_PG_SOCK="$PQP_HOME/run/pg"
PQP_PG_PORT=5432   # only names the socket file inside $PQP_PG_SOCK; no TCP listener
PQP_RUN="$PQP_HOME/run"
PQP_LOGS="$PQP_HOME/logs"
PQP_BACKUPS="$PQP_HOME/backups"
PQP_KEYS="$PQP_HOME/keys"
PQP_API_PID="$PQP_RUN/api.pid"
PQP_WEB_DIST="${PQP_WEB_DIST:-$PQP_REPO/web/dist}"
case "$PQP_HOST" in *:*) PQP_URL="http://[$PQP_HOST]:$PQP_PORT";; *) PQP_URL="http://$PQP_HOST:$PQP_PORT";; esac
export PQP_HOME

# P10-FIX-02: same rule as pqp.ops.appdb.check_app_db_name; the URL is always built from it
case "$PQP_APP_DB" in
  pqp|pqp_test|postgres|template0|template1|*_test|*[!a-z0-9_]*) echo "refusing PQP_APP_DB=$PQP_APP_DB" >&2; exit 2;;
  pqp_?*) ;;
  *) echo "refusing PQP_APP_DB=$PQP_APP_DB (rule: pqp_[a-z0-9_]+)" >&2; exit 2;;
esac
PQP_API_APP_DATABASE_NAME="$PQP_APP_DB"
export PQP_API_APP_DATABASE_NAME
case "$PQP_HOST" in 127.0.0.1|localhost|::1) ;; *)
  echo "refusing PQP_HOST=$PQP_HOST: the local deployment binds to localhost only" >&2; exit 2;;
esac

# Unix socket paths are limited to ~103 bytes: with a long $PQP_HOME use a short private
# directory (0700, owned by this user) under /tmp instead.
if [ ${#PQP_PG_SOCK} -gt 80 ]; then
  PQP_PG_SOCK="/tmp/pqp-$(id -u)-$(printf '%s' "$PQP_HOME" | cksum | cut -d' ' -f1)"
fi

pqp_app_db_url() {
  printf 'postgresql+psycopg://%s@/%s?host=%s' "$PQP_PG_USER" "$PQP_APP_DB" "$PQP_PG_SOCK"
}

pqp_info()  { printf '[pqp] %s\n' "$*"; }
pqp_warn()  { printf '[pqp] WARNING: %s\n' "$*" >&2; }
pqp_fail()  { printf '[pqp] ERROR: %s\n' "$*" >&2; exit 1; }

pqp_require() {
  local missing=""
  for b in "$@"; do command -v "$b" >/dev/null 2>&1 || missing="$missing $b"; done
  [ -z "$missing" ] || pqp_fail "missing required tools:$missing"
}

pqp_dirs() {
  umask 077
  mkdir -p "$PQP_HOME" "$PQP_RUN" "$PQP_PG_SOCK" "$PQP_LOGS" "$PQP_BACKUPS" "$PQP_KEYS" "$PQP_HOME/pg"
  chmod 700 "$PQP_HOME" "$PQP_RUN" "$PQP_PG_SOCK" "$PQP_LOGS" "$PQP_BACKUPS" "$PQP_KEYS" "$PQP_HOME/pg"
  # the socket directory must be ours (a pre-created /tmp directory of another user is refused)
  [ -O "$PQP_PG_SOCK" ] || pqp_fail "socket directory $PQP_PG_SOCK is not owned by this user"
}

pqp_pg_running() { pg_ctl -D "$PQP_PG_DATA" status >/dev/null 2>&1; }
pqp_pg_ready() { pg_isready -h "$PQP_PG_SOCK" -p "$PQP_PG_PORT" >/dev/null 2>&1; }
pqp_pg_start() {  # start the application cluster with the deployment's own options (no TCP)
  pg_ctl -D "$PQP_PG_DATA" -w -t 60 -l "$PQP_LOGS/postgres.log" \
    -o "-c listen_addresses='' -c unix_socket_directories='$PQP_PG_SOCK' -p $PQP_PG_PORT" start >/dev/null
}
pqp_wait_pg_ready() {  # pqp_wait_pg_ready SECONDS
  local i=0
  while [ "$i" -lt $(( ${1:-30} * 2 )) ]; do pqp_pg_ready && return 0; sleep 0.5; i=$((i + 1)); done
  return 1
}

# Process identity (P10-FIX-01): the PID file stores "PID<TAB>START" where START is the
# process start time reported by `ps -o lstart=` (portable: macOS / BSD and Linux procps).
# A PID is treated as OUR server only while pid, start time AND command all still match, so a
# PID reused by another process is never signalled.
pqp_proc_start() {  # prints the start time of a live process (empty if gone)
  LC_ALL=C ps -o lstart= -p "$1" 2>/dev/null | sed 's/^ *//; s/ *$//'
}

pqp_identity_ok() {  # pqp_identity_ok PID START -> 0 only if it is still our server
  local pid="$1" start="$2" now
  case "$pid" in ''|*[!0-9]*) return 1;; esac
  [ -n "$start" ] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  now="$(pqp_proc_start "$pid")"
  [ -n "$now" ] && [ "$now" = "$start" ] || return 1
  ps -p "$pid" -o command= 2>/dev/null | grep -q "pqp.runtime.server"
}

pqp_record_api_pid() {  # pqp_record_api_pid PID - write the identity record (0600)
  local start; start="$(pqp_proc_start "$1")"
  [ -n "$start" ] || return 1
  (umask 077; printf '%s\t%s\n' "$1" "$start" >"$PQP_API_PID.tmp") && mv "$PQP_API_PID.tmp" "$PQP_API_PID"
}

pqp_read_api_pid() {  # prints "PID<TAB>START" from the PID file (fails on old / bad format)
  [ -f "$PQP_API_PID" ] || return 1
  local line; line="$(head -n 1 "$PQP_API_PID")"
  case "$line" in *"$(printf '\t')"*) printf '%s\n' "$line";; *) return 1;; esac
}

pqp_api_pid() {  # prints the PID if the PID file still identifies our running server
  local rec pid start
  rec="$(pqp_read_api_pid)" || return 1
  pid="${rec%%$(printf '\t')*}"; start="${rec#*$(printf '\t')}"
  pqp_identity_ok "$pid" "$start" || return 1
  echo "$pid"
}

# Single-instance lock for start / stop (P10-12 / WP10LR1-01). mkdir is atomic; the owner's
# "PID<TAB>START" identity is stored inside. A concurrent start / stop WAITS (up to
# PQP_LOCK_WAIT seconds) instead of racing; a lock whose owner process no longer exists (same
# pid + start time) is stale and is broken. The lock is released on every exit path (trap).
PQP_LOCK="$PQP_RUN/ops.lock"
pqp_unlock() {
  if [ "${PQP_LOCK_HELD:-0}" = 1 ]; then
    rm -f "$PQP_LOCK/owner"; rmdir "$PQP_LOCK" 2>/dev/null || true; PQP_LOCK_HELD=0
  fi
}
pqp_lock_owner_alive() {  # 0 if the recorded lock owner is still the same live process
  local rec pid start
  rec="$(head -n 1 "$PQP_LOCK/owner" 2>/dev/null)" || return 1
  pid="${rec%%$(printf '\t')*}"; start="${rec#*$(printf '\t')}"
  case "$pid" in ''|*[!0-9]*) return 1;; esac
  kill -0 "$pid" 2>/dev/null || return 1
  [ "$(pqp_proc_start "$pid")" = "$start" ]
}
pqp_lock() {
  local waited=0 limit="${PQP_LOCK_WAIT:-60}"
  while ! mkdir "$PQP_LOCK" 2>/dev/null; do
    if [ -d "$PQP_LOCK" ] && [ -f "$PQP_LOCK/owner" ] && ! pqp_lock_owner_alive; then
      pqp_warn "breaking a stale lock left by a process that no longer exists"
      rm -f "$PQP_LOCK/owner"; rmdir "$PQP_LOCK" 2>/dev/null || true
      continue
    fi
    if [ "$waited" -ge $((limit * 5)) ]; then
      pqp_fail "another pqp start/stop is still in progress after ${limit} s"
    fi
    sleep 0.2; waited=$((waited + 1))
  done
  PQP_LOCK_HELD=1
  trap pqp_unlock EXIT
  (umask 077; printf '%s\t%s\n' "$$" "$(pqp_proc_start "$$")" >"$PQP_LOCK/owner")
}

pqp_port_in_use() {
  if command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"$PQP_PORT" -sTCP:LISTEN >/dev/null 2>&1
  else
    (exec 3<>"/dev/tcp/$PQP_HOST/$PQP_PORT") >/dev/null 2>&1
  fi
}

pqp_compose() {  # "docker compose" plugin or the standalone docker-compose binary
  if docker compose version >/dev/null 2>&1; then docker compose "$@"; else docker-compose "$@"; fi
}

pqp_http_code() {  # prints the HTTP status of a local URL (000 when unreachable)
  curl -s -o /dev/null -w '%{http_code}' --max-time "${2:-3}" "$1" || true
}
