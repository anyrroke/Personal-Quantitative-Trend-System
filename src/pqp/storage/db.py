# ruff: noqa: E501 - catalog SQL kept readable
"""Engine and session factories.

Two connection paths, each verified on every new pooled connection:

- `app_engine()`     DATABASE_URL           daily application work; the login must be the
                                            least-privilege runtime role (APP_DB_ROLE).
- `owner_engine()`   MIGRATION_DATABASE_URL Alembic and approved maintenance only; the login
                                            must not be the runtime role.

`create_db_engine(url)` is the unguarded low-level builder (tests, audits with an explicit
URL); it has no default URL, so nothing reaches the database without choosing a path.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from pqp.core.config import Settings, get_settings
from pqp.core.errors import PQPError

APP_SCHEMAS = ("ref", "raw", "md", "fund", "macro", "dq", "curated")

# One row describing the login of the current connection. Catalog names are qualified so a
# temp object cannot shadow them.
ROLE_FACTS_SQL = """
SELECT session_user::text AS login, current_user::text AS acting, current_database()::text AS db,
       r.rolsuper, r.rolcreaterole, r.rolcreatedb, r.rolbypassrls, r.rolreplication,
       pg_catalog.pg_has_role(session_user, d.datdba, 'MEMBER') AS member_of_db_owner,
       EXISTS (SELECT 1 FROM pg_catalog.pg_namespace n
               WHERE n.nspname = ANY(%(schemas)s)
                 AND pg_catalog.pg_has_role(session_user, n.nspowner, 'MEMBER')) AS member_of_schema_owner,
       EXISTS (SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
               WHERE n.nspname = ANY(%(schemas)s)
                 AND pg_catalog.pg_has_role(session_user, c.relowner, 'MEMBER')) AS member_of_object_owner,
       (SELECT pg_catalog.pg_has_role(session_user, c.relowner, 'MEMBER')
          FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = 'md' AND c.relname = 'bars' AND c.relkind = 'r') AS owns_bars
FROM pg_catalog.pg_roles r, pg_catalog.pg_database d
WHERE r.rolname = session_user AND d.datname = current_database()
"""


class DatabaseRoleError(PQPError):
    """The connection's login is not allowed for this connection path."""


def database_url(settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    settings.require("PostgreSQL", "database_url")
    assert settings.database_url is not None
    return settings.database_url.get_secret_value()


def migration_database_url(settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    settings.require("PostgreSQL migrations / maintenance (owner)", "migration_database_url")
    assert settings.migration_database_url is not None
    return settings.migration_database_url.get_secret_value()


def create_db_engine(url: str, *, read_only: bool = False, **kwargs: Any) -> Engine:
    """Create an engine for an explicit URL (no guard). Every connection is pinned to UTC;
    `read_only=True` makes PostgreSQL itself reject any write (audits, dry runs)."""
    options = "-c timezone=UTC" + (" -c default_transaction_read_only=on" if read_only else "")
    return create_engine(
        url,
        pool_pre_ping=True,
        connect_args={"options": options},
        **kwargs,
    )


def role_facts(dbapi_connection: Any) -> dict[str, Any]:
    with dbapi_connection.cursor() as cur:
        cur.execute(ROLE_FACTS_SQL, {"schemas": list(APP_SCHEMAS)})
        cols = [d.name for d in cur.description]
        row = cur.fetchone()
    return dict(zip(cols, row, strict=True))


def app_role_problems(facts: dict[str, Any], expected_role: str, *, app_env: str) -> list[str]:
    """Why this login must not be used by the application ([] = acceptable)."""
    if facts["rolsuper"]:
        return [f"login {facts['login']!r} is a superuser"]
    problems = [
        what
        for what, bad in (
            ("is not the session login (SET ROLE in effect)", facts["acting"] != facts["login"]),
            ("has CREATEROLE", facts["rolcreaterole"]),
            ("has CREATEDB", facts["rolcreatedb"]),
            ("has BYPASSRLS", facts["rolbypassrls"]),
            ("has REPLICATION", facts["rolreplication"]),
            ("is (a member of) the database owner", facts["member_of_db_owner"]),
            ("is (a member of) a schema owner", facts["member_of_schema_owner"]),
            ("is (a member of) an object owner", facts["member_of_object_owner"]),
        )
        if bad
    ]
    if facts["login"] != expected_role:
        problems.append(f"is not the runtime role {expected_role!r}")
    if problems and app_env == "test" and str(facts["db"]).endswith("_test"):
        # Integration tests run the CLI as the test database owner; never outside *_test.
        return []
    return [f"login {facts['login']!r} {p}" for p in problems]


def owner_role_problems(facts: dict[str, Any], app_role: str) -> list[str]:
    problems = []
    if facts["login"] == app_role:
        problems.append(f"login {facts['login']!r} is the runtime role")
    if facts["owns_bars"] is False:  # None: md.bars does not exist yet (fresh database)
        problems.append(f"login {facts['login']!r} does not own md.bars")
    return problems


def _guard(engine: Engine, check: Any) -> Engine:
    @event.listens_for(engine, "connect")
    def _verify(dbapi_connection: Any, _record: Any) -> None:
        try:
            facts = role_facts(dbapi_connection)
        finally:
            dbapi_connection.rollback()
        if problems := check(facts):
            dbapi_connection.close()
            raise DatabaseRoleError("; ".join(problems))

    return engine


def app_engine(
    *,
    read_only: bool = False,
    url: str | None = None,
    expected_role: str | None = None,
    settings: Settings | None = None,
    **kwargs: Any,
) -> Engine:
    """Engine for daily application work (DATABASE_URL). Every new connection is refused
    unless its login is the least-privilege runtime role."""
    settings = settings or get_settings()
    role = expected_role or settings.app_db_role
    engine = create_db_engine(url or database_url(settings), read_only=read_only, **kwargs)
    return _guard(engine, lambda f: app_role_problems(f, role, app_env=settings.app_env))


def owner_engine(
    *, url: str | None = None, settings: Settings | None = None, **kwargs: Any
) -> Engine:
    """Engine for Alembic and approved maintenance (MIGRATION_DATABASE_URL); refuses the
    runtime role and, once md.bars exists, any login that does not own it."""
    settings = settings or get_settings()
    engine = create_db_engine(url or migration_database_url(settings), **kwargs)
    return _guard(engine, lambda f: owner_role_problems(f, settings.app_db_role))


def session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """Unit of work: commit on success, roll back on any error."""
    session = factory()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
