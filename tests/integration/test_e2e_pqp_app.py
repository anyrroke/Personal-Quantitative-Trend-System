# ruff: noqa: E501 - long SQL literals
"""Phase 3B-R1.2.1 / F2-1: the real HistoryService running under a REAL runtime-role login.

The runtime role is a dedicated TEST role (zz_e2e_app, group zz_e2e_reviewer), created from
roles.sql / grants.sql rendered with those names by scripts/gen_migration_0004.py, so the
test can never collide with, alter or drop the production roles pqp_app / pqp_reviewer.

HistoryService opens several independent transactions per instrument, so this cannot run
inside one rolled-back transaction. Instead the test builds an isolated database:

  1. superuser (TEST_SUPERUSER_URL): CREATE DATABASE pqp_e2e_test OWNER pqp
  2. owner pqp (TEST_DATABASE_URL credentials): alembic upgrade head + 0004 upgrade.sql
  3. superuser: roles.sql rendered for zz_e2e_app / zz_e2e_reviewer, a random
     password for zz_e2e_app that only lives in memory, and a test-only AFTER STATEMENT audit
     trigger on md.bars recording the login and whether lock 7301000001 was held
  4. owner pqp: grants.sql rendered for the same names (identical privilege matrix)
  5. zz_e2e_app logs in over TCP (scram-sha-256) through the guarded app_engine()
  6. teardown: DROP DATABASE pqp_e2e_test, DROP ROLE zz_e2e_app, zz_e2e_reviewer

The run refuses to start if zz_e2e_app / zz_e2e_reviewer already exist on the cluster (it will
never touch roles it did not create). Market data comes from the scripted Yahoo fake.
"""

import asyncio
import importlib.util
import secrets
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

import psycopg
import pytest
from alembic import command
from psycopg import sql
from sqlalchemy import Engine, create_engine, make_url, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from pqp.calendar import get_calendar
from pqp.core.config import Settings, get_settings
from pqp.core.enums import (
    AssetType,
    Interval,
    PriceAdjustment,
    QualityStatus,
    VerificationStatus,
)
from pqp.core.models import InstrumentSpec, MappingSpec
from pqp.instruments import InstrumentRegistry
from pqp.market_data.history import store
from pqp.market_data.history.maintenance import (
    ExpectedCounts,
    MaintenanceError,
    adjusted_status_plan,
    apply_adjusted_statuses,
)
from pqp.market_data.history.service import HistoryService, Mode, Outcome
from pqp.market_data.providers.config import ProviderConfig, ProvidersConfig, RetryPolicy
from pqp.market_data.providers.registry import ProviderRegistry
from pqp.storage import (
    DatabaseRoleError,
    app_engine,
    create_db_engine,
    owner_engine,
    session_factory,
)
from pqp.storage.locks import MD_BARS_WRITE_LOCK, LockNotAcquiredError
from tests.fakes.yahoo import daily_frame
from tests.integration import history_fakes
from tests.integration.conftest import ROOT, alembic_config

pytestmark = pytest.mark.integration

E2E_DB = "pqp_e2e_test"
APP_ROLE = "zz_e2e_app"  # never a production role name (see test_test_roles_are_not_production)
REVIEWER_ROLE = "zz_e2e_reviewer"
PRODUCTION_ROLES = {"pqp", "pqp_app", "pqp_reviewer"}


