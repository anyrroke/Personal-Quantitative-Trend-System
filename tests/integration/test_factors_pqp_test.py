"""Step 7: Factor Library fed through the real admission layer on the *_test database.

Synthetic bars (SYNTHETIC TEST DATA, ZZ-prefixed instrument) are written inside a transaction
that is always rolled back; load_bars(SIGNAL) must exclude non-admitted bars and the manifest id
must reach the output. Nothing is persisted.
"""

from datetime import date

import pytest
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session

from pqp.core.enums import AssetType, Interval, PriceAdjustment
from pqp.factors import BarPoint, FactorInput, PriceSeries, compute_entry_safety, evaluate
from pqp.market_data.access import DataRequest, NoReviews, Purpose, load_bars
from tests.unit.factors.synthetic import (
    AS_OF,
    AS_OF_DAY,
    CAL,
    path_from_returns,
    random_returns,
    sessions_ending,
)

pytestmark = pytest.mark.integration

N = 300
QUARANTINED = {N - 120, N - 60}  # UNCHECKED -> excluded for SIGNAL


def seed(conn: Connection) -> int:
    iid = int(conn.execute(text(
        "INSERT INTO ref.instruments (canonical_symbol, market, asset_type, currency, value_unit, "
        "is_tradable, has_financial_statements) VALUES ('ZZFACTOR', 'US', 'STOCK', 'USD', 'PRICE', "
        "true, true) RETURNING instrument_id")).scalar_one())  # fmt: skip
    raw = int(conn.execute(text(
        "INSERT INTO raw.payloads (source, endpoint, received_at, payload_text, payload_sha256) "
        "VALUES ('yfinance', 'test', now(), 'synthetic', repeat('0', 64)) RETURNING raw_id"
    )).scalar_one())  # fmt: skip
    conn.execute(text("SELECT pg_advisory_xact_lock(7301000001)"))
    days: list[date] = sessions_ending(AS_OF_DAY, N)
    ohlc = path_from_returns(random_returns(N, 0.001, 0.01, 11))
    rows = [
        {"i": iid, "ts": CAL.session(d).regular_open, "o": o, "h": h, "l": lo, "c": c,  # type: ignore[union-attr]
         "v": 1_000_000, "st": "UNCHECKED" if k in QUARANTINED else "VALID", "raw": raw}
        for k, (d, (o, h, lo, c)) in enumerate(zip(days, ohlc, strict=True))
    ]  # fmt: skip
    conn.execute(text(
        "INSERT INTO md.bars (instrument_id, source, interval, adjustment, bar_start_ts, open, "
        "high, low, close, volume, source_ts, received_at, quality_status, is_final, raw_ref_id) "
        "VALUES "
        "(:i, 'yfinance', '1d', 'SPLIT', :ts, :o, :h, :l, :c, :v, :ts, :ts, :st, true, :raw)"),
        rows)  # fmt: skip
    return iid


def to_series(data: object, iid: int) -> PriceSeries:
    bars = tuple(
        BarPoint(ts=b.bar_start_ts, open=float(b.open), high=float(b.high), low=float(b.low),
                 close=float(b.close), volume=float(b.volume))
        for b in data.bars  # type: ignore[attr-defined]
    )  # fmt: skip
    manifest = data.manifest  # type: ignore[attr-defined]
    return PriceSeries(iid, "ZZFACTOR", AssetType.STOCK, Interval.D1, PriceAdjustment.SPLIT,
                       "yfinance", bars, excluded={"QUARANTINED": manifest.excluded_bars},
                       manifest_id=manifest.manifest_id)  # fmt: skip


def test_admitted_bars_feed_the_scores(conn: Connection, session: Session) -> None:
    iid = seed(conn)
    request = DataRequest(instrument_ids=(iid,), interval=Interval.D1,
                          price_basis=PriceAdjustment.SPLIT, source="yfinance",
                          purpose=Purpose.SIGNAL)  # fmt: skip
    data = load_bars(session, request, NoReviews())
    assert len(data.bars) == N - len(QUARANTINED) and data.manifest.excluded_bars == 2
    series = to_series(data, iid)
    inp = FactorInput(as_of=AS_OF, series={Interval.D1: series})
    safety = compute_entry_safety(inp)
    # 298 admitted bars >= 270; the two quarantined sessions are internal gaps (< 5%)
    assert safety.score is not None and safety.confidence > 0.4
    dual = evaluate(inp)
    assert dual.manifest_ids == (data.manifest.manifest_id,)
    q = dual.momentum.periods[Interval.D1].quality
    assert q.excluded["admission:QUARANTINED"] == 2 and 0 < q.gap_ratio <= 0.05
