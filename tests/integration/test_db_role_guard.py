"""Phase 3B-F2-1: the application connection path refuses owner / privileged logins and the
owner path refuses the runtime role, with REAL logins on the *_test database.

A dedicated test login (zz_f21_app_test) is created for this module with a random in-memory
password and dropped afterwards; the module refuses to run if it already exists. Production
role names (pqp, pqp_app, pqp_reviewer) are never created, altered or granted here.
"""

import secrets
import uuid
from collections.abc import Iterator

import pytest
from psycopg import sql
from sqlalchemy import Connection, Engine, create_engine, make_url, text
from typer.testing import CliRunner

from pqp.cli.main import app as cli
from pqp.core.config import Settings, get_settings
from pqp.market_data.history.maintenance import (
    ExpectedCounts,
    MaintenanceError,
    apply_adjusted_statuses,
    rollback_adjusted_statuses,
)
from pqp.storage import DatabaseRoleError, app_engine, owner_engine
from pqp.storage.db import app_role_problems, role_facts

pytestmark = pytest.mark.integration

LOGIN = "zz_f21_app_test"
PRODUCTION_ROLES = {"pqp", "pqp_app", "pqp_reviewer"}


def settings(**kw: object) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[call-arg, arg-type]


def session_user(engine: Engine) -> str:
    try:
        with engine.connect() as c:
            return str(c.execute(text("SELECT session_user")).scalar_one())
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def admin() -> Iterator[Engine]:
    s = get_settings()
    if s.test_superuser_url is None:
        pytest.skip("TEST_SUPERUSER_URL is required for real-login tests")
    url = make_url(s.test_superuser_url.get_secret_value())
    assert url.database and url.database.endswith("_test")
    eng = create_engine(url, isolation_level="AUTOCOMMIT")
    yield eng
    eng.dispose()


@pytest.fixture(scope="module")
def app_login(admin: Engine, test_db_url: str) -> Iterator[str]:
    """URL of a real, least-privilege login on the test database."""
    assert LOGIN not in PRODUCTION_ROLES and LOGIN.startswith("zz_")
    db = make_url(test_db_url).database
    with admin.connect() as c:
        if c.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": LOGIN}).first():
            pytest.fail(f"role {LOGIN} already exists; refusing to touch it")
        password = secrets.token_urlsafe(24)  # in memory only
        with c.connection.dbapi_connection.cursor() as cur:  # type: ignore[union-attr]
            cur.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}"
                ).format(sql.Identifier(LOGIN), sql.Literal(password))
            )
        c.exec_driver_sql(f"GRANT CONNECT ON DATABASE {db} TO {LOGIN}")
        c.exec_driver_sql(f"GRANT USAGE ON SCHEMA md TO {LOGIN}")
        c.exec_driver_sql(f"GRANT SELECT ON md.bars TO {LOGIN}")
    try:
        yield (
            make_url(test_db_url)
            .set(username=LOGIN, password=password, host="127.0.0.1")
            .render_as_string(hide_password=False)
        )
    finally:
        with admin.connect() as c:
            c.exec_driver_sql(f"REVOKE ALL ON md.bars FROM {LOGIN}")
            c.exec_driver_sql(f"REVOKE ALL ON SCHEMA md FROM {LOGIN}")
            c.exec_driver_sql(f"REVOKE CONNECT ON DATABASE {db} FROM {LOGIN}")
            c.exec_driver_sql(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = %(r)s",
                {"r": LOGIN},
            )
            c.exec_driver_sql(f"DROP ROLE {LOGIN}")
            assert not c.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": LOGIN}
            ).first()


# ---- application path ------------------------------------------------------------------------


def test_app_path_refuses_the_owner(test_db_url: str) -> None:
    for env in ("dev", "prod"):
        eng = app_engine(settings=settings(database_url=test_db_url, app_env=env))
        with pytest.raises(DatabaseRoleError) as err:
            session_user(eng)
        msg = str(err.value)
        assert "is not the runtime role 'pqp_app'" in msg and "database owner" in msg
        assert "object owner" in msg


def test_app_path_test_escape_hatch_only_on_test_database(test_db_url: str) -> None:
    eng = app_engine(settings=settings(database_url=test_db_url, app_env="test"))
    assert session_user(eng) == make_url(test_db_url).username  # owner, *_test, APP_ENV=test


