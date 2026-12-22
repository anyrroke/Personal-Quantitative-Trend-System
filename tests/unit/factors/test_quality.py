"""Step 3: calendar alignment and data quality (synthetic test data)."""

from dataclasses import replace
from datetime import date, timedelta

from pqp.calendar import get_calendar
from pqp.core.enums import Interval, MarketSession, PriceAdjustment
from pqp.factors.params import QualityParams
from pqp.factors.quality import aggregate_weekly, calendar_info, prepare
from pqp.factors.types import BarPoint, FactorStatus
from tests.unit.factors.synthetic import (
    AS_OF,
    AS_OF_DAY,
    after_close,
    daily_series,
    intraday_series,
    path_from_returns,
    random_returns,
)

CAL = get_calendar("NYSE")
QP = QualityParams()


def daily(n: int = 300, last: date = AS_OF_DAY) -> object:
    return daily_series(path_from_returns(random_returns(n, 0.0005, 0.01, 1)), last)


def test_daily_alignment_lag_and_fresh_quality() -> None:
    p = prepare(daily(), Interval.D1, AS_OF, CAL, 1, 270, QP)  # type: ignore[arg-type]
    assert p.usable and p.quality.lag == 0 and p.quality.gap_ratio == 0.0
    assert p.quality.q == 1.0 and len(p.bars) == 300 and p.grid_pos[-1] == 299


def test_daily_staleness_by_trading_sessions() -> None:
    s = daily(last=date(2026, 11, 12))  # one session behind as_of
    p = prepare(s, Interval.D1, AS_OF, CAL, 1, 270, QP)  # type: ignore[arg-type]
    assert p.quality.lag == 1 and p.quality.q_fresh == 0.9 and p.usable
    s2 = daily(last=date(2026, 11, 11))
    p2 = prepare(s2, Interval.D1, AS_OF, CAL, 1, 270, QP)  # type: ignore[arg-type]
    assert p2.quality.status is FactorStatus.STALE


def test_forming_bar_is_never_used() -> None:
    s = daily()
    during = CAL.session(AS_OF_DAY).regular_close - timedelta(hours=1)  # type: ignore[union-attr]
    p = prepare(s, Interval.D1, during, CAL, 1, 270, QP)  # type: ignore[arg-type]
    assert p.quality.excluded["FORMING"] == 1
    assert p.bars[-1].ts < CAL.session(AS_OF_DAY).regular_open  # type: ignore[union-attr]
    assert p.quality.lag == 0  # the previous session is the latest completed one


def test_gaps_reduce_quality_and_too_many_gaps_mark_gappy() -> None:
    s = daily()
    bars = list(s.bars)  # type: ignore[attr-defined]
    few = tuple(b for i, b in enumerate(bars) if i % 25 != 3)  # ~4% missing
    p = prepare(replace(s, bars=few), Interval.D1, AS_OF, CAL, 1, 270, QP)  # type: ignore[type-var]
    assert 0 < p.quality.gap_ratio <= 0.05 and p.quality.q_gap == 1.0
    some = tuple(b for i, b in enumerate(bars) if i % 10 != 3)  # ~10% missing
    p = prepare(replace(s, bars=some), Interval.D1, AS_OF, CAL, 1, 270, QP)  # type: ignore[type-var]
    assert 0.05 < p.quality.gap_ratio <= 0.2 and p.quality.q_gap == 1 - p.quality.gap_ratio
    many = tuple(b for i, b in enumerate(bars) if i % 3 != 0)
    p = prepare(replace(s, bars=many), Interval.D1, AS_OF, CAL, 1, 270, QP)  # type: ignore[type-var]
    assert p.quality.status is FactorStatus.GAPPY


def test_back_lookup_uses_grid_positions() -> None:
    s = daily(30)
    bars = tuple(b for i, b in enumerate(s.bars) if i != 25)  # type: ignore[attr-defined]
    p = prepare(replace(s, bars=bars), Interval.D1, AS_OF, CAL, 1, 270, QP)  # type: ignore[type-var]
    # last bar is grid 29; 4 back is grid 25 (missing) -> falls back to grid 24
    j = p.back(4)
    assert j is not None and p.grid_pos[j] == 24


