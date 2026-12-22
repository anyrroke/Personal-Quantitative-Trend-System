"""READ-ONLY preflight for enabling persistent ingestion on the LOCAL application database
(Phase 3D-P on this Mac; 2026-12-13).

    uv run python scripts/preflight/ingestion_preflight.py          # default PQP_HOME
    PQP_HOME=<dir> uv run python scripts/preflight/ingestion_preflight.py

It never creates a directory, never starts PostgreSQL or the API, never applies a migration
(`python -m pqp.ops.ingestdb init` stays a separate, user-approved step) and never sets
PQP_INGESTION_MODE. Database access, when the cluster already runs, is a read-only transaction
(default_transaction_read_only=on). Output: one line per check; exit 0 = ready for the
approved init, 3 = not ready (reasons listed)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

HOME = Path(os.environ.get("PQP_HOME", str(Path.home() / ".pqp-local")))
APP_DB = os.environ.get("PQP_APP_DB", "pqp_local_app")
PG_USER = os.environ.get("PQP_PG_USER", "pqp_local")
SOCK = HOME / "run" / "pg"
if len(str(SOCK)) > 80:  # same rule as scripts/lib/pqp-common.sh (Unix socket path limit)
    _ck = subprocess.run(["cksum"], input=str(HOME), capture_output=True, text=True,
                         check=True).stdout.split()[0]  # fmt: skip
    SOCK = Path(f"/tmp/pqp-{os.getuid()}-{_ck}")
results: list[tuple[str, str, str]] = []


def check(name: str, state: str, detail: str = "") -> None:
    results.append((state, name, detail))
    print(f"[{state}] {name}" + (f" - {detail}" if detail else ""))


def main() -> int:
    from pqp.ops.appdb import AppDbError, check_app_db_name, validate_app_url
    from pqp.storage.ingest_models import INGEST_REVISION

    absent = ("does not exist: the local deployment was never started (pqp-start.sh creates "
              "it - needs your approval)")  # fmt: skip
    check("PQP_HOME", "OK" if HOME.is_dir() else "BLOCKED",
          f"{HOME} {'exists' if HOME.is_dir() else absent}")  # fmt: skip
    try:
        check_app_db_name(APP_DB)
        check("application database name rule", "OK", APP_DB)
    except AppDbError as exc:
        check("application database name rule", "BLOCKED", str(exc))
    url = f"postgresql+psycopg://{PG_USER}@/{APP_DB}?host={SOCK}"
    try:
        validate_app_url(url, expected_database=APP_DB)
        check("URL guard (local socket, not pqp / pqp_test)", "OK")
    except AppDbError as exc:
        check("URL guard", "BLOCKED", str(exc))
    data = HOME / "pg" / "data"
    check("application PostgreSQL cluster", "OK" if (data / "PG_VERSION").is_file() else "BLOCKED",
          str(data))  # fmt: skip
    ready = subprocess.run(["pg_isready", "-h", str(SOCK), "-p", "5432"], capture_output=True,
                           text=True, check=False) if SOCK.exists() else None  # fmt: skip
    running = ready is not None and ready.returncode == 0
    check("application PostgreSQL accepting connections", "OK" if running else "BLOCKED",
          "not running (preflight never starts it)" if not running else "")  # fmt: skip
    if running:
        from sqlalchemy import create_engine, text

        from pqp.ops.appdb import current_revision as app_rev
        from pqp.ops.ingestdb import DATA_TABLES
        from pqp.ops.ingestdb import current_revision as ingest_rev

        engine = create_engine(url, connect_args={
            "options": "-c default_transaction_read_only=on"})  # fmt: skip
        check("app schema (app_0001)", "OK" if app_rev(engine) else "BLOCKED",
              str(app_rev(engine)))  # fmt: skip
        rev = ingest_rev(engine)
        if rev == INGEST_REVISION:
            with engine.connect() as c:
                counts = {t: int(c.execute(text(f"SELECT count(*) FROM {t}")).scalar() or 0)
                          for t in DATA_TABLES}  # fmt: skip
            check("ingest schema", "INFO", f"already at {rev}; rows {counts}")
        elif rev is None:
            check("ingest schema", "OK", f"absent - `ingestdb init` would create {INGEST_REVISION}")
        else:
            check("ingest schema", "BLOCKED", f"unexpected revision {rev}")
    backups = HOME / "backups"
    has_backup = backups.is_dir() and any(backups.iterdir())
    check("backup of the application database before init", "OK" if has_backup else "BLOCKED",
          "no backup found (scripts/pqp-backup.sh; needs the age key)" if not has_backup else
          str(backups))  # fmt: skip
    free = shutil.disk_usage(Path.home()).free / 2**30
    check("free disk", "OK" if free > 5 else "BLOCKED", f"{free:.0f} GiB")
    mode = os.environ.get("PQP_INGESTION_MODE", "")
    check("PQP_INGESTION_MODE", "OK" if mode in ("", "memory") else "WARN",
          mode or "unset (memory) - set to 'persistent' only after the approved init")  # fmt: skip
    # the server must never apply the migration by itself
    hits = [str(p.relative_to(REPO)) for p in (REPO / "src" / "pqp").rglob("*.py")
            if re.search(r"ingestdb\.init\(|from pqp\.ops\.ingestdb import .*\binit\b",
                         p.read_text(encoding="utf-8"))]  # fmt: skip
    check("no implicit migration in the server code", "OK" if not hits else "BLOCKED",
          ", ".join(hits))  # fmt: skip
    blocked = [r for r in results if r[0] == "BLOCKED"]
    print(
        f"\n{len(results) - len(blocked)}/{len(results)} checks without a blocker; "
        f"{'READY for the approved init' if not blocked else 'NOT READY'}"
    )
    return 0 if not blocked else 3


if __name__ == "__main__":
    raise SystemExit(main())
