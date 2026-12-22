"""SYNTHETIC TEST DATA for the Phase 9 service / API tests.

Every series, holding, valuation input, news item and back-test dataset here is artificial and
deterministic, reused from the Phase 5-8 synthetic fixtures and labelled SYNTHETIC-TEST-DATA.
It only ever lives in tests/ and in-memory repositories; it is never written anywhere and is NOT
real market data.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from functools import cache

from pqp.core.enums import AssetType, Interval
from pqp.factors.types import PriceSeries
from pqp.intelligence.news import NewsItem
from pqp.services.container import Repositories
from pqp.services.repositories import (
    BarSeries,
    HoldingRecord,
    HoldingsRecord,
    InMemoryBacktestDatasetRepository,
    InMemoryHoldingsRepository,
    InMemoryInstrumentRepository,
    InMemoryMarketSetupRepository,
    InMemoryNewsRepository,
    InMemoryPriceBarRepository,
    InMemoryValuationInputRepository,
    InMemoryWatchlistRepository,
    InstrumentRecord,
    MarketSetup,
    StoredBar,
    ValuationCase,
    WatchlistRecord,
)
from tests.unit.factors.synthetic import AS_OF, instrument_series
from tests.unit.phase5.market_synthetic import build
from tests.unit.phase6.fixtures import NORMAL, peers, scenarios
from tests.unit.phase7.fixtures import world

LABEL = "SYNTHETIC-TEST-DATA"
DECISION_TIME = AS_OF  # 2026-11-13 one hour after the NYSE close
STOCKS = {1: "ZZS1", 2: "ZZS2", 3: "ZZS3", 4: "ZZS4"}


def bar_series(iid: int, ps: PriceSeries, trust: str = "VERIFIED") -> BarSeries:
    """A factor-library PriceSeries as stored bars (finality is NOT stored)."""
    bars = tuple(StoredBar(b.ts, b.open, b.high, b.low, b.close, b.volume) for b in ps.bars)
    return BarSeries(iid, ps.interval, bars, LABEL, ps.basis, trust)


@cache
def _market() -> tuple[MarketSetup, tuple[InstrumentRecord, ...], tuple[BarSeries, ...]]:
    mk = build("BULL").inp
    insts: list[InstrumentRecord] = []
    series: list[BarSeries] = []
    next_id = 1000

    def add(ps: PriceSeries, asset: AssetType) -> int:
        nonlocal next_id
        next_id += 1
        insts.append(InstrumentRecord(next_id, ps.symbol, f"{ps.symbol} ({LABEL})", asset))
        series.append(bar_series(next_id, ps))
        return next_id

    indices = {code: add(ps, AssetType.INDEX) for code, ps in mk.indices.items()}
    vix = add(mk.vix, AssetType.INDEX) if mk.vix is not None else None
    members = tuple(add(ps, AssetType.STOCK) for ps in mk.members)
    sectors = {sym: add(ps, AssetType.ETF) for sym, ps in mk.sectors.items()}
    leaders = tuple(add(ps, AssetType.STOCK) for ps in mk.leaders)
    rates = {k: tuple(v) for k, v in mk.rates.items()}
    setup = MarketSetup(indices, mk.benchmark, vix, rates, LABEL, members, sectors, leaders)
    return setup, tuple(insts), tuple(series)


@cache
def _stocks(unverified: bool = False) -> tuple[tuple[InstrumentRecord, ...], tuple[BarSeries, ...]]:
    insts, series = [], []
    for iid, sym in STOCKS.items():
        s = instrument_series(drift=0.0009 - 0.0004 * iid, seed=iid, symbol=sym, intraday=iid == 1)
        insts.append(InstrumentRecord(iid, sym, f"{sym} Corp ({LABEL})"))
        trust = "UNVERIFIED" if unverified and iid == 2 else "VERIFIED"
        series += [bar_series(iid, ps, trust) for ps in s.values()]
    return tuple(insts), tuple(series)


def news() -> Mapping[int, list[NewsItem]]:
    t = DECISION_TIME - timedelta(days=1)
    return {
        1: [
            NewsItem(
                "company-press-release",
                "https://example.invalid/zzs1-1",
                "ZZS1 Corp reports record revenue, raises guidance",
                f"{LABEL}: ZZS1 Corp reports record revenue up 25% and raises guidance.",
                t,
                t + timedelta(minutes=5),
                "PRIMARY",
                0.9,
            ),
            NewsItem(
                "newswire",
                "https://example.invalid/zzs1-2",
                "ZZS1 Corp faces lawsuit",
                f"{LABEL}: a lawsuit was filed against ZZS1 Corp.",
                t + timedelta(hours=2),
                t + timedelta(hours=2, minutes=5),
                "MEDIA",
                0.6,
            ),
        ]
    }


def valuation_case() -> ValuationCase:
    bear, base, bull = scenarios()
    return ValuationCase(NORMAL.input(DECISION_TIME), bear, base, bull, tuple(peers()))


def holdings() -> HoldingsRecord:
    return HoldingsRecord(
        "USD",
        10_000.0,
        (
            HoldingRecord(1, "ZZS1", 100.0, 90.0, "TECH"),
            HoldingRecord(2, "ZZS2", 80.0, None, "HEALTH"),
            HoldingRecord(3, "ZZS3", 60.0, 120.0, "ENERGY"),
        ),
        LABEL,
    )


def repositories(*, market: bool = True, unverified: bool = False) -> Repositories:
    """Populated in-memory repositories (SYNTHETIC-TEST-DATA)."""
    insts, series = _stocks(unverified)
    setup = None
    if market:
        setup, m_insts, m_series = _market()
        insts, series = insts + m_insts, series + m_series
    return Repositories(
        instruments=InMemoryInstrumentRepository(insts),
        prices=InMemoryPriceBarRepository(series),
        market=InMemoryMarketSetupRepository(setup),
        watchlists=InMemoryWatchlistRepository(
            [
                WatchlistRecord("core", f"Core ({LABEL})", tuple(STOCKS)),
                WatchlistRecord("pair", f"Pair ({LABEL})", (1, 2)),
            ]
        ),
        holdings=InMemoryHoldingsRepository(holdings()),
        valuations=InMemoryValuationInputRepository({1: valuation_case()}),
        news=InMemoryNewsRepository(news()),
        backtest_data=InMemoryBacktestDatasetRepository(world(n=4)),
    )


def frozen_clock(at: datetime = DECISION_TIME):  # type: ignore[no-untyped-def]
    assert at.tzinfo is UTC or at.utcoffset() is not None
    return lambda: at


__all__ = ["DECISION_TIME", "LABEL", "STOCKS", "Interval", "bar_series", "repositories"]
