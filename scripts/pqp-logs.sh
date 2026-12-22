#!/usr/bin/env bash
# Show logs: ./scripts/pqp-logs.sh [api|stdout|postgres|web-build] [-n LINES] [-f]
source "$(dirname "$0")/lib/pqp-common.sh"
which="${1:-api}"; shift || true
case "$which" in
  api) file="$PQP_LOGS/api.log";; stdout) file="$PQP_LOGS/api.stdout.log";;
  postgres) file="$PQP_LOGS/postgres.log";; web-build) file="$PQP_LOGS/web-build.log";;
  *) pqp_fail "unknown log '$which' (api|stdout|postgres|web-build)";;
esac
[ -f "$file" ] || pqp_fail "no log yet: $file"
lines=100; follow=""
while [ $# -gt 0 ]; do
  case "$1" in -n) lines="$2"; shift 2;; -f) follow="-f"; shift;; *) pqp_fail "unknown option $1";; esac
done
exec tail -n "$lines" $follow "$file"
