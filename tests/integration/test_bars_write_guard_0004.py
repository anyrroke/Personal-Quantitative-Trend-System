# ruff: noqa: E501 - long SQL literals
"""Database-level md.bars write-lock guard of migration 0004 (PROPOSAL), on the *_test DB.

Each test starts from a freshly migrated test database with the 0004 proposal SQL
committed (TEST database only) and is restored to the real head (0003) afterwards. The
guard applies to every role, so the owner role `pqp` is used here; the same behaviour
under a real `pqp_app` login is covered by test_e2e_pqp_app.py.
"""

import re
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from pqp.storage import create_db_engine
from pqp.storage.locks import MD_BARS_WRITE_LOCK
from tests.integration.conftest import ROOT, alembic_config, reset_database

pytestmark = pytest.mark.integration

UPGRADE = (ROOT / "docs/migrations/0004/upgrade.sql").read_text()
T0 = datetime(2026, 10, 1, 13, 30, tzinfo=UTC)
LOCK = "SELECT pg_advisory_xact_lock(7301000001)"
INSERT = (
    "INSERT INTO md.bars (instrument_id, source, interval, adjustment, bar_start_ts, close, source_ts, received_at) "
    "SELECT instrument_id, 'yfinance', '1d', 'SPLIT', '2026-10-02 13:30+00', 101, now(), now() FROM ref.instruments"
)
UPDATE = "UPDATE md.bars SET quality_status = 'VALID', quality_score = 99"
DELETE = "DELETE FROM md.bars WHERE bar_start_ts = '2026-10-02 13:30+00'"


@pytest.fixture
def engine(test_db_url: str) -> Iterator[Engine]:
    eng = create_db_engine(test_db_url)
    reset_database(eng)
    command.upgrade(alembic_config(test_db_url), "head")
    with eng.begin() as c, c.connection.dbapi_connection.cursor() as cur:  # type: ignore[union-attr]
        cur.execute(UPGRADE)
    with eng.begin() as c:
        c.execute(
            text(
                "INSERT INTO ref.instruments (canonical_symbol, market, asset_type, currency, value_unit, is_tradable, "
                "has_financial_statements) VALUES ('ZZGRD', 'US', 'STOCK', 'USD', 'PRICE', true, true)"
            )
        )
        c.execute(text(LOCK))
        c.execute(
            text(
                "INSERT INTO md.bars (instrument_id, source, interval, adjustment, bar_start_ts, close, source_ts, received_at) "
                "SELECT instrument_id, 'yfinance', '1d', 'SPLIT', :t, 100, :t, :t FROM ref.instruments"
            ),
            {"t": T0},
        )
    yield eng
    eng.dispose()
    reset_database(eng)
    command.upgrade(alembic_config(test_db_url), "head")


def state(engine: Engine) -> list[tuple[Any, ...]]:
    with engine.connect() as c:
        return [
            tuple(r)
            for r in c.execute(
                text(
                    "SELECT bar_start_ts, close, quality_status, quality_score FROM md.bars ORDER BY 1"
                )
            )
        ]


def sqlstate(conn: Connection, statement: str) -> str:
    """Run `statement` in a savepoint of conn's open transaction; 'OK' or its SQLSTATE."""
    sp = conn.begin_nested()
    try:
        conn.execute(text(statement))
    except DBAPIError as exc:
        sp.rollback()
        return str(getattr(exc.orig, "sqlstate", "?"))
    sp.commit()
    return "OK"


def held_by_anyone(engine: Engine) -> int:
    with engine.connect() as c:
        return int(
            c.execute(
                text(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 1 "
                    "AND objid = 3006032705 AND objsubid = 1"
                )
            ).scalar_one()
        )


# ---- no lock anywhere ------------------------------------------------------------------------


@pytest.mark.parametrize("statement", [
    INSERT,
    UPDATE,
    "UPDATE md.bars SET quality_score = quality_score WHERE false",  # zero rows: still refused
    "DELETE FROM md.bars",
    "TRUNCATE md.bars",
    INSERT.replace("'2026-10-02 13:30+00'", "'2026-10-01 13:30+00'")
    + " ON CONFLICT (instrument_id, source, interval, adjustment, bar_start_ts) DO UPDATE SET close = 1",
    "MERGE INTO md.bars b USING (SELECT 1) s ON true WHEN MATCHED THEN UPDATE SET close = 2",
])  # fmt: skip
def test_no_lock_held_by_anyone_refuses_every_write(engine: Engine, statement: str) -> None:
    before = state(engine)
    assert held_by_anyone(engine) == 0
    with engine.connect() as c, c.begin():
        assert sqlstate(c, statement) == "55000"
    assert state(engine) == before