def test_basis_rules() -> None:
    s = replace(daily(), basis=PriceAdjustment.NONE)  # type: ignore[type-var]
    p = prepare(s, Interval.D1, AS_OF, CAL, 1, 270, QP)
    assert p.quality.status is FactorStatus.BASIS_INVALID
    intra = intraday_series(Interval.H1, path_from_returns([0.001] * 70), AS_OF_DAY)
    split = replace(intra, split_dates=(AS_OF_DAY,))
    p = prepare(split, Interval.H1, AS_OF, CAL, 1, 22, QP)
    assert p.quality.status is FactorStatus.BASIS_INVALID


def test_basis_raw_is_valid_only_without_corporate_actions() -> None:
    """R9: an index has no splits / dividends -> its raw (NONE) levels are split-consistent;
    a STOCK or ETF with raw prices stays BASIS_INVALID."""
    from pqp.core.enums import AssetType

    for at, ok in ((AssetType.INDEX, True), (AssetType.STOCK, False), (AssetType.ETF, False)):
        s = replace(daily(), basis=PriceAdjustment.NONE, asset_type=at)  # type: ignore[type-var]
        p = prepare(s, Interval.D1, AS_OF, CAL, 1, 270, QP)
        assert (p.quality.status is not FactorStatus.BASIS_INVALID) is ok, at


def test_intraday_regular_session_only_and_off_grid() -> None:
    s = intraday_series(Interval.M15, path_from_returns([0.0005] * 120), AS_OF_DAY)
    first = s.bars[0]
    opening = CAL.session(CAL.local_date(first.ts)).regular_open  # type: ignore[union-attr]
    pre = BarPoint(opening - timedelta(hours=1), 100, 101, 99, 100, 5, session=MarketSession.PRE)
    odd = BarPoint(first.ts + timedelta(minutes=7), 100, 101, 99, 100, 5)
    p = prepare(replace(s, bars=(pre, odd, *s.bars)), Interval.M15, AS_OF, CAL, 2, 11, QP)
    assert p.quality.excluded["EXTENDED_HOURS"] == 1 and p.quality.excluded["OFF_GRID"] == 1
    assert len(p.bars) == 120 and p.quality.q_grid == 1 - 1 / 121
    assert p.session_first[0] and sum(p.session_first) == 120 // 26 + 1


def test_early_close_is_not_a_gap() -> None:
    day = date(2026, 11, 27)  # 13:00 ET close
    s = intraday_series(Interval.H1, path_from_returns([0.001] * 30), day)
    p = prepare(s, Interval.H1, after_close(day), CAL, 1, 22, QP)
    assert p.quality.gap_ratio == 0.0 and p.quality.lag == 0
    last = CAL.session(day)
    assert last is not None and last.is_early_close
    assert p.bars[-1].ts == last.regular_open + timedelta(hours=3)  # 12:30 ET, 30-minute bar


def test_dst_week_hourly_bars_align_to_the_open() -> None:
    day = date(2026, 11, 2)  # first session after the US DST change
    s = intraday_series(Interval.H1, path_from_returns([0.001] * 21), day)
    p = prepare(s, Interval.H1, after_close(day), CAL, 1, 22, QP)
    assert p.quality.gap_ratio == 0.0 and set(p.slot_minutes) <= {0, 60, 120, 180, 240, 300, 360}
    utc_hours = {b.ts.hour for b in p.bars}
    assert 14 in utc_hours and 13 in utc_hours  # 09:30 ET is 14:30 UTC after, 13:30 UTC before


def test_intraday_after_close_is_not_stale() -> None:
    s = intraday_series(Interval.M5, path_from_returns([0.0002] * 200), AS_OF_DAY)
    p = prepare(s, Interval.M5, AS_OF + timedelta(hours=10), CAL, 2, 11, QP)
    assert p.quality.lag == 0 and p.usable