def _generator() -> Any:
    spec = importlib.util.spec_from_file_location("gen0004", ROOT / "scripts/gen_migration_0004.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MIG = ROOT / "docs/migrations/0004"
START = datetime(2026, 10, 1, tzinfo=UTC)
FIRST = (date(2026, 10, 1), date(2026, 11, 6))  # 27 NYSE sessions
SECOND = (date(2026, 10, 1), date(2026, 11, 13))  # + 5 sessions (Nov 9-13)
CLOCK_FIRST = history_fakes.NOW  # 2026-11-07 17:00 UTC
CLOCK_SECOND = datetime(2026, 11, 14, 17, 0, tzinfo=UTC)
COUNTED = (
    "ref.instruments", "ref.symbol_mappings", "ref.registry_events", "ref.corporate_actions",
    "raw.payloads", "md.bars", "md.bar_revisions", "dq.events", "dq.quality_scores",
    "dq.provider_status", "dq.maintenance_runs", "dq.status_snapshot_rows",
    "public.zz_e2e_bars_write_audit",
)  # fmt: skip
AUDIT_TABLES = (
    "dq.reviews", "dq.rule_sets", "dq.admission_manifests", "dq.maintenance_runs",
    "dq.status_snapshot_rows", "dq.events", "dq.quality_scores", "dq.provider_status",
    "dq.cross_validations", "raw.payloads", "md.bar_revisions", "ref.registry_events",
)  # fmt: skip

AUDIT_SQL = """
CREATE TABLE public.zz_e2e_bars_write_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT clock_timestamp(),
    op text NOT NULL,
    login text NOT NULL,
    lock_held boolean NOT NULL
);
CREATE FUNCTION public.zz_e2e_audit_bars_write() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
    INSERT INTO public.zz_e2e_bars_write_audit (op, login, lock_held)
    VALUES (TG_OP, session_user, EXISTS (
        SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted AND pid = pg_backend_pid()
          AND classid = 1 AND objid = 3006032705 AND objsubid = 1));
    RETURN NULL;
END $$;
CREATE TRIGGER trg_zz_e2e_audit AFTER INSERT OR UPDATE OR DELETE ON md.bars
    FOR EACH STATEMENT EXECUTE FUNCTION public.zz_e2e_audit_bars_write();
GRANT SELECT ON public.zz_e2e_bars_write_audit TO pqp;
"""


@dataclass
class E2E:
    owner: Engine  # observer / setup only
    app: Engine  # runtime-role login (zz_e2e_app) through app_engine(): everything under test
    app_factory: sessionmaker[Session]
    app_url: str = ""
    ids: dict[str, int] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)


def _say(env: E2E, line: str) -> None:
    env.log.append(line)
    print(line)  # visible with -s; the phase report quotes it


def _script(env: E2E, window: tuple[date, date]) -> None:
    history_fakes.SCRIPT.set(
        "ZZSTK",
        daily_frame(
            *window,
            overrides={
                date(2026, 10, 15): {"Volume": 0.0},
                date(2026, 10, 20): {"Dividends": 0.25},
            },
        ),
    )
    history_fakes.SCRIPT.set("ZZETF", daily_frame(*window))


