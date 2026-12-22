"""R1-2 / R1-7: the scanner reading through the real admission layer on the *_test database.

SYNTHETIC TEST DATA (ZZ-prefixed instruments) inside a transaction that is always rolled back.
Checks: only admitted bars reach the scores, manifest ids are kept, unknown and ambiguous
symbols fail per instrument without stopping the scan. Nothing is persisted.
"""

from datetime import date

import pytest
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session

from pqp.core.enums import Interval
from pqp.scanner import AdmittedBarSource, Scanner, StockStatus, to_json
from tests.unit.factors.synthetic import (
    AS_OF,
    AS_OF_DAY,
    CAL,
    path_from_returns,
    random_returns,
    sessions_ending,
)

pytestmark = pytest.mark.integration

N = 320


def instrument(conn: Connection, symbol: str, asset_type: str = "STOCK") -> int:
    return int(conn.execute(text(
        "INSERT INTO ref.instruments (canonical_symbol, market, asset_type, currency, value_unit, "
        "is_tradable, has_financial_statements) VALUES (:s, 'US', :a, 'USD', 'PRICE', true, :f) "
        "RETURNING instrument_id"), {"s": symbol, "a": asset_type, "f": asset_type == "STOCK"},
    ).scalar_one())  # fmt: skip


def bars(
    conn: Connection, iid: int, raw: int, seed: int, drift: float, unchecked: set[int]
) -> None:
    conn.execute(text("SELECT pg_advisory_xact_lock(7301000001)"))
    days: list[date] = sessions_ending(AS_OF_DAY, N)
    ohlc = path_from_returns(random_returns(N, drift, 0.01, seed))
    rows = [
        {"i": iid, "ts": CAL.session(d).regular_open, "o": o, "h": h, "l": lo, "c": c,  # type: ignore[union-attr]
         "v": 1_000_000 + 1000 * (k % 7), "raw": raw,
         "st": "UNCHECKED" if k in unchecked else "VALID"}
        for k, (d, (o, h, lo, c)) in enumerate(zip(days, ohlc, strict=True))
    ]  # fmt: skip
    conn.execute(text(
        "INSERT INTO md.bars (instrument_id, source, interval, adjustment, bar_start_ts, open, "
        "high, low, close, volume, source_ts, received_at, quality_status, is_final, raw_ref_id) "
        "VALUES (:i, 'yfinance', '1d', 'SPLIT', :ts, :o, :h, :l, :c, :v, :ts, :ts, :st, true, "
        ":raw)"),
        rows)  # fmt: skip


def test_scan_through_the_admission_layer(conn: Connection, session: Session) -> None:
    raw = int(conn.execute(text(
        "INSERT INTO raw.payloads (source, endpoint, received_at, payload_text, payload_sha256) "
        "VALUES ('yfinance', 'test', now(), 'synthetic', repeat('0', 64)) RETURNING raw_id"
    )).scalar_one())  # fmt: skip
    a = instrument(conn, "ZZSCANA")
    b = instrument(conn, "ZZSCANB")
    mkt = instrument(conn, "ZZSCANM", "ETF")
    instrument(conn, "ZZAMBIG")  # same symbol as a stock and as an ETF: ambiguous
    instrument(conn, "ZZAMBIG", "ETF")
    bars(conn, a, raw, 21, 0.002, {N - 50, N - 100})
    bars(conn, b, raw, 22, -0.002, set())
    bars(conn, mkt, raw, 23, 0.0005, set())

    source = AdmittedBarSource(session)
    universe = [{"symbol": "ZZSCANA", "benchmark_symbol": "ZZSCANM"},
                {"symbol": "ZZSCANB", "benchmark_symbol": "ZZSCANM"},
                "ZZAMBIG", "ZZUNKNOWN"]  # fmt: skip
    r = Scanner(source, intervals=(Interval.D1,)).scan(universe, AS_OF, scan_id="it")
    by = {s.symbol: s for s in r.stocks}
    assert by["ZZSCANA"].status is by["ZZSCANB"].status is StockStatus.SUCCESS
    assert by["ZZAMBIG"].status is StockStatus.ERROR
    assert "ambiguous" in (by["ZZAMBIG"].error or "")
    assert by["ZZUNKNOWN"].status is StockStatus.ERROR
    dq = by["ZZSCANA"].data_quality
    assert dq["periods"]["1d"]["bars_used"] == N - 2  # the UNCHECKED bars were not admitted
    assert len(dq["manifest_ids"]) == 2  # instrument + market benchmark
    dual = by["ZZSCANA"].dual
    assert dual is not None
    excluded = dual.momentum.periods[Interval.D1].quality.excluded
    assert excluded["admission:QUARANTINED"] == 2
    rs = {f.name: f.status.value for f in dual.momentum.factors if f.period is Interval.D1}
    assert rs["RS_mkt"] == "OK"
    assert r.parameters["source"]["purpose"] == "SIGNAL" and r.error_count == 2
    to_json(r)