def test_weekly_aggregation_keeps_only_complete_weeks() -> None:
    s = daily(300)
    d = prepare(s, Interval.D1, AS_OF, CAL, 1, 600, QP)  # type: ignore[arg-type]
    w = aggregate_weekly(d, AS_OF, CAL, 1, 120, QP)
    assert w.usable and w.quality.lag == 0
    last_week = [b for b in d.bars if b.ts >= w.bars[-1].ts]
    assert w.bars[-1].close == last_week[-1].close
    assert w.bars[-1].high == max(b.high for b in last_week)
    assert w.bars[-1].volume == sum(b.volume or 0 for b in last_week)
    # Wednesday: the current week is not complete and must not be scored
    wed = after_close(date(2026, 11, 11))
    d2 = prepare(daily(300, date(2026, 11, 11)), Interval.D1, wed, CAL, 1, 600, QP)  # type: ignore[arg-type]
    w2 = aggregate_weekly(d2, wed, CAL, 1, 120, QP)
    assert w2.bars[-1].ts < CAL.session(date(2026, 11, 9)).regular_open  # type: ignore[union-attr]
    # the current (Wednesday) week plus the partial first week of the series
    assert w2.quality.excluded["INCOMPLETE_WEEK"] == 2 and w2.quality.lag == 0
    # a week missing one daily bar is incomplete
    holed = tuple(b for b in d.bars if b.ts != d.bars[-3].ts)
    d3 = prepare(replace(s, bars=holed), Interval.D1, AS_OF, CAL, 1, 600, QP)  # type: ignore[type-var]
    w3 = aggregate_weekly(d3, AS_OF, CAL, 1, 120, QP)
    assert w3.quality.lag == 1 and w3.quality.q_fresh == 0.9  # last complete week is one behind
    assert w3.quality.excluded["INCOMPLETE_WEEK"] == w.quality.excluded["INCOMPLETE_WEEK"] + 1


def test_calendar_info_records_versions_and_fingerprint() -> None:
    a = calendar_info("NYSE", [date(2026, 11, 2), date(2026, 11, 27)])
    b = calendar_info("NYSE", [date(2026, 11, 27), date(2026, 11, 2)])
    c = calendar_info("NYSE", [date(2026, 11, 2), date(2026, 11, 26)])
    assert a == b and a.sessions_sha256 != c.sessions_sha256
    assert a.package == "pandas-market-calendars" and a.version not in ("", "unknown")
    assert a.engine == "exchange-calendars" and a.engine_version not in ("", "unknown")


def test_r9_audit_admission_matrix() -> None:
    """R9 audit A: raw (NONE) is admitted ONLY for assets without corporate actions; split /
    split+dividend adjusted series are admitted for stocks and ETFs; an intraday window that
    contains a known split is refused whatever the asset type (raw intraday is not comparable
    across the split)."""
    from pqp.core.enums import AssetType

    cases = [
        (AssetType.INDEX, PriceAdjustment.NONE, True),  # SPX / NDX levels
        (AssetType.STOCK, PriceAdjustment.NONE, False),  # unadjusted stock
        (AssetType.ETF, PriceAdjustment.NONE, False),  # ETFs split and pay dividends
        (AssetType.ETF, PriceAdjustment.SPLIT, True),
        (AssetType.ETF, PriceAdjustment.SPLIT_DIVIDEND, True),
        (AssetType.STOCK, PriceAdjustment.SPLIT_DIVIDEND, True),
    ]
    for at, basis, ok in cases:
        s = replace(daily(), basis=basis, asset_type=at)  # type: ignore[type-var]
        got = prepare(s, Interval.D1, AS_OF, CAL, 1, 270, QP).quality.status
        assert (got is not FactorStatus.BASIS_INVALID) is ok, (at, basis, got)
    intra = intraday_series(Interval.H1, path_from_returns([0.001] * 70), AS_OF_DAY)
    for at in (AssetType.STOCK, AssetType.ETF):
        split = replace(intra, split_dates=(AS_OF_DAY,), asset_type=at)
        assert prepare(split, Interval.H1, AS_OF, CAL, 1, 22, QP).quality.status is (
            FactorStatus.BASIS_INVALID)
    outside = replace(intra, split_dates=(AS_OF_DAY - timedelta(days=60),))
    assert prepare(outside, Interval.H1, AS_OF, CAL, 1, 22, QP).quality.status is not (
        FactorStatus.BASIS_INVALID)  # split outside the window does not matter