@pytest.fixture(scope="module")
def e2e() -> Iterator[E2E]:
    s = get_settings()
    if s.test_superuser_url is None or s.test_database_url is None:
        pytest.skip("TEST_SUPERUSER_URL and TEST_DATABASE_URL are required")
    su_url = make_url(s.test_superuser_url.get_secret_value())
    owner_url = make_url(s.test_database_url.get_secret_value()).set(database=E2E_DB)
    assert su_url.database and su_url.database.endswith("_test")
    assert owner_url.database == E2E_DB and E2E_DB.endswith("_test")
    admin = create_engine(su_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        taken = (
            c.execute(
                text("SELECT rolname FROM pg_roles WHERE rolname IN (:a, :r)"),
                {"a": APP_ROLE, "r": REVIEWER_ROLE},
            )
            .scalars()
            .all()
        )
        if taken:
            pytest.fail(f"roles {taken} already exist on the cluster; not touching them")
        c.execute(text(f"DROP DATABASE IF EXISTS {E2E_DB} WITH (FORCE)"))  # stale run only
        c.execute(text(f"CREATE DATABASE {E2E_DB} OWNER {owner_url.username}"))
    owner_url_s = owner_url.render_as_string(hide_password=False)
    gen = _generator()
    engines: list[Engine] = [admin]
    try:
        command.upgrade(alembic_config(owner_url_s), "head")
        owner = create_db_engine(owner_url_s)
        engines.append(owner)
        with owner.begin() as c, c.connection.dbapi_connection.cursor() as cur:  # type: ignore[union-attr]
            cur.execute((MIG / "upgrade.sql").read_text())
        su_e2e = create_engine(su_url.set(database=E2E_DB))
        engines.append(su_e2e)
        password = secrets.token_urlsafe(24)  # never printed, never stored
        with su_e2e.begin() as c, c.connection.dbapi_connection.cursor() as cur:  # type: ignore[union-attr]
            cur.execute(gen.roles_sql("pqp", APP_ROLE, REVIEWER_ROLE))
            cur.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(APP_ROLE), sql.Literal(password)
                )
            )
            cur.execute(AUDIT_SQL)
        with owner.begin() as c, c.connection.dbapi_connection.cursor() as cur:  # type: ignore[union-attr]
            cur.execute(gen.grants_sql("pqp", APP_ROLE, REVIEWER_ROLE))
        app_url = owner_url.set(username=APP_ROLE, password=password, host="127.0.0.1")
        # the guarded application path, exactly as production uses it (APP_ENV=prod)
        app = app_engine(
            url=app_url.render_as_string(hide_password=False),
            expected_role=APP_ROLE,
            settings=Settings(_env_file=None, app_env="prod"),  # type: ignore[call-arg]
        )
        e2e_app_url = app_url.render_as_string(hide_password=False)
        engines.append(app)
        env = E2E(owner=owner, app=app, app_factory=session_factory(app), app_url=e2e_app_url)
        with app.connect() as c:
            who = c.execute(
                text(
                    "SELECT session_user, current_user, r.rolsuper, r.rolcreaterole, r.rolbypassrls, "
                    "pg_has_role(session_user, 'pqp', 'MEMBER') AS owner_member, "
                    "pg_has_role(session_user, :rv, 'MEMBER') AS reviewer_member, "
                    "(SELECT tableowner FROM pg_tables WHERE schemaname = 'md' AND tablename = 'bars') AS bars_owner, "
                    "inet_server_addr() IS NOT NULL AS tcp FROM pg_roles r WHERE r.rolname = session_user"
                ),
                {"rv": REVIEWER_ROLE},
            ).one()
        assert (who.session_user, who.current_user) == (APP_ROLE, APP_ROLE)
        assert not (who.rolsuper or who.rolcreaterole or who.rolbypassrls)
        assert not who.owner_member and not who.reviewer_member and who.bars_owner == "pqp"
        assert who.tcp  # password login over TCP, not a peer/superuser socket
        _say(
            env,
            f"[setup] database {E2E_DB} owner=pqp; app login={who.session_user} superuser={who.rolsuper} member_of_owner={who.owner_member} md.bars owner={who.bars_owner} tcp={who.tcp}",
        )
        history_fakes.SCRIPT.responses.clear()
        history_fakes.SCRIPT.calls.clear()
        yield env
    finally:
        history_fakes.CLOCK["now"] = history_fakes.NOW
        for e in reversed(engines[1:]):
            e.dispose()
        with admin.connect() as c:
            c.execute(text(f"DROP DATABASE IF EXISTS {E2E_DB} WITH (FORCE)"))
            # only the dedicated test roles this fixture created (never production names)
            c.execute(text(f"DROP ROLE IF EXISTS {APP_ROLE}"))
            c.execute(text(f"DROP ROLE IF EXISTS {REVIEWER_ROLE}"))
            left = c.execute(
                text(
                    "SELECT (SELECT count(*) FROM pg_database WHERE datname = :d) + "
                    "(SELECT count(*) FROM pg_roles WHERE rolname IN (:a, :r))"
                ),
                {"d": E2E_DB, "a": APP_ROLE, "r": REVIEWER_ROLE},
            ).scalar_one()
        admin.dispose()
        assert left == 0, "e2e database or roles left behind"
        print(
            f"[teardown] dropped database {E2E_DB} and roles {APP_ROLE}, {REVIEWER_ROLE}; leftovers={left}"
        )


