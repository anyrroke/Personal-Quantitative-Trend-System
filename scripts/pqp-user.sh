#!/usr/bin/env bash
# User administration on the local application database:
#   ./scripts/pqp-user.sh create --username alice [--read-only] | disable | enable | list
source "$(dirname "$0")/lib/pqp-common.sh"
PQP_API_APP_DATABASE_URL="$(pqp_app_db_url)"; export PQP_API_APP_DATABASE_URL
exec "$PQP_REPO/.venv/bin/python" -m pqp.ops.users "$@"
