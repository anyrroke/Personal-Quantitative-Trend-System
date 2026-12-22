#!/usr/bin/env bash
# R10-5: ONE command to stop the terminal (API, then application PostgreSQL; data kept).
set -euo pipefail
[ -n "${PQP_HOME:-}" ] || { echo "refusing: set PQP_HOME explicitly" >&2; exit 2; }
exec "$(cd "$(dirname "$0")" && pwd)/pqp-stop.sh"