def counts(env: E2E) -> dict[str, int]:
    with env.owner.connect() as c:
        return {t: int(c.execute(text(f"SELECT count(*) FROM {t}")).scalar_one()) for t in COUNTED}


def delta(before: dict[str, int], after: dict[str, int]) -> dict[str, int]:
    return {t: after[t] - before[t] for t in before if after[t] != before[t]}


def show_counts(env: E2E, label: str, before: dict[str, int], after: dict[str, int]) -> None:
    _say(env, f"[{label}] table counts before -> after (delta)")
    for t in COUNTED:
        d = after[t] - before[t]
        _say(env, f"    {t:<36} {before[t]:>5} -> {after[t]:>5}  ({d:+d})")


def service(env: E2E, **kw: Any) -> HistoryService:
    cfg = ProviderConfig(
        code="yfinance",
        enabled=True,
        adapter="tests.integration.history_fakes:ScriptedYahoo",
        retry=RetryPolicy(max_attempts=1),
    )
    registry = ProviderRegistry(
        ProvidersConfig(providers={"yfinance": cfg}), Settings(_env_file=None)
    )  # type: ignore[call-arg]

    async def no_sleep(_: float) -> None:
        return None

    return HistoryService(
        env.app_factory, registry, clock=lambda: history_fakes.CLOCK["now"], sleep=no_sleep, **kw
    )


def run(env: E2E, mode: Mode, **kw: Any) -> Any:
    report = asyncio.run(
        service(env, **kw).run(
            [env.ids["ZZSTK"], env.ids["ZZETF"]], Interval.D1, mode=mode, start=START
        )
    )
    _say(
        env,
        f"[run {report.run_id}] mode={report.mode} started={report.started_at} finished={report.finished_at} summary={report.summary()}",
    )
    for r in report.results:
        _say(
            env,
            f"    {r.symbol:<6} {r.outcome:<8} source={r.source} window={r.window} received={r.received} inserted={r.inserted} updated={r.updated} unchanged={r.unchanged} actions={r.corporate_actions} missing={r.missing_bars} score={r.quality_score} issues={r.issues} errors={r.errors}",
        )
    return report


def audit_rows(env: E2E, after_id: int = 0) -> list[Any]:
    with env.owner.connect() as c:
        return list(
            c.execute(
                text(
                    "SELECT id, op, login, lock_held FROM public.zz_e2e_bars_write_audit WHERE id > :i ORDER BY id"
                ),
                {"i": after_id},
            )
        )


def max_audit_id(env: E2E) -> int:
    with env.owner.connect() as c:
        return int(
            c.execute(
                text("SELECT coalesce(max(id), 0) FROM public.zz_e2e_bars_write_audit")
            ).scalar_one()
        )


def bar_keys(env: E2E) -> list[tuple[Any, ...]]:
    with env.owner.connect() as c:
        return [tuple(r) for r in c.execute(text(
            "SELECT instrument_id, source, interval, adjustment, bar_start_ts FROM md.bars ORDER BY 1, 2, 3, 4, 5"
        ))]  # fmt: skip


# ---- A: complete ingestion as pqp_app ---------------------------------------------------------