def test_app_path_refuses_superuser_even_in_test_mode() -> None:
    s = get_settings()
    if s.test_superuser_url is None:
        pytest.skip("TEST_SUPERUSER_URL not set")
    url = s.test_superuser_url.get_secret_value()
    eng = app_engine(settings=settings(database_url=url, app_env="test"))
    with pytest.raises(DatabaseRoleError, match="is a superuser"):
        session_user(eng)


def test_app_path_accepts_the_least_privilege_login(app_login: str) -> None:
    eng = app_engine(url=app_login, expected_role=LOGIN, settings=settings(app_env="prod"))
    try:
        with eng.connect() as c:
            assert c.execute(text("SELECT session_user")).scalar_one() == LOGIN
            assert c.execute(text("SELECT count(*) FROM md.bars")).scalar_one() >= 0
            # every pooled connection is checked, not only the first one
            with eng.connect() as c2:
                assert c2.execute(text("SELECT session_user")).scalar_one() == LOGIN
    finally:
        eng.dispose()


def test_app_path_refuses_a_login_that_is_not_the_configured_runtime_role(app_login: str) -> None:
    eng = app_engine(url=app_login, settings=settings(app_env="prod"))  # expects pqp_app
    with pytest.raises(
        DatabaseRoleError, match=f"login '{LOGIN}' is not the runtime role 'pqp_app'"
    ):
        session_user(eng)


def test_membership_in_an_object_owner_is_refused(su: Connection) -> None:
    """Inside the always-rolled-back superuser transaction: a login that is a member of the
    role owning a business object is treated like the owner."""
    su.execute(text("CREATE ROLE zz_f21_objowner NOLOGIN"))
    su.execute(text("CREATE ROLE zz_f21_member NOLOGIN IN ROLE zz_f21_objowner"))
    su.execute(text("CREATE TABLE md.zz_f21_probe (x int)"))
    su.execute(text("ALTER TABLE md.zz_f21_probe OWNER TO zz_f21_objowner"))
    su.execute(text("SET SESSION AUTHORIZATION zz_f21_member"))
    facts = role_facts(su.connection.dbapi_connection)
    su.execute(text("RESET SESSION AUTHORIZATION"))
    assert facts["login"] == "zz_f21_member" and facts["member_of_object_owner"]
    problems = app_role_problems(facts, "zz_f21_member", app_env="prod")
    assert problems == ["login 'zz_f21_member' is (a member of) an object owner"]


def test_cli_refuses_to_run_as_owner(test_db_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", test_db_url)
    monkeypatch.setenv("APP_ENV", "dev")
    get_settings.cache_clear()
    try:
        result = CliRunner().invoke(cli, ["instruments", "list"])
    finally:
        get_settings.cache_clear()
    assert result.exit_code == 1  # refused before any query ran
    assert "is not the runtime role 'pqp_app'" in result.output
    assert "database owner" in result.output


# ---- owner path ------------------------------------------------------------------------------


def test_owner_path_accepts_the_owner(test_db_url: str) -> None:
    eng = owner_engine(url=test_db_url, settings=settings())
    assert session_user(eng) == make_url(test_db_url).username


def test_owner_path_refuses_the_runtime_login(app_login: str) -> None:
    eng = owner_engine(url=app_login, settings=settings(app_db_role=LOGIN))
    with pytest.raises(DatabaseRoleError, match="is the runtime role"):
        session_user(eng)
    eng = owner_engine(url=app_login, settings=settings())
    with pytest.raises(DatabaseRoleError, match=r"does not own md\.bars"):
        session_user(eng)


def test_maintenance_refuses_a_non_owner_connection(app_login: str) -> None:
    from pqp.storage import create_db_engine

    raw = create_db_engine(app_login)  # deliberately unguarded: the function itself checks
    try:
        with pytest.raises(MaintenanceError, match=r"owner of md\.bars"):
            apply_adjusted_statuses(raw, ExpectedCounts(0, 0, 0, 0, 0), operator="t", reason="t")
        with pytest.raises(MaintenanceError, match=r"owner of md\.bars"):
            rollback_adjusted_statuses(raw, uuid.uuid4(), operator="t", reason="t")
    finally:
        raw.dispose()