def test_copy_without_lock_is_refused(engine: Engine) -> None:
    import psycopg

    with engine.connect() as c, c.begin():
        raw = c.connection.dbapi_connection
        sp = c.begin_nested()
        with (
            pytest.raises(psycopg.Error, match="requires the shared write lock"),
            raw.cursor() as cur,  # type: ignore[union-attr]
            cur.copy(
                "COPY md.bars (instrument_id, source, interval, adjustment, bar_start_ts, close, source_ts, received_at) FROM STDIN"
            ) as cp,
        ):
            cp.write_row(
                (1, "yfinance", "1d", "SPLIT", "2026-10-05 13:30+00", 1, "2026-10-05", "2026-10-05")
            )
        sp.rollback()


# ---- A holds the lock, B does not --------------------------------------------------------------


def test_lock_of_another_session_does_not_count(engine: Engine) -> None:
    before = state(engine)
    with engine.connect() as a, engine.connect() as b:
        a.begin()
        a.execute(text(LOCK))
        b.begin()
        for statement in (INSERT, UPDATE, DELETE):
            t0 = time.monotonic()
            assert sqlstate(b, statement) == "55000", statement
            assert time.monotonic() - t0 < 1.0  # refused immediately, B does not queue
        b.rollback()
        a.rollback()
    assert state(engine) == before


def test_lock_holder_can_insert_update_delete(engine: Engine) -> None:
    with engine.connect() as a:
        a.begin()
        a.execute(text(LOCK))
        assert sqlstate(a, INSERT) == "OK"
        assert sqlstate(a, UPDATE) == "OK"
        assert (
            a.execute(text("SELECT count(*) FROM md.bars WHERE quality_score = 99")).scalar_one()
            == 2
        )
        assert sqlstate(a, DELETE) == "OK"
        a.commit()
    assert state(engine) == [(T0, 100, "VALID", 99)]