def test_a_full_ingestion_as_pqp_app(e2e: E2E) -> None:
    before = counts(e2e)
    # registry writes (ref.instruments, mappings, registry_events) as pqp_app
    with e2e.app_factory() as s:
        reg = InstrumentRegistry(s, actor="e2e-pqp_app")
        for sym, at in (("ZZSTK", AssetType.STOCK), ("ZZETF", AssetType.ETF)):
            inst = reg.register(InstrumentSpec(canonical_symbol=sym, asset_type=at, currency="USD"))
            e2e.ids[sym] = inst.instrument_id
            reg.add_mapping(
                inst.instrument_id,
                MappingSpec(
                    source="yfinance",
                    vendor_symbol=sym,
                    verification_status=VerificationStatus.VERIFIED,
                ),
            )
        s.commit()
    history_fakes.CLOCK["now"] = CLOCK_FIRST
    _script(e2e, FIRST)
    report = run(e2e, Mode.FULL, lock_mode="wait", lock_timeout_s=30)
    after = counts(e2e)
    show_counts(e2e, "A", before, after)

    assert [r.outcome for r in report.results] == [Outcome.OK, Outcome.OK]
    assert (
        sum(r.inserted for r in report.results) == 108
    )  # 2 x 27 sessions x (SPLIT + SPLIT_DIVIDEND)
    d = delta(before, after)
    assert d["md.bars"] == 108 and d["raw.payloads"] >= 2
    assert (
        d["ref.instruments"] == 2
        and d["ref.symbol_mappings"] == 2
        and d["ref.registry_events"] >= 4
    )
    assert d["dq.quality_scores"] >= 2 and d["dq.events"] >= 1
    assert d.get("dq.maintenance_runs", 0) == 0
    with e2e.owner.connect() as c:
        tagged = c.execute(text(
            "SELECT (SELECT count(*) FROM dq.events WHERE details->>'rule_version' = 'bars-v2'), "
            "(SELECT count(*) FROM dq.quality_scores WHERE components->>'rule_version' = 'bars-v2'), "
            "(SELECT count(*) FROM md.bars WHERE raw_ref_id IS NULL), "
            "(SELECT count(*) FROM md.bars WHERE quality_status = 'UNCHECKED')"
        )).one()  # fmt: skip
        statuses = dict(
            c.execute(text("SELECT quality_status, count(*) FROM md.bars GROUP BY 1")).all()
        )
    _say(
        e2e,
        f"[A] events tagged bars-v2={tagged[0]} scores tagged bars-v2={tagged[1]} bars without raw lineage={tagged[2]} unchecked={tagged[3]} statuses={statuses}",
    )
    assert tagged[0] >= 1 and tagged[1] >= 2 and tagged[2] == 0 and tagged[3] == 0
    writes = audit_rows(e2e)
    _say(
        e2e,
        f"[A] md.bars write statements={len(writes)} ops={sorted({w.op for w in writes})} logins={sorted({w.login for w in writes})} all_lock_held={all(w.lock_held for w in writes)}",
    )
    assert writes and all(w.lock_held and w.login == APP_ROLE for w in writes)
    assert {w.op for w in writes} >= {"INSERT", "UPDATE"}


# ---- B: lock contention -> SKIPPED ---------------------------------------------------------------


def test_b_lock_contention_skips_cleanly(e2e: E2E) -> None:
    history_fakes.CLOCK["now"] = CLOCK_SECOND
    _script(e2e, SECOND)
    keys_before = bar_keys(e2e)
    audit_before = max_audit_id(e2e)
    before = counts(e2e)
    holder = e2e.app.connect()  # connection A: a separate pqp_app session holding the lock
    holder.begin()
    holder.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": MD_BARS_WRITE_LOCK})
    holder_pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
    try:
        with e2e.owner.connect() as c:
            lock = c.execute(text(
                "SELECT l.pid, a.usename FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid "
                "WHERE l.locktype = 'advisory' AND l.granted AND l.classid = 1 AND l.objid = 3006032705 AND l.objsubid = 1"
            )).one()  # fmt: skip
        _say(e2e, f"[B] lock 7301000001 held by pid={lock.pid} login={lock.usename} (connection A)")
        assert (lock.pid, lock.usename) == (holder_pid, APP_ROLE)
        report = run(e2e, Mode.INCREMENTAL, lock_mode="skip")  # connection(s) B: pqp_app
    except BaseException:
        holder.close()
        raise
    after = counts(e2e)
    show_counts(e2e, "B", before, after)
    assert [r.outcome for r in report.results] == [Outcome.SKIPPED, Outcome.SKIPPED]
    assert all(r.received == r.inserted == r.updated == r.unchanged == 0 for r in report.results)
    assert delta(before, after) == {"dq.events": 2}  # only the two skip records
    assert bar_keys(e2e) == keys_before and audit_rows(e2e, audit_before) == []
    with e2e.owner.connect() as c:
        skips = c.execute(text(
            "SELECT instrument_id, check_type, severity, details->>'lock_mode', (details->>'written')::boolean "
            "FROM dq.events WHERE details->>'kind' = 'skipped_write_lock' ORDER BY event_id"
        )).all()  # fmt: skip
    _say(e2e, f"[B] skip events: {[tuple(r) for r in skips]}")
    assert [tuple(r) for r in skips] == [
        (e2e.ids["ZZSTK"], "MISSING", "WARNING", "skip", False),
        (e2e.ids["ZZETF"], "MISSING", "WARNING", "skip", False),
    ]
    holder.rollback()  # C: release the lock
    holder.close()


