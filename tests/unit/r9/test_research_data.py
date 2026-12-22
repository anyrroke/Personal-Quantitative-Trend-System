"""R9-4 research repositories over the live hub (2026-12-19). A synthetic hub with TEST DATA
(ZZ prices; Bar / BarSeries / CorporateAction models from the real code paths) - no network,
no database."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from pqp.calendar import get_calendar
from pqp.core.enums import AssetType, CorporateActionType, Interval, PriceAdjustment
from pqp.core.models import Bar, CorporateAction
from pqp.market_data.providers.base import BarSeries, FeedType, TimestampBasis
from pqp.services.container import build_services
from pqp.services.live_repositories import (
    live_research_repositories,
    price_signals,
    raw_from_split_adjusted,
    seed_entries,
    weekly,
)
from pqp.services.repositories import StoredBar

NOW = datetime(2026, 12, 18, 22, tzinfo=UTC)
CAL = get_calendar("NYSE")


def sessions(n: int) -> list[date]:
    return [s.session_date for s in CAL.sessions(date(2026, 1, 2), date(2026, 12, 18))][-n:]


def series(sym: str, iid: int, closes: list[float], adj: PriceAdjustment) -> BarSeries:
    bars = []
    for d, c in zip(sessions(len(closes)), closes, strict=True):
        ts = CAL.period_bar_start(Interval.D1, d)
        bars.append(Bar(source="yahoo", source_ts=ts, received_at=NOW, instrument_id=iid,
                        interval=Interval.D1, bar_start_ts=ts, adjustment=adj,
                        open=Decimal(str(c)), high=Decimal(str(c * 1.01)),
                        low=Decimal(str(c * 0.99)), close=Decimal(str(c)),
                        volume=Decimal(1000)))  # fmt: skip
    return BarSeries("yahoo", iid, sym, Interval.D1, adj, "USD", FeedType.HISTORICAL,
                     TimestampBasis.VENDOR_SESSION_DATE, "test", tuple(bars), ())  # fmt: skip


@dataclass
class FakeHub:
    bars_cache: dict[str, Any] = field(default_factory=dict)
    intraday_cache: dict[tuple[str, str], Any] = field(default_factory=dict)
    actions_cache: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    actions_checked_at: datetime | None = None
    macro_cache: dict[str, Any] = field(default_factory=dict)
    macro_source: Any = None
    news: Any = None
    bars_source: Any = "yahoo_market"
    clock: Any = lambda: NOW  # any non-None marker: a price source is configured


def test_seed_entries_ids_follow_the_seed_order() -> None:
    es = seed_entries()
    assert [e.symbol for e in es[:2]] == ["MU", "NVDA"] and es[0].instrument_id == 1
    assert {e.asset_type for e in es} >= {AssetType.STOCK, AssetType.ETF, AssetType.INDEX}


def test_empty_hub_is_unconfigured_and_never_fabricates() -> None:
    repos = live_research_repositories(FakeHub())
    assert repos.instruments.is_configured()  # registry (seed) is configuration, not data
    assert not repos.prices.is_configured() and repos.prices.get_series(2, Interval.D1) is None
    assert repos.market.get() is None and repos.backtest_data.get() is None
    assert not repos.holdings.is_configured() and not repos.valuations.is_configured()


def test_prices_daily_weekly_and_missing_intraday() -> None:
    hub = FakeHub(bars_cache={"NVDA": series("NVDA", 2, [100 + i for i in range(30)],
                                             PriceAdjustment.SPLIT)})  # fmt: skip
    repos = live_research_repositories(hub)
    d = repos.prices.get_series(2, Interval.D1)
    assert d is not None and len(d.bars) == 30 and d.basis is PriceAdjustment.SPLIT
    assert "unofficial" in d.source and d.trust == "VERIFIED"  # seed mapping verified
    w = repos.prices.get_series(2, Interval.W1)
    assert w is not None and sum(1 for _ in w.bars) <= 7 and w.bars[-1].close == 129.0
    assert repos.prices.get_series(2, Interval.H1) is None  # not collected -> no data
    assert repos.prices.get_series(1, Interval.D1) is None  # other symbol not collected


def test_weekly_aggregation_uses_first_session_open() -> None:
    days = [date(2026, 12, 14), date(2026, 12, 15), date(2026, 12, 18)]
    bars = [
        StoredBar(CAL.period_bar_start(Interval.D1, d), o, o + 2, o - 2, o + 1, 10.0)
        for d, o in zip(days, (10.0, 20.0, 30.0), strict=True)
    ]
    (wk,) = weekly(bars)
    assert wk.ts == bars[0].ts and (wk.open, wk.high, wk.low, wk.close) == (10, 32, 8, 31)
    assert wk.volume == 30.0
    bars[1] = StoredBar(bars[1].ts, 20, 22, 18, 21, None)
    assert weekly(bars)[0].volume is None  # one missing volume -> unknown, not partial sum


def test_split_reversal_and_dividend_restatement() -> None:
    closes = [(date(2026, 6, 1), 10.0), (date(2026, 6, 10), 10.0), (date(2026, 6, 11), 10.0)]
    assert raw_from_split_adjusted(closes, [(date(2026, 6, 10), 4.0)]) == [40.0, 10.0, 10.0]
    assert raw_from_split_adjusted(closes, []) == [10.0, 10.0, 10.0]


def test_backtest_dataset_needs_the_split_list_and_rebuilds_raw_prices() -> None:
    adj = [50.0 + i * 0.5 for i in range(80)]
    hub = FakeHub(
        bars_cache={
            "NVDA": series("NVDA", 2, adj, PriceAdjustment.SPLIT),
            "^GSPC": series("^GSPC", 14, [6000.0] * 80, PriceAdjustment.NONE),
        }
    )
    repos = live_research_repositories(hub)
    assert repos.backtest_data.get() is None  # split list not fetched yet -> not configured
    ex = sessions(80)[40]
    hub.actions_cache["NVDA"] = (
        CorporateAction(
            source="yahoo",
            source_ts=NOW,
            received_at=NOW,
            instrument_id=2,
            ex_date=ex,
            action_type=CorporateActionType.SPLIT,
            split_ratio=Decimal(2),
        ),
    )
    hub.actions_checked_at = NOW
    ds = repos.backtest_data.get()
    assert ds is not None and ds.universe.point_in_time is False
    nv = sorted((b for b in ds.bars if b.instrument_id == 2), key=lambda b: b.session)
    assert nv[0].close == pytest.approx(adj[0] * 2) and nv[-1].close == pytest.approx(adj[-1])
    assert all(b.adjustment == "NONE" for b in nv)
    assert [(a.kind, a.value) for a in ds.actions] == [("SPLIT", 2.0)]
    assert ds.benchmark is not None and len(ds.benchmark.points) == 80
    mom = [s for s in ds.signals if s.name == "momentum"]
    assert mom and all(s.known_at is not None and s.known_at.date() >= s.observation_date
                       for s in mom)  # fmt: skip


def test_price_signals_are_point_in_time() -> None:
    days = sessions(70)
    closes = [(d, 100.0 * (1.01**i)) for i, d in enumerate(days)]
    sig = price_signals(2, closes, "yahoo", True)
    m = [s for s in sig if s.name == "momentum"]
    assert len(m) == 70 - 63 and m[0].observation_date == days[63]
    assert m[0].value == pytest.approx(1.01**63 - 1)
    for s in sig:  # known exactly at its own session close - never earlier
        assert s.known_at == CAL.session(s.observation_date).regular_close  # type: ignore[union-attr]
    assert all(s.value == pytest.approx(0.0, abs=1e-9) for s in sig if s.name == "volatility")


def test_market_setup_uses_fred_and_labels_the_dollar_proxy() -> None:
    @dataclass
    class Src:
        code: str = "fred"

    obs = [
        {"date": (date(2026, 12, 1) + timedelta(days=i)).isoformat(), "value": 4.0 + i / 100}
        for i in range(10)
    ] + [{"date": "2026-12-12", "value": None}]
    hub = FakeHub(
        bars_cache={"^GSPC": series("^GSPC", 14, [6000.0] * 5, PriceAdjustment.NONE)},
        macro_cache={"DGS10": {"observations": obs}, "DTWEXBGS": {"observations": obs[:3]}},
        macro_source=Src(),
    )
    setup = live_research_repositories(hub).market.get()
    assert setup is not None and setup.indices["SPX"] == 14 and setup.benchmark == "SPX"
    assert len(setup.rates["DGS10"]) == 10  # null observation skipped, never filled
    assert "DXY" in setup.rates and "proxy" in setup.rates_source and "DGS2" not in setup.rates
    assert setup.vix == 25  # VIX = seed id 25 (R10-3 applied)
    assert setup.leaders == (2, 8, 9, 10, 11, 12, 13)  # leaders-v1 (NVDA AAPL MSFT ... TSLA)
    assert set(setup.sectors) == {"SMH", "XLK", "XLF", "XLE", "XLU", "XLP", "XLY", "XLV", "XLI"}
    assert 2 in setup.members and 21 not in setup.members  # stocks only (SPY is an ETF)


def test_services_read_real_shapes_end_to_end() -> None:
    hub = FakeHub(bars_cache={"NVDA": series("NVDA", 2, [100.0 + i for i in range(30)],
                                             PriceAdjustment.SPLIT)})  # fmt: skip
    s = build_services(live_research_repositories(hub), auth_store="IN_MEMORY_NON_PRODUCTION")
    from pqp.services.paging import PageRequest

    r = s.instruments.bars(2, Interval.D1, PageRequest(limit=50), as_of=NOW)
    assert r.value is not None and len(r.value) == 30
    assert s.instruments.bars(2, Interval.H1, PageRequest(limit=50), as_of=NOW).value in (None, [])


def test_dataset_excludes_the_forming_session_and_dedupes() -> None:
    """R9 audit F-2 / F-3: a bar whose session has not closed is NOT a final close; a repeated
    bar start keeps one row."""
    s = series("NVDA", 2, [10.0 + i for i in range(70)], PriceAdjustment.SPLIT)
    dup = s.bars[-1]
    s = BarSeries(s.source, 2, "NVDA", Interval.D1, PriceAdjustment.SPLIT, "USD",
                  FeedType.HISTORICAL, TimestampBasis.VENDOR_SESSION_DATE, "test",
                  (*s.bars, dup), ())  # fmt: skip
    last_day = CAL.local_date(dup.bar_start_ts)
    during = CAL.session(last_day).regular_close - timedelta(hours=1)  # type: ignore[union-attr]
    hub = FakeHub(bars_cache={"NVDA": s}, actions_cache={"NVDA": ()}, actions_checked_at=NOW,
                  clock=lambda: during)  # fmt: skip
    ds = live_research_repositories(hub).backtest_data.get()
    assert ds is not None
    sessions_ = [b.session for b in ds.bars]
    assert last_day not in sessions_ and len(sessions_) == len(set(sessions_)) == 69
    assert all(sig.observation_date < last_day for sig in ds.signals)
    hub.clock = lambda: NOW
    assert len(live_research_repositories(hub).backtest_data.get().bars) == 70  # type: ignore[union-attr]


def test_actions_carry_time_basis_and_dividends_are_restated_per_raw_share() -> None:
    days = sessions(80)
    split_day, div_day = days[50], days[20]
    acts = (CorporateAction(source="yahoo", source_ts=NOW, received_at=NOW, instrument_id=2,
                            ex_date=split_day, action_type=CorporateActionType.SPLIT,
                            split_ratio=Decimal(4)),
            CorporateAction(source="yahoo", source_ts=NOW, received_at=NOW, instrument_id=2,
                            ex_date=div_day, action_type=CorporateActionType.CASH_DIVIDEND,
                            cash_amount=Decimal("0.25")))  # fmt: skip
    hub = FakeHub(bars_cache={"NVDA": series("NVDA", 2, [50.0] * 80, PriceAdjustment.SPLIT)},
                  actions_cache={"NVDA": acts}, actions_checked_at=NOW)  # fmt: skip
    repos = live_research_repositories(hub)
    ds = repos.backtest_data.get()
    assert ds is not None
    by_kind = {a.kind: a for a in ds.actions}
    assert by_kind["DIVIDEND"].value == pytest.approx(1.0)  # 0.25 split-adjusted x 4 = raw
    for a in ds.actions:
        assert a.known_at_basis == "EX_DATE_OPEN_UPPER_BOUND" and a.announced_at is None
        assert a.known_at == CAL.session(a.ex_date).regular_open  # type: ignore[union-attr]
    # split dates reach the factor layer (intraday basis check)
    assert repos.prices.get_series(2, Interval.D1).split_dates == (split_day,)  # type: ignore[union-attr]
