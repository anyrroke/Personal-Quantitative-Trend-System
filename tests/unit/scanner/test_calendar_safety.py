"""R-1.1 trading-calendar safety (SYNTHETIC TEST DATA built on each exchange's own calendar).

Each instrument is evaluated on the calendar configured for its exchange / market; unmapped
markets, unknown calendars and calendars with intraday breaks are refused explicitly
(UNSUPPORTED_CALENDAR) and never fall back to NYSE.
"""

import json
from datetime import UTC, date, datetime, timedelta

import pytest

from pqp.calendar import get_calendar
from pqp.core.enums import AssetType, Interval, PriceAdjustment
from pqp.factors import BarPoint, FactorInput, PriceSeries, evaluate
from pqp.scanner import InMemoryBarSource, Scanner, ScanResult, StockStatus, to_json
from tests.unit.factors.synthetic import path_from_returns, random_returns

FIXED = {"scan_id": "cal-test", "created_at": datetime(2026, 11, 14, tzinfo=UTC)}
CALS = {"US": "NYSE", "GB": "LSE"}
INTERVALS = (Interval.H1, Interval.D1)
LAST = date(2026, 11, 27)  # NYSE early close (13:00 ET); LSE normal day
AS_OF = datetime(2026, 11, 27, 22, 0, tzinfo=UTC)  # after both closes


def series(code: str, interval: Interval, n: int, last: date, symbol: str, seed: int,
           market_label: str) -> PriceSeries:  # fmt: skip
    cal = get_calendar(code)
    sessions = cal.sessions(last - timedelta(days=n * 3 + 60), last)
    stamps: list[datetime] = []
    if interval is Interval.D1:
        stamps = [s.regular_open for s in sessions][-n:]
    else:
        for s in sessions:
            grid = cal.expected_bar_starts(interval, s.regular_open, s.regular_close)
            stamps.extend(t.to_pydatetime() for t in grid)
        stamps = stamps[-n:]
    scale = 1 if interval is Interval.D1 else 8
    ohlc = path_from_returns(random_returns(n, 0.001 / scale, 0.01 / scale**0.5, seed))
    bars = tuple(
        BarPoint(t, o, h, lo, c, 1e6 / scale) for t, (o, h, lo, c) in zip(stamps, ohlc, strict=True)
    )
    return PriceSeries(seed, symbol, AssetType.STOCK, interval, PriceAdjustment.SPLIT,
                       f"SYNTHETIC-{market_label}", bars,
                       manifest_id=f"SYN-{symbol}-{interval.value}")  # fmt: skip


def instrument(code: str, symbol: str, seed: int, market: str) -> dict[Interval, PriceSeries]:
    return {
        Interval.D1: series(code, Interval.D1, 300, LAST, symbol, seed, market),
        Interval.H1: series(code, Interval.H1, 200, LAST, symbol, seed + 1, market),
    }


@pytest.fixture(scope="module")
def source() -> InMemoryBarSource:
    data = {
        ("US", "ZZUSA"): instrument("NYSE", "ZZUSA", 11, "US"),
        ("GB", "ZZGBA"): instrument("LSE", "ZZGBA", 21, "GB"),
        ("JP", "ZZJPA"): instrument("NYSE", "ZZJPA", 31, "JP"),  # data present, calendar not usable
    }
    return InMemoryBarSource(data)


def scan(source: InMemoryBarSource, universe: list[object], calendars: dict[str, str] | None,
         as_of: datetime = AS_OF) -> ScanResult:  # fmt: skip
    return Scanner(source, intervals=INTERVALS, calendars=calendars).scan(universe, as_of, **FIXED)  # type: ignore[arg-type]


def stock(r: ScanResult, market: str, symbol: str):  # type: ignore[no-untyped-def]
    return next(s for s in r.stocks if s.market == market and s.symbol == symbol)


MIXED = ["ZZUSA", {"symbol": "ZZGBA", "market": "GB", "exchange": "XLON"},
         {"symbol": "ZZJPA", "market": "JP"}]  # fmt: skip


