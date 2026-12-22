#!/usr/bin/env bash
# First local run of the Local Web Research Terminal (R9, 2026-12-19).
#   PQP_HOME=/path/to/a/new/dir ./scripts/pqp-first-run.sh --username <admin-name>
#
# 1) refuses to run without an explicit PQP_HOME (it never creates ~/.pqp-local on its own);
# 2) rebuilds the web UI when its sources are newer than the build (never installs packages);
# 3) starts the isolated deployment (./scripts/pqp-start.sh: own PostgreSQL cluster under
#    $PQP_HOME, 127.0.0.1 only - never the production database pqp, no migration of pqp);
# 4) creates the FIRST administrator only if no user exists yet; YOU type the password
#    (getpass, at least 12 characters; nothing is stored in code, logs or files);
# 5) prints the login URL.
# Data sources: PQP_DATA_SOURCES (e.g. yahoo,fred,treasury_fiscal,cftc_cot,ecb,bls). Ingestion
# stays in memory unless you set PQP_INGESTION_MODE=persistent yourself (not done here).
set -euo pipefail
if [ -z "${PQP_HOME:-}" ]; then
  echo "refusing: set PQP_HOME explicitly (e.g. PQP_HOME=\$HOME/pqp-first-run)" >&2; exit 2
fi
username=""
while [ $# -gt 0 ]; do
  case "$1" in
    --username) username="${2:-}"; shift 2;;
    *) echo "unknown argument: $1" >&2; exit 2;;
  esac
done
[ -n "$username" ] || { echo "--username <admin-name> is required" >&2; exit 2; }
if [ "${PQP_INGESTION_MODE:-memory}" = "persistent" ]; then
  echo "refusing: the first run never enables persistent ingestion" >&2; exit 2
fi
REPO="$(cd "$(dirname "$0")/.." && pwd)"
dist="$REPO/web/dist/index.html"
if [ ! -f "$dist" ] || [ -n "$(find "$REPO/web/src" -newer "$dist" -type f | head -n 1)" ]; then
  [ -d "$REPO/web/node_modules" ] || { echo "web/node_modules missing (npm ci needs approval)" >&2; exit 1; }
  echo "building the web UI (sources newer than the build)"
  (cd "$REPO/web" && npm run build >/dev/null)
fi
"$REPO/scripts/pqp-start.sh"
source "$REPO/scripts/lib/pqp-common.sh"
PQP_API_APP_DATABASE_URL="$(pqp_app_db_url)"; export PQP_API_APP_DATABASE_URL
set +e
"$REPO/.venv/bin/python" -m pqp.ops.users bootstrap-admin --username "$username" ${PQP_PASSWORD_STDIN:+--password-stdin}
rc=$?
set -e
case $rc in
  0) echo "first administrator '$username' created";;
  3) echo "users already exist: sign in with your existing account";;
  *) echo "administrator not created (rc=$rc)" >&2; exit $rc;;
esac
echo "Local Web Research Terminal: http://$PQP_HOST:$PQP_PORT/   (stop: ./scripts/pqp-stop.sh)"