def test_holder_writes_while_other_session_is_refused_concurrently(engine: Engine) -> None:
    """A writes under the lock in one thread while B (no lock) attempts writes in another."""
    results: dict[str, list[str]] = {"a": [], "b": []}
    a_ready, b_done = threading.Event(), threading.Event()

    def holder() -> None:
        with engine.connect() as a, a.begin():
            a.execute(text(LOCK))
            a_ready.set()
            results["a"].append(sqlstate(a, INSERT))
            b_done.wait(10)
            results["a"].append(sqlstate(a, UPDATE))

    def other() -> None:
        a_ready.wait(10)
        with engine.connect() as b, b.begin():
            results["b"] += [sqlstate(b, s) for s in (INSERT, UPDATE, DELETE)]
        b_done.set()

    threads = [threading.Thread(target=holder), threading.Thread(target=other)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert results == {"a": ["OK", "OK"], "b": ["55000", "55000", "55000"]}
    assert len(state(engine)) == 2  # A committed its insert


# ---- release at transaction end -----------------------------------------------------------------


@pytest.mark.parametrize("end", ["commit", "rollback"])
def test_lock_released_at_transaction_end(engine: Engine, end: str) -> None:
    with engine.connect() as c:
        c.begin()
        c.execute(text(LOCK))
        assert sqlstate(c, UPDATE) == "OK"
        assert held_by_anyone(engine) == 1
        getattr(c, end)()
        assert held_by_anyone(engine) == 0  # transaction-level lock is gone
        c.begin()  # same connection / backend, new transaction, no lock
        assert sqlstate(c, UPDATE) == "55000"
        assert sqlstate(c, INSERT) == "55000"
        assert sqlstate(c, DELETE) == "55000"
        c.rollback()
    expected = "VALID" if end == "commit" else "UNCHECKED"
    assert [r[2] for r in state(engine)] == [expected]


# ---- spoofing and lock flavours ---------------------------------------------------------------


def test_temp_view_spoofing_pg_locks_is_refused(engine: Engine) -> None:
    """Regression for the R1.2.1 review finding: an unqualified pg_locks used to resolve to a
    caller's TEMP VIEW (pg_temp precedes pg_catalog for relations)."""
    with engine.connect() as c, c.begin():
        c.execute(
            text(
                "CREATE TEMP VIEW pg_locks AS SELECT 'advisory'::text AS locktype, true AS granted, "
                "pg_backend_pid() AS pid, 1::oid AS classid, 3006032705::oid AS objid, 1::int2 AS objsubid"
            )
        )
        assert c.execute(text("SELECT count(*) FROM pg_locks")).scalar_one() == 1  # spoof active
        c.execute(text("SET LOCAL search_path = pg_temp, public"))
        assert sqlstate(c, UPDATE) == "55000"
        assert sqlstate(c, INSERT) == "55000"


@pytest.mark.parametrize("lock", [
    "SELECT pg_advisory_xact_lock(7301000002)",  # another key
    "SELECT pg_advisory_xact_lock(1, -1288934591)",  # two-int key, same classid/objid, objsubid 2
    "SELECT pg_advisory_xact_lock_shared(7301000001)",  # right key, SHARED mode
])  # fmt: skip
def test_other_keys_and_shared_mode_do_not_count(engine: Engine, lock: str) -> None:
    with engine.connect() as c, c.begin():
        c.execute(text(lock))
        assert sqlstate(c, UPDATE) == "55000"


def test_two_shared_holders_cannot_both_write(engine: Engine) -> None:
    """Regression for the R1.2.1 review finding: without the mode check, two sessions each
    holding pg_advisory_xact_lock_shared(7301000001) would both pass the guard."""
    with engine.connect() as a, engine.connect() as b:
        a.begin()
        b.begin()
        a.execute(text("SELECT pg_advisory_xact_lock_shared(7301000001)"))
        b.execute(text("SELECT pg_advisory_xact_lock_shared(7301000001)"))  # granted concurrently
        assert (sqlstate(a, UPDATE), sqlstate(b, UPDATE)) == ("55000", "55000")
        a.rollback()
        b.rollback()


def test_session_level_lock_semantics(engine: Engine) -> None:
    """pg_locks does not distinguish session- from transaction-level advisory locks, so a
    session-level lock on the key also satisfies the guard. Mutual exclusion still holds:
    while it is held no other session can take the write lock."""
    with engine.connect() as a, engine.connect() as b:
        a.execute(text("SELECT pg_advisory_lock(7301000001)"))
        a.commit()  # session lock survives the transaction
        b.begin()
        assert b.execute(text("SELECT pg_try_advisory_xact_lock(7301000001)")).scalar_one() is False
        b.rollback()
        a.begin()
        assert sqlstate(a, UPDATE) == "OK"
        a.rollback()
        a.execute(text("SELECT pg_advisory_unlock(7301000001)"))
        a.commit()
        a.begin()
        assert sqlstate(a, UPDATE) == "55000"
        a.rollback()


# ---- catalog evidence -------------------------------------------------------------------------


def test_catalog_trigger_and_function_definition(engine: Engine) -> None:
    with engine.connect() as c:
        trg = c.execute(
            text(
                "SELECT t.tgname, t.tgrelid::regclass::text AS rel, t.tgenabled, t.tgtype, t.tgisinternal, "
                "t.tgfoid::regprocedure::text AS func, pg_get_triggerdef(t.oid) AS triggerdef "
                "FROM pg_trigger t WHERE t.tgname = 'trg_05_require_write_lock'"
            )
        ).one()
        fn = c.execute(
            text(
                "SELECT p.oid::regprocedure::text AS sig, pg_get_userbyid(p.proowner) AS owner, p.prosecdef, "
                "p.proconfig, p.provolatile, l.lanname, p.prorettype::regtype::text AS rettype, p.prosrc, "
                "p.proacl::text AS acl, "
                "has_function_privilege('pqp', p.oid, 'EXECUTE') AS owner_exec, "
                "EXISTS (SELECT 1 FROM aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a "
                "        WHERE a.grantee = 0) AS public_exec "
                "FROM pg_proc p JOIN pg_language l ON l.oid = p.prolang "
                "WHERE p.oid = 'md.pqp_require_bars_write_lock()'::regprocedure"
            )
        ).one()
        others = c.execute(
            text(
                "SELECT p.oid::regprocedure::text, p.prosecdef, p.proconfig FROM pg_proc p "
                "JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE p.oid IN ('dq.pqp_validate_review()'::regprocedure, 'dq.pqp_rule_set_immutable()'::regprocedure, "
                "'md.pqp_require_bars_write_lock()'::regprocedure) ORDER BY 1"
            )
        ).all()
        bars_triggers = c.execute(
            text(
                "SELECT tgname, tgenabled, tgtype FROM pg_trigger WHERE tgrelid = 'md.bars'::regclass "
                "AND NOT tgisinternal ORDER BY tgname"
            )
        ).all()
    print("\n[pg_trigger]", dict(trg._mapping))
    print("[pg_proc]", {k: v for k, v in dict(fn._mapping).items() if k != "prosrc"})
    print("[pg_proc.prosrc]", fn.prosrc)
    print("[0004 functions]", [tuple(r) for r in others])
    print("[md.bars triggers]", [tuple(r) for r in bars_triggers])

    assert (trg.tgname, trg.rel, trg.tgenabled, trg.tgisinternal) == (
        "trg_05_require_write_lock", "md.bars", "O", False,
    )  # fmt: skip
    # tgtype bits: ROW=1 (unset -> statement), BEFORE=2, INSERT=4, DELETE=8, UPDATE=16, TRUNCATE=32
    assert trg.tgtype == 2 | 4 | 8 | 16 | 32
    assert trg.func == "md.pqp_require_bars_write_lock()"
    assert trg.triggerdef == (
        "CREATE TRIGGER trg_05_require_write_lock BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE "
        "ON md.bars FOR EACH STATEMENT EXECUTE FUNCTION md.pqp_require_bars_write_lock()"
    )
    assert fn.owner == "pqp" and fn.prosecdef is False and fn.lanname == "plpgsql"
    assert fn.proconfig == ["search_path=pg_catalog, pg_temp"] and fn.rettype == "trigger"
    assert fn.owner_exec and not fn.public_exec
    body = re.search(
        r"CREATE FUNCTION md\.pqp_require_bars_write_lock\(\).*?AS \$\$(.*?)\$\$;", UPGRADE, re.S
    )
    assert body and fn.prosrc == body.group(1)  # installed body == reviewed SQL, byte for byte
    assert all(r[1] is False and r[2] == ["search_path=pg_catalog, pg_temp"] for r in others)
    assert [r[0] for r in bars_triggers] == [
        "trg_05_require_write_lock", "trg_10_archive_revision", "trg_20_set_updated_at",
    ]  # fmt: skip
    assert all(r[1] == "O" for r in bars_triggers)


def test_trigger_function_cannot_be_called_directly(engine: Engine) -> None:
    with engine.connect() as c, c.begin():
        assert sqlstate(c, "SELECT md.pqp_require_bars_write_lock()") == "0A000"


def test_constant_matches_code() -> None:
    assert MD_BARS_WRITE_LOCK == 7301000001 == (1 << 32) | 3006032705
    assert "classid = 1 AND objid = 3006032705 AND objsubid = 1" in UPGRADE


@pytest.mark.parametrize("lock", [
    None,
    "SELECT pg_advisory_xact_lock_shared(7301000001)",
    "SELECT pg_advisory_xact_lock(7301000002)",
    "SELECT pg_advisory_xact_lock(1, -1288934591)",
])  # fmt: skip
def test_code_guard_matches_database_guard(engine: Engine, lock: str | None) -> None:
    """pqp.storage.locks.assert_xact_lock_held applies the same rule as the trigger."""
    from sqlalchemy.orm import Session

    from pqp.storage.locks import LockNotAcquiredError, assert_xact_lock_held

    with engine.connect() as c, c.begin(), Session(bind=c) as s:
        if lock:
            s.execute(text(lock))
        with pytest.raises(LockNotAcquiredError):
            assert_xact_lock_held(s)
        s.execute(text(LOCK))
        assert_xact_lock_held(s)  # exclusive xact lock on the right key: accepted