# 1 + 2 + 10: NYSE normal, second market on its own calendar, nothing silently on NYSE
def test_each_market_uses_its_own_calendar(source: InMemoryBarSource) -> None:
    r = scan(source, MIXED, CALS)
    us, gb = stock(r, "US", "ZZUSA"), stock(r, "GB", "ZZGBA")
    assert us.status is gb.status is StockStatus.SUCCESS
    assert us.calendar_code == "NYSE" and gb.calendar_code == "LSE"
    assert us.dual is not None and gb.dual is not None
    assert us.dual.calendar.code == "NYSE" and gb.dual.calendar.code == "LSE"
    assert us.dual.calendar.sessions_sha256 != gb.dual.calendar.sessions_sha256
    assert r.calendar_groups == {"LSE": ("GB:ZZGBA",), "NYSE": ("US:ZZUSA",)}


def test_exchange_mapping_takes_precedence_over_market(source: InMemoryBarSource) -> None:
    r = scan(source, MIXED, {"US": "NYSE", "XLON": "LSE"})  # only the MIC is mapped
    assert stock(r, "GB", "ZZGBA").calendar_code == "LSE"


# 3 + 7: unsupported markets are refused explicitly, not loaded and not ranked
@pytest.mark.parametrize(("calendars", "reason"), [
    (CALS, "no trading calendar configured for market JP"),
    ({**CALS, "JP": "XTKS"}, "calendar XTKS has intraday breaks"),
    ({**CALS, "JP": "NOT_A_CALENDAR"}, "unknown trading calendar 'NOT_A_CALENDAR'"),
])  # fmt: skip
def test_unsupported_calendar_is_refused(source: InMemoryBarSource, calendars: dict[str, str],
                                         reason: str) -> None:  # fmt: skip
    source.calls.clear()
    r = scan(source, MIXED, calendars)
    jp = stock(r, "JP", "ZZJPA")
    assert jp.status is StockStatus.UNSUPPORTED_CALENDAR and reason in (jp.error or "")
    assert jp.calendar_code is None and jp.dual is None and jp.quadrant is None
    assert not any(m == "JP" for m, _, _ in source.calls)  # no data read for it
    ranked = {(e.market, e.symbol) for e in (*r.momentum_ranking, *r.safety_ranking)}
    assert ("JP", "ZZJPA") not in ranked and len(ranked) == 2
    assert r.unsupported_count == 1 and r.lists["unsupported_calendar"] == ("JP:ZZJPA",)
    assert r.quadrant_distribution["UNSUPPORTED_CALENDAR"] == 1
    assert r.parameters["markets"] == {"supported": ["GB", "US"], "unsupported": ["JP"]}
    assert r.success_count + r.rejected_count + r.error_count + r.unsupported_count == 3


def test_default_configuration_refuses_non_us_markets(source: InMemoryBarSource) -> None:
    r = scan(source, MIXED, None)  # default: US -> NYSE only
    assert stock(r, "GB", "ZZGBA").status is StockStatus.UNSUPPORTED_CALENDAR
    assert stock(r, "US", "ZZUSA").calendar_code == "NYSE"


# 4: holidays of one market do not leak into another
def test_holidays_are_independent(source: InMemoryBarSource) -> None:
    lse, nyse = get_calendar("LSE"), get_calendar("NYSE")
    thanksgiving, uk_holiday = date(2026, 11, 26), date(2026, 8, 31)
    assert lse.is_trading_day(thanksgiving) and not nyse.is_trading_day(thanksgiving)
    assert nyse.is_trading_day(uk_holiday) and not lse.is_trading_day(uk_holiday)
    r = scan(source, MIXED, CALS)
    for market, sym, has_day, lacks_day in (("GB", "ZZGBA", thanksgiving, uk_holiday),
                                            ("US", "ZZUSA", uk_holiday, thanksgiving)):  # fmt: skip
        st = stock(r, market, sym)
        q = st.dual.momentum.periods[Interval.D1].quality  # type: ignore[union-attr]
        assert q.gap_ratio == 0.0 and q.lag == 0 and q.excluded["OFF_GRID"] == 0
        days = {b.ts.date() for b in source.series[(market, sym)][Interval.D1].bars}
        assert has_day in days and lacks_day not in days  # each feed follows its own holidays
    # counterfactual: the same LSE feed forced onto NYSE would lose bars as off-grid
    forced = scan(source, [{"symbol": "ZZGBA", "market": "GB"}], {"GB": "NYSE"})
    q = forced.stocks[0].dual.momentum.periods[Interval.D1].quality  # type: ignore[union-attr]
    assert q.excluded["OFF_GRID"] > 0


