"""WP10-3: the app_0001 PROPOSAL on a throw-away PostgreSQL cluster - upgrade / downgrade /
upgrade, schema == models, append-only and immutability triggers, URL guards."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from pqp.ops import appdb
from pqp.ops.ephemeral_pg import EphemeralPostgres
from pqp.storage.app_models import APP_REVISION, APP_SCHEMAS, app_metadata

pytestmark = pytest.mark.ephemeral_pg


def _diff(engine: Engine) -> list[object]:
    with engine.connect() as conn:
        ctx = MigrationContext.configure(
            conn,
            opts={
                "include_schemas": True,
                "include_name": lambda name, type_, parent: (
                    type_ != "schema" or name in APP_SCHEMAS
                ),
            },
        )
        return [d for d in compare_metadata(ctx, app_metadata)]


def test_upgrade_downgrade_upgrade_and_schema_matches_models(
    app_db: tuple[EphemeralPostgres, str],
) -> None:
    e = appdb.app_engine(app_db[1])
    assert appdb.current_revision(e) is None
    assert appdb.init(e) is True and appdb.current_revision(e) == APP_REVISION
    assert appdb.init(e) is False  # idempotent
    assert _diff(e) == []  # the embedded SQL creates exactly the modelled schema
    appdb.downgrade(e)
    assert appdb.current_revision(e) is None
    with e.connect() as c:
        left = c.execute(
            text("SELECT count(*) FROM pg_namespace WHERE nspname IN ('auth', 'app')")
        ).scalar()
    assert left == 0
    assert appdb.init(e) is True and _diff(e) == []
    e.dispose()


def test_audit_log_is_append_only_and_reports_immutable(engine: Engine) -> None:
    with engine.begin() as c:
        c.execute(text("INSERT INTO auth.events (ts, kind) VALUES (now(), 'login_ok')"))
        c.execute(
            text(
                "INSERT INTO auth.users (user_id, username, username_canonical, password_hash,"
                " permissions, created_at) VALUES ('u1', 'a', 'a', 'h', '{}', now())"
            )
        )
        c.execute(
            text(
                "INSERT INTO app.reports (id, owner_id, kind, subject, created_at, status, trust,"
                " fingerprint, flags, content) VALUES ('r1', 'u1', 'risk', 'p', now(), 'OK',"
                " 'VERIFIED', 'f', '{}', '{}')"
            )
        )
    for sql in (
        "UPDATE auth.events SET kind = 'x'",
        "DELETE FROM auth.events",
        "TRUNCATE auth.events",
        "UPDATE app.reports SET status = 'OK'",
        "TRUNCATE app.reports",
    ):
        with pytest.raises(DBAPIError, match="append-only"), engine.begin() as c:
            c.execute(text(sql))
    with engine.begin() as c:  # retention may DELETE a report
        assert c.execute(text("DELETE FROM app.reports WHERE id = 'r1'")).rowcount == 1


def test_downgrade_is_refused_while_data_exists(engine: Engine) -> None:
    with engine.begin() as c:
        c.execute(text("INSERT INTO auth.events (ts, kind) VALUES (now(), 'x')"))
    with pytest.raises(appdb.AppDbError, match=r"auth\.events contains data"):
        appdb.downgrade(engine)
    assert appdb.current_revision(engine) == APP_REVISION


def test_one_active_job_per_idempotency_key_is_enforced_by_the_database(engine: Engine) -> None:
    ins = (
        "INSERT INTO auth.users (user_id, username, username_canonical, password_hash,"
        " permissions, created_at) VALUES ('u1', 'a', 'a', 'h', '{}', now())"
    )
    job = (
        "INSERT INTO app.jobs (id, owner_id, kind, params, state, created_at, idempotency_key)"
        " VALUES (:id, 'u1', 'k', '{}', :state, now(), 'key')"
    )
    with engine.begin() as c:
        c.execute(text(ins))
        c.execute(text(job), {"id": "j1", "state": "SUCCEEDED"})
        c.execute(text(job), {"id": "j2", "state": "RUNNING"})  # finished one does not block
    with pytest.raises(DBAPIError), engine.begin() as c:
        c.execute(text(job), {"id": "j3", "state": "QUEUED"})  # second ACTIVE: refused


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg://u@localhost/pqp",
        "postgresql+psycopg://u@localhost/pqp_test",
        "postgresql+psycopg://u@db.example.com/appdb",
        "sqlite:///app.db",
        "not a url",
        # P0-1 (independent review 2026-12-04): query parameters that re-target the connection
        "postgresql+psycopg://u@localhost/appdb?dbname=pqp",
        "postgresql+psycopg://u@localhost/appdb?dbname=victim",
        "postgresql+psycopg://u@localhost/appdb?host=evil.example.com",
        "postgresql+psycopg://u@localhost/appdb?hostaddr=203.0.113.9",
        "postgresql+psycopg://u@/appdb?host=/tmp,evil.example.com",
        "postgresql+psycopg://u@/appdb?host=/tmp&host=/var/run",
        "postgresql+psycopg://u@localhost/appdb?service=prod",
        "postgresql+psycopg://u@localhost/appdb?options=-csearch_path%3Dx",
        "postgresql+psycopg://u@localhost/appdb?passfile=/etc/x",
        "postgresql+psycopg://u@localhost/appdb?port=5432,5433",
    ],
)
def test_url_guard_refuses_production_shared_remote_and_non_postgres(url: str) -> None:
    with pytest.raises(appdb.AppDbError) as err:
        appdb.validate_app_url(url)
    assert url not in str(err.value)  # never echoes the URL


def test_cli_never_prints_the_url_and_needs_confirmation(
    app_db: tuple[EphemeralPostgres, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(appdb.ENV_VAR, app_db[1])
    from sqlalchemy.engine import make_url

    monkeypatch.setenv(appdb.EXPECTED_ENV, str(make_url(app_db[1]).database))
    assert appdb.main(["init"]) == 0
    assert appdb.main(["status"]) == 0
    assert appdb.main(["downgrade"]) == 2  # refused without the explicit flag
    out = capsys.readouterr()
    assert app_db[1] not in out.out + out.err and "revision: app_0001" in out.out
    monkeypatch.delenv(appdb.ENV_VAR)
    assert appdb.main(["status"]) == 2


def test_url_guard_accepts_the_supported_local_forms() -> None:
    for url in (
        "postgresql+psycopg://u@/pqp_appdb?host=/tmp/pqp-sock",
        "postgresql+psycopg://u:pw@localhost:5433/pqp_appdb",
        "postgresql+psycopg://u:pw@127.0.0.1/pqp_appdb?connect_timeout=5&sslmode=disable",
    ):
        appdb.validate_app_url(url)
    appdb.validate_app_url("postgresql+psycopg://u:pw@db:5432/pqp_appdb", allow_container=True)
    with pytest.raises(appdb.AppDbError):
        appdb.validate_app_url("postgresql+psycopg://u:pw@db:5432/pqp_appdb")  # only with the flag


def test_effective_database_is_the_validated_one(app_db: tuple[EphemeralPostgres, str]) -> None:
    """The connection really lands on the named database (no driver-level re-targeting)."""
    from sqlalchemy.engine import make_url

    _, url = app_db
    e = appdb.app_engine(url)
    with e.connect() as c:
        assert c.execute(text("SELECT current_database()")).scalar() == make_url(url).database
    e.dispose()


def test_loading_the_proposal_leaves_no_bytecode_in_docs(
    app_db: tuple[EphemeralPostgres, str],
) -> None:
    e = appdb.app_engine(app_db[1])
    appdb.init(e)
    e.dispose()
    assert not (appdb.PROPOSAL.parent / "__pycache__").exists()


@pytest.mark.parametrize(
    "name",
    ["postgres", "template0", "template1", "pqp", "pqp_test", "pqp_reports_test", "appdb",
     "PQP_APP", "pqp_", "pqp-app", "pqp_app;drop", "x" * 10],
)  # fmt: skip
def test_p10_fix_02_database_name_rule(name: str) -> None:
    with pytest.raises(appdb.AppDbError):
        appdb.check_app_db_name(name)
    with pytest.raises(appdb.AppDbError):
        appdb.validate_app_url(f"postgresql+psycopg://u@localhost/{name}")


def test_p10_fix_02_url_must_name_the_expected_database() -> None:
    url = "postgresql+psycopg://u@localhost/pqp_local_app"
    appdb.validate_app_url(url, expected_database="pqp_local_app")
    with pytest.raises(appdb.AppDbError, match="configured database"):
        appdb.validate_app_url(url, expected_database="pqp_other_app")
    with pytest.raises(appdb.AppDbError):  # the expected name itself must follow the rule
        appdb.validate_app_url("postgresql+psycopg://u@localhost/pqp_x", expected_database="pqp")


@pytest.mark.parametrize("name", ["postgres", "pqp", "pqp_test", "my_app", "pqp_x_test", "pqp_A"])
def test_p10_fix_02_scripts_refuse_bad_app_database_names(name: str, tmp_path: Path) -> None:
    import subprocess

    root = Path(__file__).resolve().parents[2]
    out = subprocess.run(
        ["/bin/bash", "-c", f'source "{root}/scripts/lib/pqp-common.sh"; echo OK'],
        env={"HOME": str(tmp_path), "PQP_HOME": str(tmp_path / "h"), "PQP_APP_DB": name,
             "PATH": "/usr/bin:/bin"},
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert out.returncode == 2 and "OK" not in out.stdout and "refusing PQP_APP_DB" in out.stderr


def test_p10_fix_02_scripts_derive_the_expected_name_from_pqp_app_db(tmp_path: Path) -> None:
    import subprocess

    root = Path(__file__).resolve().parents[2]
    common = root / "scripts" / "lib" / "pqp-common.sh"
    script = f'source "{common}"; echo "$PQP_API_APP_DATABASE_NAME"; pqp_app_db_url'
    out = subprocess.run(["/bin/bash", "-c", script],
                         env={"HOME": str(tmp_path), "PQP_HOME": str(tmp_path / "h"),
                              "PQP_APP_DB": "pqp_my_app", "PATH": "/usr/bin:/bin"},
                         capture_output=True, text=True, check=True)  # fmt: skip
    name, url = out.stdout.split()
    assert name == "pqp_my_app" and "/pqp_my_app?" in url


@pytest.mark.parametrize(
    "query", ["user=postgres", "port=5433", "password=x", "require_auth=none", "sslkey=/x"]
)
def test_url_guard_refuses_role_port_and_auth_overrides(query: str) -> None:
    """FIX-06 / P10-11: these keys are NOT caught by the re-targeting checks alone (verified by
    the surviving whitelist mutant) - the query whitelist must refuse them."""
    url = f"postgresql+psycopg://u@/pqp_appdb?host=/tmp/s&{query}"
    with pytest.raises(appdb.AppDbError) as err:
        appdb.validate_app_url(url)
    assert url not in str(err.value)


@pytest.mark.parametrize("query", ["user=postgres", "port=5433"])
def test_effective_role_and_port_check_is_independent_of_the_whitelist(
    query: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Second layer on its own (whitelist disabled): ?user= / ?port= overrides are refused."""
    monkeypatch.setattr(appdb, "ALLOWED_QUERY_KEYS", appdb.ALLOWED_QUERY_KEYS | {"user", "port"})
    with pytest.raises(appdb.AppDbError, match="login role or port"):
        appdb.validate_app_url(f"postgresql+psycopg://u@localhost:5432/pqp_appdb?{query}")