# ---- C: retry back-fills the skipped window ---------------------------------------------------------


def test_c_retry_backfills_skipped_window(e2e: E2E) -> None:
    with e2e.owner.connect() as c:
        assert c.execute(text(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 1 AND objid = 3006032705"
        )).scalar_one() == 0  # fmt: skip
    audit_before = max_audit_id(e2e)
    before = counts(e2e)
    report = run(e2e, Mode.INCREMENTAL, lock_mode="skip")
    after = counts(e2e)
    show_counts(e2e, "C", before, after)
    assert [r.outcome for r in report.results] == [Outcome.OK, Outcome.OK]
    assert sum(r.inserted for r in report.results) == 20  # 2 x 5 new sessions x 2 bases
    assert delta(before, after)["md.bars"] == 20
    with e2e.owner.connect() as c:
        dupes = c.execute(text(
            "SELECT count(*) FROM (SELECT 1 FROM md.bars GROUP BY instrument_id, source, interval, adjustment, "
            "bar_start_ts HAVING count(*) > 1) d"
        )).scalar_one()  # fmt: skip
        stored = {
            (r.instrument_id, r.adjustment): {t.date() for t in r.ts}
            for r in c.execute(text(
                "SELECT instrument_id, adjustment, array_agg(bar_start_ts AT TIME ZONE 'America/New_York') AS ts "
                "FROM md.bars GROUP BY 1, 2"
            ))
        }  # fmt: skip
        new = c.execute(text(
            "SELECT quality_status, count(*) FROM md.bars WHERE bar_start_ts >= '2026-11-09' GROUP BY 1"
        )).all()  # fmt: skip
        new_scores = c.execute(text(
            "SELECT count(*) FROM dq.quality_scores WHERE components->>'rule_version' = 'bars-v2' AND window_end >= '2026-11-09'"
        )).scalar_one()  # fmt: skip
    expected = {s.session_date for s in get_calendar().sessions(*SECOND)}
    assert len(expected) == 32 and dupes == 0
    assert len(stored) == 4 and all(days == expected for days in stored.values())  # nothing lost
    assert QualityStatus.UNCHECKED.value not in dict(new) and new_scores >= 2  # quality ran
    writes = audit_rows(e2e, audit_before)
    _say(
        e2e,
        f"[C] duplicates={dupes} series={len(stored)} sessions/series={sorted(len(v) for v in stored.values())} expected={len(expected)} new-bar statuses={dict(new)} new bars-v2 scores={new_scores}",
    )
    _say(
        e2e,
        f"[C] md.bars write statements={len(writes)} logins={sorted({w.login for w in writes})} all_lock_held={all(w.lock_held for w in writes)}",
    )
    assert writes and all(w.lock_held and w.login == APP_ROLE for w in writes)


# ---- D: permission boundary for the real login -----------------------------------------------------


def attempt(env: E2E, statement: str, *, lock: bool = False) -> str:
    """Run one statement as pqp_app in its own transaction, always rolled back."""
    with env.app.connect() as c:
        tx = c.begin()
        try:
            if lock:
                c.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": MD_BARS_WRITE_LOCK})
            c.execute(text(statement))
            return "ALLOWED"
        except DBAPIError as exc:
            return str(getattr(exc.orig, "sqlstate", "?"))
        finally:
            tx.rollback()