# 5: trading sessions do not leak either (London 08:00-16:30 vs New York 09:30-16:00)
def test_intraday_sessions_are_independent(source: InMemoryBarSource) -> None:
    r = scan(source, MIXED, CALS)
    for market, sym in (("GB", "ZZGBA"), ("US", "ZZUSA")):
        q = stock(r, market, sym).dual.momentum.periods[Interval.H1].quality  # type: ignore[union-attr]
        assert q.excluded["OFF_GRID"] == 0 and q.gap_ratio == 0.0 and q.lag == 0
        assert q.excluded["EXTENDED_HOURS"] == 0


# 6: evaluation time and bar completeness per calendar
def test_bar_completeness_follows_each_calendar(source: InMemoryBarSource) -> None:
    as_of = datetime(2026, 11, 27, 17, 0, tzinfo=UTC)  # London closed 16:30 UTC; NY open
    r = scan(source, MIXED, CALS, as_of=as_of)
    gb = stock(r, "GB", "ZZGBA").dual.momentum.periods[Interval.D1].quality  # type: ignore[union-attr]
    us = stock(r, "US", "ZZUSA").dual.momentum.periods[Interval.D1].quality  # type: ignore[union-attr]
    assert gb.excluded["FORMING"] == 0 and gb.last_bar_ts.date() == LAST  # type: ignore[union-attr]
    assert us.excluded["FORMING"] == 1 and us.last_bar_ts.date() == date(2026, 11, 25)  # type: ignore[union-attr]
    assert gb.lag == 0 and us.lag == 0


# 8: a single-market scan is unchanged by the new calendar handling
def test_single_market_results_unchanged(source: InMemoryBarSource) -> None:
    default = scan(source, ["ZZUSA"], None)
    explicit = scan(source, ["ZZUSA"], {"US": "NYSE"})
    a, b = json.loads(to_json(default)), json.loads(to_json(explicit))
    assert a["stocks"] == b["stocks"]
    direct = evaluate(FactorInput(as_of=AS_OF, series=source.series[("US", "ZZUSA")],
                                  calendar_code="NYSE"))  # fmt: skip
    assert default.stocks[0].dual == direct


# 9: the JSON report records the calendars
def test_json_records_calendars(source: InMemoryBarSource) -> None:
    r = scan(source, MIXED, CALS)
    doc = json.loads(to_json(r))
    by = {(s["market"], s["symbol"]): s for s in doc["stocks"]}
    assert by[("GB", "ZZGBA")]["calendar_code"] == "LSE"
    assert by[("GB", "ZZGBA")]["dual"]["calendar"]["code"] == "LSE"
    assert by[("US", "ZZUSA")]["dual"]["calendar"]["code"] == "NYSE"
    assert by[("JP", "ZZJPA")]["status"] == "UNSUPPORTED_CALENDAR"
    assert doc["calendar_groups"] == {"LSE": ["GB:ZZGBA"], "NYSE": ["US:ZZUSA"]}
    assert doc["parameters"]["calendars"] == {"GB": "LSE", "US": "NYSE"}
    assert doc["unsupported_count"] == 1
    assert {c["package"] for c in doc["versions"]["calendar"]} == {"pandas-market-calendars"}


def test_calendar_break_detection() -> None:
    assert get_calendar("XTKS").has_breaks and get_calendar("XHKG").has_breaks
    assert not get_calendar("NYSE").has_breaks and not get_calendar("LSE").has_breaks
