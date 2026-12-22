"""WP10-3: persistent authentication and owner-scoped records on a throw-away PostgreSQL cluster
(never pqp / pqp_test). SYNTHETIC-TEST-DATA for the research repositories."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, text

from pqp.api.app import create_app
from pqp.api.config import ApiConfig
from pqp.auth.models import Permission
from pqp.auth.passwords import PasswordService
from pqp.auth.ratelimit import SlidingWindowRateLimiter
from pqp.auth.service import AuthError, AuthService, create_user
from pqp.core.errors import ConfigurationError
from pqp.ops.ephemeral_pg import EphemeralPostgres
from pqp.persistence import POSTGRESQL_PERSISTENT
from pqp.persistence.auth_store import PgAuthEventLog, PgSessionRepository, PgUserRepository
from pqp.runtime import build_persistent_container, build_runtime_container
from tests.unit.phase9.conftest import CSRF, PASSWORD, fast_passwords
from tests.unit.phase9.synthetic import DECISION_TIME, repositories
from tests.unit.phase9.test_api import BT

pytestmark = pytest.mark.ephemeral_pg
API = "/api/v1"
BASE = "https://testserver"


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


def pg_auth(engine: Engine, clock: Clock) -> AuthService:
    return AuthService(
        PgUserRepository(engine),
        PgSessionRepository(engine),
        PgAuthEventLog(engine),
        fast_passwords(),
        SlidingWindowRateLimiter(5),
        clock,
    )


def test_auth_flows_on_postgresql(engine: Engine) -> None:
    clock = Clock(datetime(2026, 12, 4, 9, tzinfo=UTC))
    auth = pg_auth(engine, clock)
    assert auth.store_kind == POSTGRESQL_PERSISTENT
    create_user(auth, "Alice", PASSWORD, frozenset(Permission))
    with pytest.raises(ValueError, match="already exists"):
        create_user(auth, " alice ", PASSWORD, frozenset(Permission))  # canonical username
    s1 = auth.login("ALICE", PASSWORD, "c")
    assert auth.authenticate(s1.access_token) is not None
    s2 = auth.refresh(s1.refresh_token, "c")  # rotation
    assert auth.authenticate(s2.access_token) is not None
    with pytest.raises(AuthError):
        auth.refresh(s1.refresh_token, "c")  # reuse of a rotated token ...
    assert auth.authenticate(s2.access_token) is None  # ... revokes the whole family
    s3 = auth.login("alice", PASSWORD, "c")
    clock.at += timedelta(hours=1)  # access tokens expire (10 min)
    assert auth.authenticate(s3.access_token) is None
    with pytest.raises(AuthError):
        auth.login("alice", "wrong password", "c")
    with engine.connect() as c:  # only digests are stored, never a token
        stored = {r[0] for r in c.execute(text("SELECT digest FROM auth.tokens"))}
        events = [r[0] for r in c.execute(text("SELECT kind FROM auth.events ORDER BY event_id"))]
    assert s3.access_token not in stored and s3.refresh_token not in stored
    assert all(len(d) == 64 for d in stored)
    assert events  # append-only audit trail is persisted


def _config(url: str, **kw: object) -> ApiConfig:
    hash_ = PasswordService().hash(PASSWORD)
    from sqlalchemy.engine import make_url

    name = make_url(url).database if "://" in url else None
    return ApiConfig(
        app_env="test",
        app_database_url=SecretStr(url),
        app_database_name=name,
        bootstrap_username="alice",
        bootstrap_password_hash=SecretStr(hash_),
        **kw,
    )


def _client(url: str, clock: Clock, **kw: object) -> TestClient:
    container = build_persistent_container(_config(url, **kw), repositories(), clock)
    return TestClient(create_app(container), base_url=BASE)


def _jar(c: TestClient) -> dict[str, str]:
    return {ck.name: ck.value for ck in c.cookies.jar if ck.value}


def _browser_cookies(c: TestClient, values: dict[str, str]) -> None:
    """Put cookies on a client exactly as the browser holds them (domain + path)."""
    c.cookies.clear()
    paths = {"pqp_access": "/", "pqp_refresh": "/api/v1/auth"}
    for name, value in values.items():
        c.cookies.set(name, value, domain="testserver.local", path=paths[name])


def _login(c: TestClient, username: str = "alice") -> None:
    r = c.post(f"{API}/auth/login", json={"username": username, "password": PASSWORD},
               headers=CSRF)  # fmt: skip
    assert r.status_code == 200, r.text


def test_sessions_and_records_survive_app_and_database_restarts(
    app_db: tuple[EphemeralPostgres, str], engine: Engine
) -> None:
    pg, url = app_db
    clock = Clock(DECISION_TIME)
    c1 = _client(url, clock)
    assert c1.get(f"{API}/health").json()["data"]["auth_store"] == POSTGRESQL_PERSISTENT
    _login(c1)
    rid = c1.post(f"{API}/reports", json={"kind": "risk", "subject": "portfolio"},
                  headers=CSRF).json()["data"]["id"]  # fmt: skip
    run_id = c1.post(f"{API}/backtests", json=BT, headers=CSRF).json()["data"]["run_id"]
    cookies = _jar(c1)
    old_refresh = cookies["pqp_refresh"]

    # 1) application restart: a brand-new process wiring on the same database
    c2 = _client(url, clock)
    _browser_cookies(c2, cookies)
    assert c2.get(f"{API}/auth/me").status_code == 200  # access token still valid
    assert c2.get(f"{API}/reports/{rid}").status_code == 200
    run = c2.get(f"{API}/backtests/{run_id}").json()
    assert run["data"]["run_id"] == run_id and run["data"]["equity"]
    assert c2.post(f"{API}/auth/refresh", headers=CSRF).status_code == 200  # rotation
    # 2) database restart
    pg.restart()
    rotated = _jar(c2)
    assert rotated["pqp_refresh"] != old_refresh
    c3 = _client(url, clock)
    _browser_cookies(c3, {"pqp_refresh": old_refresh})
    assert c3.post(f"{API}/auth/refresh", headers=CSRF).status_code == 401  # reuse detected
    _browser_cookies(c3, rotated)
    assert c3.get(f"{API}/auth/me").status_code == 401  # family revoked: stays revoked
    _login(c3)
    assert c3.get(f"{API}/reports/{rid}").status_code == 200  # records survived the restart
    with engine.connect() as c:
        kinds = {r[0] for r in c.execute(text("SELECT kind FROM auth.events"))}
    assert kinds  # audit trail persisted across both restarts


def test_owner_isolation_and_retention_on_postgresql(
    app_db: tuple[EphemeralPostgres, str], engine: Engine
) -> None:
    url = app_db[1]
    clock = Clock(DECISION_TIME)
    container = build_persistent_container(
        _config(url, retention_max_items_per_owner=2), repositories(), clock
    )
    create_user(container.auth, "bob", PASSWORD, frozenset(Permission))
    alice = TestClient(create_app(container), base_url=BASE)
    bob = TestClient(create_app(container), base_url=BASE)
    _login(alice)
    _login(bob, "bob")
    ids = []
    for _ in range(3):
        clock.at += timedelta(seconds=1)
        r = alice.post(f"{API}/reports", json={"kind": "risk", "subject": "portfolio"},
                       headers=CSRF)  # fmt: skip
        ids.append(r.json()["data"]["id"])
    bob_rep = bob.post(f"{API}/reports", json={"kind": "risk", "subject": "portfolio"},
                       headers=CSRF).json()["data"]["id"]  # fmt: skip
    assert bob.get(f"{API}/reports/{ids[0]}").status_code == 404
    assert alice.get(f"{API}/reports/{bob_rep}").status_code == 404
    assert {r["id"] for r in bob.get(f"{API}/reports").json()["data"]} == {bob_rep}
    purged = {p.owner_id: p.reports for p in container.services.maintenance.purge_all()}
    assert sorted(purged.values()) == [0, 1]  # alice: 3 -> 2 (newest kept); bob untouched
    remaining = {r["id"] for r in alice.get(f"{API}/reports").json()["data"]}
    assert remaining == set(ids[1:])
    assert bob.get(f"{API}/reports/{bob_rep}").status_code == 200


def test_stale_jobs_are_failed_on_startup_and_never_rerun(
    app_db: tuple[EphemeralPostgres, str], engine: Engine
) -> None:
    url = app_db[1]
    clock = Clock(DECISION_TIME)
    container = build_persistent_container(_config(url), repositories(), clock)
    uid = container.auth.users.get_by_username("alice").id  # type: ignore[union-attr]
    old = DECISION_TIME - timedelta(hours=3)
    with engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO app.jobs (id, owner_id, kind, params, state, created_at, started_at,"
                " idempotency_key) VALUES ('j-old', :u, 'watchlist-analysis', '{}', 'RUNNING',"
                " :t, :t, 'k1')"
            ),
            {"u": uid, "t": old},
        )
    restarted = build_persistent_container(_config(url), repositories(), clock)  # start-up
    job = restarted.services.repositories.jobs.get("j-old", uid)
    assert job is not None and job.state == "FAILED" and "stale after restart" in (job.error or "")


def test_runtime_refuses_unsafe_or_uninitialised_configurations(
    app_db: tuple[EphemeralPostgres, str],
) -> None:
    with pytest.raises(ConfigurationError, match="not initialised"):
        build_persistent_container(_config(app_db[1]))  # empty database: never auto-migrated
    with pytest.raises(ConfigurationError, match="refusing application database name"):
        build_persistent_container(_config("postgresql+psycopg://u@localhost/pqp"))
    with pytest.raises(ConfigurationError, match="requires PQP_API_APP_DATABASE_URL"):
        build_runtime_container(ApiConfig(app_env="prod"))


def test_disabled_user_cannot_log_in_and_sessions_are_revoked(
    app_db: tuple[EphemeralPostgres, str],
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from pqp.ops import users as users_cli
    from pqp.ops.appdb import ENV_VAR

    url = app_db[1]
    clock = Clock(DECISION_TIME)
    c = _client(url, clock)
    _login(c)
    assert c.get(f"{API}/auth/me").status_code == 200
    monkeypatch.setenv(ENV_VAR, url)
    from sqlalchemy.engine import make_url

    from pqp.ops.appdb import EXPECTED_ENV

    assert users_cli.main(["disable", "--username", "ALICE"]) == 2  # expected name required
    monkeypatch.setenv(EXPECTED_ENV, str(make_url(url).database))
    assert users_cli.main(["disable", "--username", "ALICE"]) == 0  # canonical name
    assert c.get(f"{API}/auth/me").status_code == 401  # existing session revoked
    r = c.post(f"{API}/auth/login", json={"username": "alice", "password": PASSWORD},
               headers=CSRF)  # fmt: skip
    assert r.status_code == 401
    assert users_cli.main(["enable", "--username", "alice"]) == 0
    _login(c)
    assert users_cli.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "alice" in out and "active" in out and url not in out


USER_SQL = (
    "INSERT INTO auth.users (user_id, username, username_canonical, password_hash, permissions,"
    " created_at) VALUES ('u1', 'a', 'a', 'h', '{}', now())"
)
JOB_SQL = (
    "INSERT INTO app.jobs (id, owner_id, kind, params, state, created_at, idempotency_key)"
    " VALUES (:i, 'u1', 'k', '{}', :s, :t, :i)"
)


def test_retention_never_removes_active_jobs_on_postgresql(engine: Engine) -> None:
    from pqp.persistence.records import PgJobRepository

    with engine.begin() as c:
        c.execute(text(USER_SQL))
        for i, state in enumerate(("RUNNING", "QUEUED", "SUCCEEDED", "FAILED")):
            old = DECISION_TIME - timedelta(days=400)
            c.execute(text(JOB_SQL), {"i": f"j{i}", "s": state, "t": old})
    repo = PgJobRepository(engine)
    assert repo.purge("u1", DECISION_TIME, keep_latest=1) == 2  # only the two finished ones
    assert {j.state for j in repo.list("u1")} == {"RUNNING", "QUEUED"}


def test_atomic_claim_runs_a_job_once(engine: Engine) -> None:
    from pqp.persistence.records import PgJobRepository

    with engine.begin() as c:
        c.execute(text(USER_SQL))
        c.execute(text(JOB_SQL), {"i": "j", "s": "QUEUED", "t": DECISION_TIME})
    repo = PgJobRepository(engine)
    assert repo.claim("j", DECISION_TIME) is True
    assert repo.claim("j", DECISION_TIME) is False  # a second worker never runs it again


def test_recent_orphan_job_is_failed_at_startup_and_does_not_block(
    app_db: tuple[EphemeralPostgres, str], engine: Engine
) -> None:
    """Independent review P1-1: a job RUNNING when the process died (even 5 minutes ago) is
    FAILED at the next start, and the same request can be submitted again."""
    url = app_db[1]
    clock = Clock(DECISION_TIME)
    container = build_persistent_container(_config(url), repositories(), clock)
    uid = container.auth.users.get_by_username("alice").id  # type: ignore[union-attr]
    from pqp.services.scheduler import idempotency_key

    key = idempotency_key(uid, "watchlist-analysis", {"watchlist_id": "core"})
    with engine.begin() as c:
        c.execute(text("INSERT INTO app.jobs (id, owner_id, kind, params, state, created_at,"
                       " started_at, idempotency_key) VALUES ('orphan', :u, 'watchlist-analysis',"
                       " '{\"watchlist_id\": \"core\"}', 'RUNNING', :t, :t, :k)"),
                  {"u": uid, "t": DECISION_TIME - timedelta(minutes=5), "k": key})  # fmt: skip
    restarted = build_persistent_container(_config(url), repositories(), clock)
    orphan = restarted.services.repositories.jobs.get("orphan", uid)
    assert orphan is not None and orphan.state == "FAILED"
    res = restarted.services.jobs.watchlist_analysis("core", uid)
    assert res.value is not None and res.value["id"] != "orphan"


def test_tool_mode_never_fails_running_jobs(
    app_db: tuple[EphemeralPostgres, str], engine: Engine
) -> None:
    url = app_db[1]
    container = build_persistent_container(_config(url), repositories(), Clock(DECISION_TIME))
    uid = container.auth.users.get_by_username("alice").id  # type: ignore[union-attr]
    started = DECISION_TIME - timedelta(minutes=1)  # before the clock: startup WOULD fail it
    with engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO app.jobs (id, owner_id, kind, params, state, created_at, started_at)"
                " VALUES ('live', :u, 'k', '{}', 'RUNNING', :t, :t)"
            ),
            {"u": uid, "t": started},
        )
    build_persistent_container(_config(url), repositories(), Clock(DECISION_TIME), startup=False)
    job = container.services.repositories.jobs.get("live", uid)
    assert job is not None and job.state == "RUNNING"
