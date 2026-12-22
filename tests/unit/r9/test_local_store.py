"""R10-1 local market-data store: idempotent upsert, revisions append-only, duplicate rows,
resume of interrupted runs, gap detection, restore-after-restart through the hub, never splicing
different bases, opt-in wiring (TEST DATA only; temporary SQLite files)."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pqp.core.config import Settings
from pqp.core.enums import Interval, PriceAdjustment
from pqp.core.errors import ConfigurationError
from pqp.market_data.live_store import from_rows, merge, to_rows, window_start
from pqp.market_data.localstore import LocalBarStore, StoredRow, missing_starts
from pqp.runtime.data_sources import build_live_hub
from tests.unit.r9.test_research_data import series

T0 = datetime(2026, 12, 1, 14, 30, tzinfo=UTC)


def row(i: int, close: float = 10.0, sym: str = "ZZT", adj: str = "SPLIT") -> StoredRow:
    return StoredRow(sym, "1d", adj, "yahoo_market", T0 + timedelta(days=i), close, close + 1,
                     close - 1, close, 100.0, T0, "UNVERIFIED")  # fmt: skip


def test_upsert_is_idempotent_and_revisions_are_append_only(tmp_path: Path) -> None:
    st = LocalBarStore(tmp_path / "m.sqlite")
    r = st.upsert([row(0), row(1), row(1)])
    assert (r.new, r.changed, r.same, r.duplicates_in_batch) == (2, 0, 0, 1)
    assert st.upsert([row(0), row(1)]).same == 2
    assert st.upsert([row(1, close=11.0)]).changed == 1
    assert (
        st.counts()["revisions"] == 1
        and st.rows("ZZT", "1d", "yahoo_market", "SPLIT")[1].close == 11.0
    )
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        st._db.execute("DELETE FROM bar_revisions")
    # a different adjustment basis is a different series - never overwritten
    st.upsert([row(0, close=99.0, adj="NONE")])
    assert st.rows("ZZT", "1d", "yahoo_market", "SPLIT")[0].close == 10.0
    with pytest.raises(ValueError, match="naive"):
        naive = datetime(2026, 1, 1)  # noqa: DTZ001 - deliberately naive
        st.upsert([StoredRow("Z", "1d", "SPLIT", "s", naive, 1, 1, 1, 1, 1, T0)])


def test_interrupted_runs_are_reported_and_gaps_detected(tmp_path: Path) -> None:
    st = LocalBarStore(tmp_path / "m.sqlite")
    rid = st.start_run("yahoo_market", "ZZT", "1d", T0, T0 + timedelta(days=5))
    st2 = LocalBarStore(tmp_path / "m.sqlite")  # "restart"
    assert [r[0] for r in st2.interrupted_runs()] == [rid]
    st2.mark_abandoned([rid])
    assert st2.interrupted_runs() == []
    exp = [T0 + timedelta(days=i) for i in range(5)]
    assert missing_starts([exp[0], exp[2]], exp) == [exp[1], exp[3], exp[4]]
    assert window_start(None, "1d", T0) == T0
    assert window_start(T0 + timedelta(days=30), "1d", T0) == T0 + timedelta(days=25)


def test_newer_schema_is_refused(tmp_path: Path) -> None:
    st = LocalBarStore(tmp_path / "m.sqlite")
    st._db.execute("UPDATE meta SET value='99' WHERE key='schema_version'")
    with pytest.raises(RuntimeError, match="newer"):
        LocalBarStore(tmp_path / "m.sqlite")


def test_round_trip_and_no_splicing() -> None:
    s = series("NVDA", 2, [100.0 + i for i in range(5)], PriceAdjustment.SPLIT)
    back = from_rows(to_rows(s, "VERIFIED"), 2)
    assert back is not None and [b.close for b in back.bars] == [b.close for b in s.bars]
    assert back.adjustment is PriceAdjustment.SPLIT and back.interval is Interval.D1
    raw = series("NVDA", 2, [1.0] * 5, PriceAdjustment.NONE)
    with pytest.raises(ValueError, match="splice"):
        merge(s, raw)
    longer = series("NVDA", 2, [100.0 + i for i in range(7)], PriceAdjustment.SPLIT)
    assert len(merge(back, longer).bars) == 7


def test_opt_in_wiring_requires_pqp_home(tmp_path: Path) -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    with pytest.raises(ConfigurationError, match="PQP_HOME"):
        build_live_hub(s, env={"PQP_DATA_SOURCES": "yahoo", "PQP_MARKET_STORE": "sqlite"})
    with pytest.raises(ConfigurationError, match="only 'sqlite'"):
        build_live_hub(s, env={"PQP_DATA_SOURCES": "yahoo", "PQP_MARKET_STORE": "postgres"})
    hub = build_live_hub(s, env={"PQP_DATA_SOURCES": "yahoo", "PQP_MARKET_STORE": "sqlite",
                                 "PQP_HOME": str(tmp_path)})  # fmt: skip
    assert hub is not None and hub.store is not None
    assert (tmp_path / "data" / "market.sqlite").exists()
    # restart: rows written by "the previous process" are restored into the caches
    ref = next(r for r in hub.config.watchlist if r.vendor_symbol == "NVDA")
    nv = series("NVDA", ref.instrument_id, [100.0 + i for i in range(5)], PriceAdjustment.SPLIT)
    nv = type(nv)(*["yahoo_market" if f == "source" else getattr(nv, f)
                    for f in nv.__dataclass_fields__])  # fmt: skip
    hub.store.upsert(to_rows(nv, "VERIFIED"))
    hub2 = build_live_hub(s, env={"PQP_DATA_SOURCES": "yahoo", "PQP_MARKET_STORE": "sqlite",
                                  "PQP_HOME": str(tmp_path)})  # fmt: skip
    assert hub2 is not None
    hub2.restore_from_store()
    assert len(hub2.bars_cache["NVDA"].bars) == 5
    assert hub2.store_status["restored_series"] == 1 and hub2.store_status["mode"] == "LOCAL_STORE"
    _ = asyncio  # (hub start not needed: restore is synchronous)


def test_data_health_counts_missing_bars_and_reports_failover() -> None:
    from datetime import timedelta as td

    from tests.unit.r9.test_research_data import NOW

    s = Settings(_env_file=None)  # type: ignore[call-arg]
    hub = build_live_hub(s, env={"PQP_DATA_SOURCES": "yahoo,tiingo"}, clock=lambda: NOW)
    assert hub is not None
    full = series("NVDA", 2, [100.0 + i for i in range(40)], PriceAdjustment.SPLIT)
    recent = [b for b in full.bars if b.bar_start_ts >= NOW - td(days=30)]
    gap = tuple(b for i, b in enumerate(recent) if i != 3)
    hub.bars_cache["NVDA"] = type(full)(*[gap if f == "bars" else getattr(full, f)
                                          for f in full.__dataclass_fields__])  # fmt: skip
    h = hub.data_health(30)
    row = h["series"][0]
    assert row["expected_in_window"] == len(recent) and row["missing_ratio"] == pytest.approx(
        1 / len(recent)
    )
    assert row["first_missing"] == recent[3].bar_start_ts.isoformat()
    fo = h["failover"]
    assert fo["primary"] == "yahoo" and ["tiingo", "BLOCKED_CREDENTIALS"] in fo["skipped"]
    assert "SINGLE_SOURCE_UNVERIFIED" in fo["flags"]
