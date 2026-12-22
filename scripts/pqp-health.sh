#!/usr/bin/env bash
# Health check (exit 0 = live AND ready). Distinguishes process liveness from dependency
# readiness; never prints configuration values.
source "$(dirname "$0")/lib/pqp-common.sh"
live="$(pqp_http_code "$PQP_URL/api/v1/health/live")"
ready="$(pqp_http_code "$PQP_URL/api/v1/health/ready")"
ui="$(pqp_http_code "$PQP_URL/")"
pqp_info "liveness  /api/v1/health/live : $live"
pqp_info "readiness /api/v1/health/ready: $ready"
pqp_info "web UI    /                   : $ui"
if pg_isready -h "$PQP_PG_SOCK" -p "$PQP_PG_PORT" >/dev/null 2>&1; then db=ok; else db=down; fi
pqp_info "application database          : $db"
if [ -f "$PQP_BACKUPS/status/last_failure.json" ]; then pqp_warn "backup failure recorded"; fi
[ "$live" = 200 ] && [ "$ready" = 200 ] && [ "$db" = ok ]
