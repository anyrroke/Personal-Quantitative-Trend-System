#!/usr/bin/env bash
# R10-5: ONE command to run the Local Web Research Terminal and open it in Chrome.
#   PQP_HOME=/path ./scripts/pqp-up.sh            (settings: $PQP_HOME/pqp.env, see below)
# 1) refuses without an explicit PQP_HOME (never creates ~/.pqp-local on its own);
# 2) loads NON-SECRET runtime settings from $PQP_HOME/pqp.env if present, e.g.
#      PQP_DATA_SOURCES=yahoo,yahoo_news,kalshi,fred,treasury_fiscal,cftc_cot,ecb,bls
#      PQP_MARKET_STORE=sqlite          # persist 1d/1h/15m under $PQP_HOME/data (opt-in)
#    (API keys stay in the repository .env; pqp.env must not contain secrets);
# 3) rebuilds the web UI only when its sources are newer (no package install);
# 4) pqp-start.sh (idempotent, locked: a second start never launches a second API);
# 5) waits for readiness, prints versions, opens Chrome (macOS) or prints the URL.
set -euo pipefail
[ -n "${PQP_HOME:-}" ] || { echo "refusing: set PQP_HOME explicitly" >&2; exit 2; }
REPO="$(cd "$(dirname "$0")/.." && pwd)"
if [ -f "$PQP_HOME/pqp.env" ]; then
  if grep -Eiq '^[A-Z0-9_]*(KEY|SECRET|TOKEN|PASSWORD)[A-Z0-9_]*=.+' "$PQP_HOME/pqp.env"; then
    echo "refusing: $PQP_HOME/pqp.env contains a secret-like setting (keep keys in .env)" >&2; exit 2
  fi
  set -a; source "$PQP_HOME/pqp.env"; set +a
fi
[ "${PQP_INGESTION_MODE:-memory}" != "persistent" ] || {
  echo "refusing: PQP_INGESTION_MODE=persistent needs separate authorization" >&2; exit 2; }
dist="$REPO/web/dist/index.html"
if [ ! -f "$dist" ] || [ -n "$(find "$REPO/web/src" -newer "$dist" -type f | head -n 1)" ]; then
  [ -d "$REPO/web/node_modules" ] || { echo "web/node_modules missing (npm ci needs approval)" >&2; exit 1; }
  (cd "$REPO/web" && npm run build >/dev/null)
fi
"$REPO/scripts/pqp-start.sh"
source "$REPO/scripts/lib/pqp-common.sh"
url="http://$PQP_HOST:$PQP_PORT/"
"$REPO/scripts/pqp-version.sh" || true
if command -v open >/dev/null 2>&1 && [ -d "/Applications/Google Chrome.app" ] && [ -z "${PQP_NO_BROWSER:-}" ]; then
  open -a "Google Chrome" "$url"
fi
echo "Local Web Research Terminal: $url   (stop: PQP_HOME=$PQP_HOME ./scripts/pqp-down.sh)"
