"""Apply / inspect the Phase 3D-P `ingest` schema (proposal ingest_0001) on the LOCAL application
database - same URL guard as pqp.ops.appdb (refuses pqp, pqp_test, template / postgres
databases and any non-local or re-targeted connection; needs the expected database name).

    PQP_API_APP_DATABASE_URL=... PQP_API_APP_DATABASE_NAME=... \\
        python -m pqp.ops.ingestdb status|init|downgrade [--yes-delete-ingest-data]

Nothing is applied implicitly: the server only USES the schema when PQP_INGESTION_MODE=persistent
and the revision is present."""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from types import ModuleType

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Engine, inspect, text

from pqp.ops.appdb import ENV_VAR, EXPECTED_ENV, MIGRATIONS, AppDbError, app_engine
from pqp.storage.ingest_models import INGEST_REVISION

PROPOSAL = MIGRATIONS / "ingest_0001" / "ingest_0001_ingestion_state.py"
DATA_TABLES = ("ingest.tasks", "ingest.runs", "ingest.provider_health_events",
               "ingest.provider_health_snapshots", "ingest.watchdog_events",
               "ingest.recovery_records", "ingest.news_articles")  # fmt: skip


def _proposal() -> ModuleType:
    spec = importlib.util.spec_from_file_location("pqp_ingest_0001", PROPOSAL)
    if spec is None or spec.loader is None:
        raise AppDbError(f"migration proposal not found: {PROPOSAL}")
    mod = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # never leave __pycache__ inside docs/migrations
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = previous
    if getattr(mod, "revision", None) != INGEST_REVISION:
        raise AppDbError("ingest proposal revision does not match the models")
    return mod


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as conn:
        if not inspect(conn).has_table("schema_version", schema="ingest"):
            return None
        row = conn.execute(text("SELECT revision FROM ingest.schema_version")).first()
        return str(row[0]) if row else None


def init(engine: Engine) -> bool:
    if current_revision(engine) == INGEST_REVISION:
        return False
    mod = _proposal()
    with engine.begin() as conn:  # transactional DDL: all or nothing
        with Operations.context(MigrationContext.configure(conn)):
            mod.upgrade()
        stamp = text("INSERT INTO ingest.schema_version (revision, applied_at) VALUES (:r, :t)")
        conn.execute(stamp, {"r": INGEST_REVISION, "t": datetime.now(UTC)})
    return True


def downgrade(engine: Engine) -> None:
    """Remove the schema - only while it holds no task, run, event, snapshot or article."""
    with engine.connect() as conn:
        for t in DATA_TABLES:
            if conn.execute(text(f"SELECT EXISTS (SELECT 1 FROM {t})")).scalar():
                raise AppDbError(f"downgrade refused: {t} contains data")
    mod = _proposal()
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        mod.downgrade()


def status(engine: Engine) -> dict[str, object]:
    rev = current_revision(engine)
    out: dict[str, object] = {"revision": rev}
    if rev is not None:
        with engine.connect() as conn:
            for t in DATA_TABLES:
                out[t] = int(conn.execute(text(f"SELECT count(*) FROM {t}")).scalar() or 0)
    return out


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m pqp.ops.ingestdb", description=__doc__)
    p.add_argument("command", choices=("init", "status", "downgrade"))
    p.add_argument("--yes-delete-ingest-data", action="store_true")
    args = p.parse_args(argv)
    url, expected = os.environ.get(ENV_VAR), os.environ.get(EXPECTED_ENV)
    if not url or not expected:
        print(f"{ENV_VAR} and {EXPECTED_ENV} must be set", file=sys.stderr)
        return 2
    try:
        engine = app_engine(url, expected_database=expected)
        if args.command == "init":
            print(f"applied {INGEST_REVISION}" if init(engine) else f"already at {INGEST_REVISION}")
        elif args.command == "status":
            for k, v in status(engine).items():
                print(f"{k}: {v}")
        else:
            if not args.yes_delete_ingest_data:
                print("refusing without --yes-delete-ingest-data", file=sys.stderr)
                return 2
            downgrade(engine)
            print(f"{INGEST_REVISION} removed")
    except AppDbError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
