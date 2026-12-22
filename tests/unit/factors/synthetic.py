"""SYNTHETIC TEST DATA for the Factor Library tests.

Every series built here is artificial, deterministic (fixed seeds) and labelled; it is used only
inside tests and must never be written to any database.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from math import exp

from pqp.calendar import get_calendar
from pqp.core.enums import AssetType, Interval, MarketSession, PriceAdjustment
from pqp.factors.types import BarPoint, FactorInput, PriceSeries

CAL = get_calendar("NYSE")
LABEL = "SYNTHETIC-TEST-DATA"


def sessions_ending(last: date, count: int) -> list[date]:
    out = [s.session_date for s in CAL.sessions(last - timedelta(days=count * 2 + 30), last)]
    assert len(out) >= count
    return out[-count:]


def path_from_returns(
    returns: Sequence[float], start: float = 100.0, wiggle: float = 0.004
) -> list[tuple[float, float, float, float]]:
    """OHLC tuples from log returns; high/low spread proportional to `wiggle`."""
    out: list[tuple[float, float, float, float]] = []
    prev = start
    for r in returns:
        close = prev * exp(r)
        o = prev
        hi = max(o, close) * (1 + wiggle)
        lo = min(o, close) * (1 - wiggle)
        out.append((o, hi, lo, close))
        prev = close
    return out


def random_returns(n: int, drift: float, vol: float, seed: int) -> list[float]:
    rng = random.Random(seed)
    return [rng.gauss(drift, vol) for _ in range(n)]


def daily_series(
    ohlc: Sequence[tuple[float, float, float, float]],
    last: date,
    volumes: Sequence[float | None] | None = None,
    symbol: str = "ZZSYN",
    asset_type: AssetType = AssetType.STOCK,
    basis: PriceAdjustment = PriceAdjustment.SPLIT_DIVIDEND,
) -> PriceSeries:
    days = sessions_ending(last, len(ohlc))
    vols = list(volumes) if volumes is not None else [1_000_000.0] * len(ohlc)
    bars = tuple(
        BarPoint(
            ts=CAL.session(d).regular_open,  # type: ignore[union-attr]
            open=o,
            high=h,
            low=lo,
            close=c,
            volume=v,
        )
        for d, (o, h, lo, c), v in zip(days, ohlc, vols, strict=True)
    )
    return PriceSeries(1, symbol, asset_type, Interval.D1, basis, LABEL, bars)


def intraday_series(
    interval: Interval,
    ohlc: Sequence[tuple[float, float, float, float]],
    last_session: date,
    volumes: Sequence[float | None] | None = None,
    symbol: str = "ZZSYN",
    asset_type: AssetType = AssetType.STOCK,
) -> PriceSeries:
    """Regular-session grid bars ending with the last bar of `last_session`."""
    days = sessions_ending(last_session, 400)
    stamps: list[datetime] = []
    for d in reversed(days):
        s = CAL.session(d)
        assert s is not None
        grid = list(CAL.expected_bar_starts(interval, s.regular_open, s.regular_close))
        stamps[:0] = [t.to_pydatetime() for t in grid]
        if len(stamps) >= len(ohlc):
            break
    stamps = stamps[-len(ohlc) :]
    vols = list(volumes) if volumes is not None else [10_000.0] * len(ohlc)
    bars = tuple(
        BarPoint(ts=t, open=o, high=h, low=lo, close=c, volume=v, session=MarketSession.REGULAR)
        for t, (o, h, lo, c), v in zip(stamps, ohlc, vols, strict=True)
    )
    return PriceSeries(1, symbol, asset_type, interval, PriceAdjustment.NONE, LABEL, bars)


def after_close(d: date, minutes: int = 60) -> datetime:
    s = CAL.session(d)
    assert s is not None
    return s.regular_close + timedelta(minutes=minutes)


def make_input(
    series: dict[Interval, PriceSeries],
    as_of: datetime,
    market: dict[Interval, PriceSeries] | None = None,
    sector: dict[Interval, PriceSeries] | None = None,
) -> FactorInput:
    return FactorInput(as_of=as_of, series=series, market_benchmark=market, sector_benchmark=sector)


AS_OF_DAY = date(2026, 11, 13)  # a Friday session
AS_OF = after_close(AS_OF_DAY)
UTC_NOON = datetime(2026, 11, 13, 17, 0, tzinfo=UTC)


INTRADAY_BARS = {Interval.M5: 936, Interval.M15: 312, Interval.H1: 168}


def volumes(n: int, base: float, seed: int, spread: float = 0.2) -> list[float | None]:
    rng = random.Random(seed)
    return [base * (1 + rng.uniform(-spread, spread)) for _ in range(n)]


def instrument_series(
    drift: float = 0.0008,
    vol: float = 0.012,
    seed: int = 1,
    n_daily: int = 700,
    asset_type: AssetType = AssetType.STOCK,
    symbol: str = "ZZSYN",
    last: date = AS_OF_DAY,
    intraday: bool = True,
) -> dict[Interval, PriceSeries]:
    has_volume = asset_type is not AssetType.INDEX
    d_ohlc = path_from_returns(random_returns(n_daily, drift, vol, seed))
    d_vol = volumes(n_daily, 1e6, seed + 100) if has_volume else [None] * n_daily
    out = {Interval.D1: daily_series(d_ohlc, last, d_vol, symbol, asset_type)}
    if intraday:
        for k, (interval, n) in enumerate(INTRADAY_BARS.items()):
            scale = {Interval.M5: 78, Interval.M15: 26, Interval.H1: 7}[interval]
            rets = random_returns(n, drift / scale, vol / scale**0.5, seed + 10 + k)
            start = d_ohlc[-1][3] / exp(sum(rets))
            ohlc = path_from_returns(rets, start=start, wiggle=0.001)
            v = volumes(n, 1e6 / scale, seed + 20 + k) if has_volume else [None] * n
            out[interval] = intraday_series(interval, ohlc, last, v, symbol, asset_type)
    return out