def test_d_permission_boundary(e2e: E2E) -> None:
    results: list[tuple[str, str, str]] = []

    def expect(label: str, got: str, want: str) -> None:
        results.append((label, got, want))

    first_col = {
        "dq.reviews": "note", "dq.rule_sets": "description", "dq.admission_manifests": "run_ref",
        "dq.maintenance_runs": "reason", "dq.status_snapshot_rows": "quality_score",
        "dq.events": "message", "dq.quality_scores": "score", "dq.provider_status": "message",
        "dq.cross_validations": "passed", "raw.payloads": "endpoint", "md.bar_revisions": "revision",
        "ref.registry_events": "reason",
    }  # fmt: skip
    for t in AUDIT_TABLES:
        col = first_col[t]
        expect(f"UPDATE {t}", attempt(e2e, f"UPDATE {t} SET {col} = {col}"), "42501")
        expect(f"DELETE {t}", attempt(e2e, f"DELETE FROM {t}"), "42501")
        expect(f"TRUNCATE {t}", attempt(e2e, f"TRUNCATE {t}"), "42501")
    expect(
        "modify rule definition",
        attempt(e2e, "UPDATE dq.rule_sets SET definition = '{}' WHERE version = 'bars-v2'"),
        "42501",
    )
    expect(
        "add rule version",
        attempt(
            e2e,
            "INSERT INTO dq.rule_sets (version, kind, description, definition) VALUES ('bars-v9', 'bars', 'x', '{}')",
        ),
        "42501",
    )
    expect("forge CONFIRMED_REAL", attempt(e2e, (
        "INSERT INTO dq.reviews (instrument_id, source, interval, adjustment, bar_from, bar_to, decision, evidence) "
        f"VALUES ({e2e.ids['ZZSTK']}, 'yfinance', '1d', 'SPLIT', now(), now(), 'CONFIRMED_REAL', "
        "'{\"type\": \"REGULATORY_FILING\", \"reference\": \"0001682852-26-000123\"}')"
    )), "42501")  # fmt: skip
    expect(
        "modify historical quality score",
        attempt(e2e, "UPDATE dq.quality_scores SET score = 100"),
        "42501",
    )
    expect("forge maintenance audit row", attempt(e2e, (
        "INSERT INTO dq.maintenance_runs (run_id, operation, operator, reason, source, snapshot_rows, snapshot_sha256) "
        "VALUES (gen_random_uuid(), 'APPLY_ADJUSTED_STATUS', 'x', 'x', 'yfinance', 0, repeat('0', 64))"
    )), "42501")  # fmt: skip
    # bypassing the shared write lock: refused by the database itself (0004 guard trigger)
    expect(
        "UPDATE md.bars without lock",
        attempt(
            e2e, "UPDATE md.bars SET quality_status = 'VALID' WHERE quality_status = 'SUSPECT'"
        ),
        "55000",
    )
    expect("INSERT md.bars without lock", attempt(e2e, (
        "INSERT INTO md.bars (instrument_id, source, interval, adjustment, bar_start_ts, close, source_ts, received_at) "
        f"VALUES ({e2e.ids['ZZSTK']}, 'yfinance', '1d', 'SPLIT', '2030-01-02 14:30+00', 1, now(), now())"
    )), "55000")  # fmt: skip
    expect(
        "UPDATE md.bars with lock (control)",
        attempt(e2e, "UPDATE md.bars SET quality_score = quality_score WHERE false", lock=True),
        "ALLOWED",
    )
    holder = e2e.app.connect()
    holder.begin()
    holder.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": MD_BARS_WRITE_LOCK})
    expect(
        "UPDATE md.bars while ANOTHER session holds the lock",
        attempt(e2e, "UPDATE md.bars SET quality_score = quality_score"),
        "55000",
    )
    holder.rollback()
    holder.close()
    expect("DELETE md.bars", attempt(e2e, "DELETE FROM md.bars", lock=True), "42501")
    expect("TRUNCATE md.bars", attempt(e2e, "TRUNCATE md.bars", lock=True), "42501")
    # owner-only maintenance
    for stmt in (
        "ALTER TABLE md.bars DISABLE TRIGGER trg_05_require_write_lock",
        "ALTER TABLE md.bars DISABLE TRIGGER trg_20_set_updated_at",
        "ALTER TABLE dq.reviews DISABLE TRIGGER trg_10_validate_review",
        "DROP TRIGGER trg_05_require_write_lock ON md.bars",
        "CREATE TABLE md.zz_side (x int)",
    ):
        expect(stmt, attempt(e2e, stmt), "42501")

    # code-level guard: store writers refuse without the lock (before reaching the database)
    with e2e.app_factory() as s:
        row = s.execute(text("SELECT bar_start_ts FROM md.bars LIMIT 1")).scalar_one()
        try:
            store.set_bar_quality(
                s, (e2e.ids["ZZSTK"], "yfinance", Interval.D1, PriceAdjustment.SPLIT),
                {row: (QualityStatus.VALID, 100)},
            )  # fmt: skip
            got = "ALLOWED"
        except LockNotAcquiredError:
            got = "LockNotAcquiredError"
        s.rollback()
    expect("store.set_bar_quality without lock", got, "LockNotAcquiredError")

    # the guarded maintenance entry point, run as pqp_app with exactly matching counts
    with e2e.app_factory() as s:
        plan = adjusted_status_plan(s)
    exp = ExpectedCounts(
        total=plan.rows, valid=plan.planned.get("VALID", 0), suspect=plan.planned.get("SUSPECT", 0),
        invalid=plan.planned.get("INVALID", 0), unchecked=plan.planned.get("UNCHECKED", 0),
    )  # fmt: skip
    state_before = bar_keys(e2e), counts(e2e)
    try:
        apply_adjusted_statuses(e2e.app, exp, operator="e2e", reason="permission probe")
        got = "ALLOWED"
    except MaintenanceError as exc:
        got = "MaintenanceError" if "owner of md.bars" in str(exc) else f"other: {exc}"
    except DBAPIError as exc:
        got = str(getattr(exc.orig, "sqlstate", "?"))
    except psycopg.Error as exc:
        got = str(exc.sqlstate)
    expect("apply_adjusted_statuses as runtime role", got, "MaintenanceError")
    # the owner connection path refuses the runtime login outright
    try:
        with owner_engine(
            url=e2e.app_url, settings=Settings(_env_file=None, app_db_role=APP_ROLE)
        ).connect():  # type: ignore[call-arg]
            got = "ALLOWED"
    except DatabaseRoleError:
        got = "DatabaseRoleError"
    expect("owner_engine with the runtime login", got, "DatabaseRoleError")
    assert (bar_keys(e2e), counts(e2e)) == state_before  # nothing changed, no audit row

    _say(e2e, "[D] permission probes as the runtime role (got / expected):")
    for label, got, want in results:
        _say(e2e, f"    {'OK ' if got == want else 'BAD'} {label:<58} {got:<22} {want}")
    assert [r for r in results if r[1] != r[2]] == []
    _say(e2e, f"[D] {len(results)} probes, all as expected")


def test_test_roles_are_not_production() -> None:
    assert not {APP_ROLE, REVIEWER_ROLE} & PRODUCTION_ROLES
    assert APP_ROLE.startswith("zz_") and REVIEWER_ROLE.startswith("zz_")
    gen = _generator()
    assert gen.roles_sql("pqp", "pqp_app", "pqp_reviewer") == gen.ROLES  # same template
    rendered = gen.grants_sql("pqp", APP_ROLE, REVIEWER_ROLE)
    assert "pqp_app" not in rendered and "pqp_reviewer" not in rendered
    assert (
        rendered.replace(APP_ROLE, "pqp_app").replace(REVIEWER_ROLE, "pqp_reviewer") == gen.GRANTS
    )
