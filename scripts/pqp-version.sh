#!/usr/bin/env bash
# R10-5: application version, application-database revision (expected vs actual) and local
# market-store schema. Exit 0 when the database revision matches this code, 5 otherwise.
source "$(dirname "$0")/lib/pqp-common.sh"
PQP_API_APP_DATABASE_URL="$(pqp_app_db_url)"; export PQP_API_APP_DATABASE_URL
exec "$PQP_REPO/.venv/bin/python" - <<'PY'
import os, sqlite3, sys
from importlib.metadata import version
from pathlib import Path
from pqp.ops.appdb import APP_REVISION, app_engine, current_revision
v = version("pqp")
try:
    rev = current_revision(app_engine(os.environ["PQP_API_APP_DATABASE_URL"],
                                      expected_database=os.environ["PQP_API_APP_DATABASE_NAME"]))
except Exception as exc:  # never the URL
    rev = f"unreachable ({type(exc).__name__})"
store = Path(os.environ["PQP_HOME"]) / "data" / "market.sqlite"
schema = "absent"
if store.exists():
    with sqlite3.connect(store) as c:
        schema = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
print(f"[pqp] app {v} | app DB revision {rev} (code expects {APP_REVISION}) | local store schema {schema}")
sys.exit(0 if rev == APP_REVISION else 5)
PY
