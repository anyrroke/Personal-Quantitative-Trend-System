"""Database integration tests against TEST_DATABASE_URL (a dedicated *_test database).

Rows inserted here are test fixtures, clearly fake (symbols prefixed "ZZTEST", source
"internal"), and are rolled back after each test. They never reach the production database.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Connection, Engine, inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from pqp.storage import create_db_engine
from pqp.storage.models import SCHEMAS
from tests.integration.conftest import alembic_config, reset_database

pytestmark = pytest.mark.integration

T0 = datetime(2026, 11, 5, 14, 30, tzinfo=UTC)


@contextmanager
def expect_error(conn: Connection, exc: type[Exception], match: str = "") -> Iterator[None]:
    """Run a statement expected to fail inside a savepoint, keeping the outer transaction."""
    savepoint = conn.begin_nested()
    with pytest.raises(exc, match=match):
        yield
    savepoint.rollback()


def scalar(conn: Connection, sql: str, **params: Any) -> Any:
    return conn.execute(text(sql), params).scalar_one()


def add_instrument(conn: Connection, symbol: str = "ZZTEST", **extra: Any) -> int:
    values = {"symbol": symbol, "delisted_on": None, **extra}
    return int(
        scalar(
            conn,
            "INSERT INTO ref.instruments (canonical_symbol, market, asset_type, currency, "
            "delisted_on, value_unit, is_tradable, has_financial_statements) "
            "VALUES (:symbol, 'US', 'STOCK', 'USD', :delisted_on, 'PRICE', true, true) "
            "RETURNING instrument_id",
            **values,
        )
    )


def add_bar(conn: Connection, instrument_id: int, close: str = "10.00") -> None:
    conn.execute(
        text(
            "INSERT INTO md.bars (instrument_id, source, interval, bar_start_ts, open, high, low,"
            " close, volume, source_ts, received_at) VALUES (:iid, 'internal', '1m', :ts, 10,"
            " 11, 9, :close, 100, :ts, :ts)"
        ),
        {"iid": instrument_id, "ts": T0, "close": close},
    )


def add_raw(conn: Connection) -> int:
    return int(
        scalar(
            conn,
            "INSERT INTO raw.payloads (source, endpoint, received_at, payload_text, "
            "payload_sha256) VALUES ('internal', 'test', now(), 'test', repeat('0', 64)) "
            "RETURNING raw_id",
        )
    )


# ---- migrations ----------------------------------------------------------------------------


def test_models_match_database(migrated_engine: Engine, test_db_url: str) -> None:
    # Raises if autogenerate would produce any operation.
    command.check(alembic_config(test_db_url))


def test_at_head(conn: Connection) -> None:
    assert scalar(conn, "SELECT version_num FROM public.alembic_version") == "0003"


def test_schemas_and_tables_exist(migrated_engine: Engine) -> None:
    insp = inspect(migrated_engine)
    assert set(SCHEMAS) <= set(insp.get_schema_names())
    counts = {schema: len(insp.get_table_names(schema=schema)) for schema in SCHEMAS}
    assert counts == {"ref": 14, "raw": 1, "md": 5, "fund": 2, "macro": 2, "dq": 4, "curated": 2}


def test_reference_seed(conn: Connection) -> None:
    sources = conn.execute(text("SELECT code FROM ref.data_sources ORDER BY code")).scalars()
    assert list(sources) == [
        "alpha_vantage", "fmp", "fred", "ibkr", "internal", "longbridge", "sec_edgar", "yfinance",
    ]  # fmt: skip
    assert scalar(conn, "SELECT count(*) FROM ref.exchanges") == 5
    top = scalar(
        conn,
        "SELECT source FROM ref.source_priority WHERE data_category = 'QUOTE' ORDER BY priority "
        "LIMIT 1",
    )
    assert top == "longbridge"


def test_downgrade_and_upgrade_roundtrip(test_db_url: str, migrated_engine: Engine) -> None:
    cfg = alembic_config(test_db_url)
    command.downgrade(cfg, "base")
    assert not set(SCHEMAS) & set(inspect(migrated_engine).get_schema_names())
    command.upgrade(cfg, "head")
    assert set(SCHEMAS) <= set(inspect(migrated_engine).get_schema_names())


# ---- append-only layers ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "stmt",
    [
        "UPDATE raw.payloads SET endpoint = 'x' WHERE raw_id = :id",
        "DELETE FROM raw.payloads WHERE raw_id = :id",
        "TRUNCATE raw.payloads CASCADE",
    ],
)
def test_raw_is_append_only(conn: Connection, stmt: str) -> None:
    raw_id = add_raw(conn)
    with expect_error(conn, DBAPIError, "append-only"):
        conn.execute(text(stmt), {"id": raw_id})
    assert scalar(conn, "SELECT endpoint FROM raw.payloads WHERE raw_id = :id", id=raw_id) == "test"


def test_raw_requires_payload(conn: Connection) -> None:
    with expect_error(conn, IntegrityError, "has_payload"):
        conn.execute(
            text(
                "INSERT INTO raw.payloads (source, endpoint, received_at, payload_sha256) "
                "VALUES ('internal', 'test', now(), repeat('0', 64))"
            )
        )


def test_dq_events_append_only(conn: Connection) -> None:
    event_id = scalar(
        conn,
        "INSERT INTO dq.events (check_type, severity, message) VALUES ('MISSING', 'WARNING', "
        "'test') RETURNING event_id",
    )
    with expect_error(conn, DBAPIError, "append-only"):
        conn.execute(text("DELETE FROM dq.events WHERE event_id = :id"), {"id": event_id})


# ---- md.bars revisions & lineage ---------------------------------------------------------------


def test_bar_revision_archived_on_value_change(conn: Connection) -> None:
    iid = add_instrument(conn)
    add_bar(conn, iid, close="10.00")
    conn.execute(text("UPDATE md.bars SET close = 10.50 WHERE instrument_id = :i"), {"i": iid})

    revision, close = conn.execute(
        text("SELECT revision, close FROM md.bars WHERE instrument_id = :i"), {"i": iid}
    ).one()
    assert (revision, str(close)) == (2, "10.500000")
    archived = conn.execute(
        text("SELECT revision, close FROM md.bar_revisions WHERE instrument_id = :i"), {"i": iid}
    ).all()
    assert [(r, str(c)) for r, c in archived] == [(1, "10.000000")]


def test_bar_metadata_update_does_not_create_revision(conn: Connection) -> None:
    iid = add_instrument(conn)
    add_bar(conn, iid)
    conn.execute(
        text("UPDATE md.bars SET quality_status = 'VALID' WHERE instrument_id = :i"), {"i": iid}
    )
    assert scalar(conn, "SELECT revision FROM md.bars WHERE instrument_id = :i", i=iid) == 1
    assert (
        scalar(conn, "SELECT count(*) FROM md.bar_revisions WHERE instrument_id = :i", i=iid) == 0
    )


def test_same_bar_from_two_sources_kept_separately(conn: Connection) -> None:
    iid = add_instrument(conn)
    add_bar(conn, iid)
    conn.execute(
        text(
            "INSERT INTO md.bars (instrument_id, source, interval, bar_start_ts, close, source_ts,"
            " received_at) VALUES (:i, 'yfinance', '1m', :ts, 10.01, :ts, :ts)"
        ),
        {"i": iid, "ts": T0},
    )
    assert scalar(conn, "SELECT count(*) FROM md.bars WHERE instrument_id = :i", i=iid) == 2
    with expect_error(conn, IntegrityError, "pk_bars"):
        add_bar(conn, iid)


def test_updated_at_trigger(conn: Connection) -> None:
    iid = add_instrument(conn)
    conn.execute(
        text("UPDATE ref.instruments SET updated_at = '2000-01-01' WHERE instrument_id = :i"),
        {"i": iid},
    )
    updated = scalar(conn, "SELECT updated_at FROM ref.instruments WHERE instrument_id = :i", i=iid)
    # Trigger overrides any client-supplied value with now() (transaction start time).
    assert updated == scalar(conn, "SELECT now()")


def test_quote_latency_is_computed(conn: Connection) -> None:
    iid = add_instrument(conn)
    latency = scalar(
        conn,
        "INSERT INTO md.quotes (instrument_id, source, source_ts, received_at, last_price) "
        "VALUES (:i, 'internal', :src, :recv, 1) RETURNING latency_ms",
        i=iid,
        src=T0,
        recv=T0 + timedelta(milliseconds=1234),
    )
    assert latency == 1234


def test_timestamps_round_trip_as_utc(conn: Connection) -> None:
    iid = add_instrument(conn)
    dubai = datetime(2026, 11, 5, 18, 30, tzinfo=timezone(timedelta(hours=4)))
    conn.execute(
        text(
            "INSERT INTO md.quotes (instrument_id, source, source_ts, received_at) "
            "VALUES (:i, 'internal', :ts, :ts)"
        ),
        {"i": iid, "ts": dubai},
    )
    stored = scalar(conn, "SELECT source_ts FROM md.quotes WHERE instrument_id = :i", i=iid)
    assert stored == T0 and stored.utcoffset() == timedelta(0)


# ---- constraints --------------------------------------------------------------------------------


def test_live_symbol_unique_but_reusable_after_delisting(conn: Connection) -> None:
    add_instrument(conn, "ZZTESTA", delisted_on=datetime(2020, 1, 1).date())  # noqa: DTZ001
    add_instrument(conn, "ZZTESTA")
    with expect_error(conn, IntegrityError, "uq_instruments_live_symbol"):
        add_instrument(conn, "ZZTESTA")


def test_watchlist_membership_history(conn: Connection) -> None:
    iid = add_instrument(conn)
    wid = scalar(conn, "INSERT INTO ref.watchlists (name) VALUES ('zztest') RETURNING watchlist_id")
    add = text("INSERT INTO ref.watchlist_members (watchlist_id, instrument_id) VALUES (:w, :i)")
    conn.execute(add, {"w": wid, "i": iid})
    with expect_error(conn, IntegrityError, "uq_watchlist_members_active"):
        conn.execute(add, {"w": wid, "i": iid})
    conn.execute(
        text("UPDATE ref.watchlist_members SET removed_at = now() WHERE watchlist_id = :w"),
        {"w": wid},
    )
    conn.execute(add, {"w": wid, "i": iid})  # re-adding after removal is allowed
    assert (
        scalar(conn, "SELECT count(*) FROM ref.watchlist_members WHERE watchlist_id = :w", w=wid)
        == 2
    )


def test_source_priority_scope_unique_with_nulls(conn: Connection) -> None:
    with expect_error(conn, IntegrityError, "uq_source_priority_scope"):
        conn.execute(
            text(
                "INSERT INTO ref.source_priority (data_category, source, priority) "
                "VALUES ('QUOTE', 'longbridge', 9)"
            )
        )


@pytest.mark.parametrize(
    ("stmt", "constraint"),
    [
        (
            "INSERT INTO ref.instruments (canonical_symbol, market, asset_type, currency, "
            "value_unit, is_tradable, has_financial_statements) "
            "VALUES ('ZZTEST', 'US', 'BOND', 'USD', 'PRICE', true, false)",
            "ck_instruments_assettype",
        ),
        (
            "INSERT INTO md.quotes (instrument_id, source, source_ts, received_at, quality_score) "
            "VALUES (:iid, 'internal', now(), now(), 101)",
            "ck_quotes_quality_score_range",
        ),
        (
            "INSERT INTO md.quotes (instrument_id, source, source_ts, received_at) "
            "VALUES (:iid, 'not_a_source', now(), now())",
            "fk_quotes_source_data_sources",
        ),
    ],
)
def test_check_and_fk_constraints(conn: Connection, stmt: str, constraint: str) -> None:
    iid = add_instrument(conn)
    with expect_error(conn, IntegrityError, constraint):
        conn.execute(text(stmt), {"iid": iid})


def test_suspect_prices_are_stored_not_rejected(conn: Connection) -> None:
    """The DB must not silently drop anomalous data; the quality module flags it instead."""
    iid = add_instrument(conn)
    conn.execute(
        text(
            "INSERT INTO md.quotes (instrument_id, source, source_ts, received_at, bid, ask, "
            "last_price) VALUES (:i, 'internal', :ts, :ts, 10, 9, -1)"
        ),
        {"i": iid, "ts": T0},
    )
    assert scalar(conn, "SELECT count(*) FROM md.quotes WHERE instrument_id = :i", i=iid) == 1


def test_guard_rejects_non_test_database(monkeypatch: pytest.MonkeyPatch, test_db_url: str) -> None:
    from pqp.core.config import get_settings
    from tests.integration import conftest

    monkeypatch.setenv("TEST_DATABASE_URL", test_db_url.rsplit("/", 1)[0] + "/pqp")
    get_settings.cache_clear()
    try:
        with pytest.raises(pytest.fail.Exception, match="must end with '_test'"):
            conftest._test_db_url()
    finally:
        get_settings.cache_clear()


def test_reset_only_touches_own_schemas(test_db_url: str) -> None:
    engine = create_db_engine(test_db_url)
    try:
        with engine.begin() as c:
            c.execute(text("CREATE TABLE IF NOT EXISTS public.zztest_keep (id int)"))
        reset_database(engine)
        assert "zztest_keep" in inspect(engine).get_table_names(schema="public")
    finally:
        with engine.begin() as c:
            c.execute(text("DROP TABLE IF EXISTS public.zztest_keep"))
        command.upgrade(alembic_config(test_db_url), "head")
        engine.dispose()
