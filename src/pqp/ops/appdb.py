"""Local application database tooling (WP10-3): validate the URL, apply / inspect / roll back the
`app_0001` PROPOSAL on the ISOLATED application database only.

    uv run python -m pqp.ops.appdb init     # reads the URL from PQP_API_APP_DATABASE_URL
    uv run python -m pqp.ops.appdb status
    uv run python -m pqp.ops.appdb downgrade --yes-delete-app-data   (empty database only)

The URL is never printed. Databases `pqp` / `pqp_test` and non-local hosts are refused.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from types import ModuleType

from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.engine import make_url

from pqp.storage.app_models import APP_REVISION, APP_SCHEMAS

ENV_VAR = "PQP_API_APP_DATABASE_URL"
FORBIDDEN_DATABASES = frozenset({"pqp", "pqp_test", "postgres", "template0", "template1"})
# P10-FIX-02: an application database name must follow this rule AND equal the explicitly
# configured expected name (PQP_API_APP_DATABASE_NAME) wherever the application connects.
APP_DB_NAME_RE = re.compile(r"^pqp_[a-z0-9_]{1,40}$")
EXPECTED_ENV = "PQP_API_APP_DATABASE_NAME"


def check_app_db_name(name: str | None) -> str:
    """Return the name if it is an allowed application database name, else raise."""
    if (
        not name
        or name in FORBIDDEN_DATABASES
        or name.endswith("_test")
        or not APP_DB_NAME_RE.fullmatch(name)
    ):
        raise AppDbError(f"refusing application database name {name!r} (rule: pqp_[a-z0-9_]+)")
    return name


LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
# Where the migration PROPOSALS live: the repository's docs/migrations by default; set
# PQP_MIGRATIONS_DIR when the package is installed elsewhere (e.g. the Docker image).
MIGRATIONS = Path(
    os.environ.get("PQP_MIGRATIONS_DIR")
    or Path(__file__).resolve().parents[3] / "docs" / "migrations"
)
PROPOSAL = MIGRATIONS / "app_0001" / "app_0001_auth_and_app_records.py"


class AppDbError(RuntimeError):
    pass


CONTAINER_HOSTS = frozenset({"db"})  # the Compose service name of the application database


# Query keys libpq / psycopg would otherwise use to re-target the connection (dbname, hostaddr,
# service, options, passfile, port lists ...) are refused: only these are allowed.
ALLOWED_QUERY_KEYS = frozenset({"host", "connect_timeout", "application_name", "sslmode"})


def _local_host(host: str, allow_container: bool) -> bool:
    if host.startswith("/"):  # one absolute Unix socket directory
        return "," not in host
    return host in LOCAL_HOSTS or (allow_container and host in CONTAINER_HOSTS)


def validate_app_url(
    url: str,
    allow_remote: bool = False,
    allow_container: bool = False,
    expected_database: str | None = None,
) -> None:
    """Refuse the production / shared test databases and (by default) any non-local host.

    Checks the EFFECTIVE connection parameters the driver will use (P0-1, 2026-12-04): URL query
    keys such as ?dbname= / ?host= / ?hostaddr= / ?service= cannot re-target the connection."""
    try:
        u = make_url(url)
    except Exception as exc:  # never echo the URL (it may contain a password)
        raise AppDbError("application database URL is not a valid SQLAlchemy URL") from exc
    if not u.drivername.startswith("postgresql"):
        raise AppDbError("application database must be PostgreSQL")
    bad_keys = sorted(set(u.query) - ALLOWED_QUERY_KEYS)
    if bad_keys:
        raise AppDbError(f"application database URL: query parameter(s) not allowed: {bad_keys}")
    socket = u.query.get("host")
    if isinstance(socket, tuple) or (socket is not None and not str(socket).startswith("/")):
        raise AppDbError("application database URL: ?host= must be ONE absolute socket directory")
    check_app_db_name(u.database)
    if expected_database is not None and u.database != check_app_db_name(expected_database):
        raise AppDbError("application database URL does not name the configured database")
    try:
        from sqlalchemy.dialects.postgresql.psycopg import PGDialect_psycopg

        effective = PGDialect_psycopg().create_connect_args(u)[1]  # type: ignore[no-untyped-call]
    except Exception as exc:
        raise AppDbError("application database URL cannot be interpreted") from exc
    if effective.get("dbname") != u.database or effective.get("dbname") in FORBIDDEN_DATABASES:
        raise AppDbError("application database URL re-targets the database name: refused")
    if {"hostaddr", "service", "options", "passfile"} & set(effective):
        raise AppDbError("application database URL re-targets the connection: refused")
    if effective.get("user") != u.username or (
        "port" in effective and str(effective["port"]) != str(u.port)
    ):  # e.g. ?user=postgres / ?port= would override the URL authority (FIX-06 / P10-11)
        raise AppDbError("application database URL re-targets the login role or port: refused")
    host = str(effective.get("host") or "")
    if not allow_remote and host and not _local_host(host, allow_container):
        raise AppDbError("application database host must be local (localhost / Unix socket)")


def _json_dumps(value: object) -> str:
    """JSONB serializer: dates / datetimes as ISO strings; NaN / Infinity refused."""

    def default(o: object) -> object:
        if isinstance(o, datetime | date):
            return o.isoformat()
        if isinstance(o, tuple | frozenset | set):
            return list(o)
        raise TypeError(f"not JSON serialisable: {type(o).__name__}")

    return json.dumps(value, default=default, allow_nan=False, separators=(",", ":"))


def app_engine(
    url: str,
    allow_remote: bool = False,
    allow_container: bool = False,
    expected_database: str | None = None,
) -> Engine:
    validate_app_url(url, allow_remote, allow_container, expected_database)
    return create_engine(url, pool_pre_ping=True, json_serializer=_json_dumps)


def _proposal() -> ModuleType:
    spec = importlib.util.spec_from_file_location("pqp_app_0001", PROPOSAL)
    if spec is None or spec.loader is None:
        raise AppDbError(f"migration proposal not found: {PROPOSAL}")
    mod = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # never leave __pycache__ inside docs/migrations
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = previous
    if getattr(mod, "revision", None) != APP_REVISION:
        raise AppDbError("migration proposal revision does not match the models")
    return mod


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as conn:
        if not inspect(conn).has_table("schema_version", schema="app"):
            return None
        row = conn.execute(text("SELECT revision FROM app.schema_version")).first()
        return str(row[0]) if row else None


def init(engine: Engine) -> bool:
    """Apply app_0001 once (transactional DDL); False if it was already applied."""
    if current_revision(engine) == APP_REVISION:
        return False
    mod = _proposal()
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()
        conn.execute(
            text("INSERT INTO app.schema_version (revision, applied_at) VALUES (:r, :t)"),
            {"r": APP_REVISION, "t": datetime.now(UTC)},
        )
    return True


def downgrade(engine: Engine) -> None:
    """Remove the schemas - only while they hold no user, audit event, report, job or run."""
    with engine.connect() as conn:
        for t in ("auth.users", "auth.events", "app.reports", "app.jobs", "app.backtest_runs"):
            if conn.execute(text(f"SELECT EXISTS (SELECT 1 FROM {t})")).scalar():
                raise AppDbError(f"downgrade refused: {t} contains data")
    mod = _proposal()
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.downgrade()


def status(engine: Engine) -> dict[str, object]:
    rev = current_revision(engine)
    out: dict[str, object] = {"revision": rev, "schemas": list(APP_SCHEMAS)}
    if rev is not None:
        with engine.connect() as conn:
            for t in ("auth.users", "auth.session_families", "auth.events", "app.reports",
                      "app.jobs", "app.backtest_runs"):  # fmt: skip
                out[t] = int(conn.execute(text(f"SELECT count(*) FROM {t}")).scalar() or 0)
    return out


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m pqp.ops.appdb", description=__doc__)
    p.add_argument("command", choices=("init", "status", "downgrade"))
    p.add_argument("--yes-delete-app-data", action="store_true")
    args = p.parse_args(argv)
    url = os.environ.get(ENV_VAR)
    if not url:
        print(f"{ENV_VAR} is not set", file=sys.stderr)
        return 2
    expected = os.environ.get(EXPECTED_ENV)
    if not expected:
        print(f"{EXPECTED_ENV} is not set (expected application database name)", file=sys.stderr)
        return 2
    try:
        engine = app_engine(url, expected_database=expected)
        if args.command == "init":
            print("applied app_0001" if init(engine) else "already at app_0001")
        elif args.command == "status":
            for k, v in status(engine).items():
                print(f"{k}: {v}")
        else:
            if not args.yes_delete_app_data:
                print("refusing without --yes-delete-app-data", file=sys.stderr)
                return 2
            downgrade(engine)
            print("app_0001 removed")
    except AppDbError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
