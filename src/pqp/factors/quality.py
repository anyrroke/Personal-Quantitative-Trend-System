"""Step 3: data quality and trading-calendar alignment (spec v1.1 section A, v1.2 C7/C11).

Uses only the pure-computation `pqp.calendar`. Bars are never interpolated or filled.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from functools import cache
from importlib.metadata import PackageNotFoundError, version

from pqp.calendar import ExchangeCalendar, get_calendar
from pqp.core.asset_profiles import profile_for
from pqp.core.enums import Interval, MarketSession, PriceAdjustment
from pqp.core.models.session import TradingSession
from pqp.factors.params import QualityParams
from pqp.factors.types import BarPoint, CalendarInfo, FactorStatus, PeriodQuality, PriceSeries
from pqp.factors.validation import validate_bars

CALENDAR_PACKAGE = "pandas-market-calendars"
CALENDAR_ENGINE = "exchange-calendars"


@dataclass(frozen=True, slots=True)
class Prepared:
    """Valid, final, complete, on-grid bars of one period plus their grid positions."""

    interval: Interval
    bars: tuple[BarPoint, ...]
    grid_pos: tuple[int, ...]  # position of each bar on the expected grid
    session_date: tuple[date, ...]
    session_first: tuple[bool, ...]  # previous kept bar belongs to another session (or none)
    slot_minutes: tuple[int, ...]  # minutes since the session's regular open (intraday)
    quality: PeriodQuality
    sessions: tuple[date, ...]  # sessions covered by the grid

    @property
    def usable(self) -> bool:
        return self.quality.status is FactorStatus.OK and bool(self.bars)

    def back(self, k: int, i: int | None = None) -> int | None:
        """Index of the last kept bar whose grid position is <= grid_pos[i] - k (spec A5)."""
        i = len(self.bars) - 1 if i is None else i
        target = self.grid_pos[i] - k
        j = i
        while j >= 0 and self.grid_pos[j] > target:
            j -= 1
        return j if j >= 0 else None


def _empty_quality(
    interval: Interval, status: FactorStatus, excluded: Mapping[str, int]
) -> PeriodQuality:
    return PeriodQuality(interval, status, 0, None, 0.0, None, 1.0, 1.0, 1.0, 1.0, 1.0, excluded)


def _empty(interval: Interval, status: FactorStatus, excluded: Mapping[str, int]) -> Prepared:
    q = _empty_quality(interval, status, excluded)
    return Prepared(interval, (), (), (), (), (), q, ())


def _session(cal: ExchangeCalendar, ts: datetime) -> TradingSession | None:
    return cal.session(cal.local_date(ts))


def _bar_end(interval: Interval, bar_ts: datetime, s: TradingSession) -> datetime:
    if interval.is_intraday:
        return min(bar_ts + interval.duration, s.regular_close)
    return s.regular_close


def prepare(
    series: PriceSeries | None,
    interval: Interval,
    as_of: datetime,
    cal: ExchangeCalendar,
    max_lag: int,
    window_sessions: int,
    params: QualityParams,
) -> Prepared:
    """Daily or intraday preparation. `window_sessions` bounds the gap-ratio window."""
    if interval is Interval.W1:
        raise ValueError("weekly bars are aggregated from daily bars (aggregate_weekly)")
    if series is None or not series.bars:
        return _empty(interval, FactorStatus.MISSING, {})
    v = validate_bars(series)
    excluded: dict[str, int] = {f"admission:{k}": n for k, n in sorted(series.excluded.items())}
    excluded.update(INVALID=v.invalid, DUPLICATE=v.duplicate, PROVISIONAL=v.provisional)
    if interval.is_intraday:
        basis_ok = not _split_in_window(series, v.bars, cal)
    else:
        basis_ok = series.basis in (PriceAdjustment.SPLIT, PriceAdjustment.SPLIT_DIVIDEND) or (
            # R9: an instrument without corporate actions (an index) has no split to adjust for,
            # so its raw (NONE) levels ARE split-consistent; a stock / ETF still needs SPLIT+
            series.basis is PriceAdjustment.NONE
            and not profile_for(series.asset_type).has_corporate_actions
        )
    if not basis_ok:
        return _empty(interval, FactorStatus.BASIS_INVALID, excluded)

    kept: list[tuple[BarPoint, TradingSession]] = []
    off_grid = extended = forming = 0
    session_grid: dict[date, frozenset[datetime]] = {}
    for bar in v.bars:
        s = _session(cal, bar.ts)
        if s is None:
            off_grid += 1
            continue
        if interval.is_intraday:
            state = cal.session_of(bar.ts)
            if state in (MarketSession.PRE, MarketSession.POST):
                extended += 1
                continue
            grid = session_grid.get(s.session_date)
            if grid is None:
                grid = frozenset(
                    t.to_pydatetime()
                    for t in cal.expected_bar_starts(interval, s.regular_open, s.regular_close)
                )
                session_grid[s.session_date] = grid
            if bar.ts not in grid:
                off_grid += 1
                continue
        elif bar.ts != s.regular_open:
            off_grid += 1
            continue
        if _bar_end(interval, bar.ts, s) > as_of:
            forming += 1
            continue
        kept.append((bar, s))
    excluded.update(OFF_GRID=off_grid, EXTENDED_HOURS=extended, FORMING=forming)
    if not kept:
        return _empty(interval, FactorStatus.MISSING, excluded)

    # expected grid from the first kept session to the last bar completed at as_of
    first_day = kept[0][1].session_date
    sessions = [s for s in cal.sessions(first_day, cal.local_date(as_of))]
    grid_points: list[datetime] = []
    if interval.is_intraday:
        idx = cal.expected_bar_starts(interval, sessions[0].regular_open, as_of)
        by_day = {s.session_date: s for s in sessions}
        for t in idx:
            ts = t.to_pydatetime()
            s = by_day.get(cal.local_date(ts))
            if s is not None and _bar_end(interval, ts, s) <= as_of:
                grid_points.append(ts)
    else:
        grid_points = [s.regular_open for s in sessions if s.regular_close <= as_of]
    position = {ts: i for i, ts in enumerate(grid_points)}
    bars = tuple(b for b, _ in kept)
    grid_pos = tuple(position[b.ts] for b in bars)
    day = tuple(s.session_date for _, s in kept)
    # intraday: a session's first kept bar (its return spans the night); daily: only bar 0
    first_flags = tuple(
        i == 0 or (interval.is_intraday and day[i] != day[i - 1]) for i in range(len(bars))
    )
    slots = tuple(
        int((b.ts - s.regular_open).total_seconds() // 60) if interval.is_intraday else 0
        for b, s in kept
    )

    lag = len(grid_points) - 1 - grid_pos[-1]
    window_start_day = _window_start(sessions, day[-1], window_sessions)
    window_start = max(window_start_day, bars[0].ts)  # only gaps after the first kept bar
    window = [p for p in grid_points[: grid_pos[-1] + 1] if p >= window_start]
    present = sum(1 for b in bars if b.ts >= window_start)
    gap = 1.0 - present / len(window) if window else 0.0
    total = len(series.bars)
    q = PeriodQuality(
        interval=interval,
        status=FactorStatus.OK,
        bars_used=len(bars),
        last_bar_ts=bars[-1].ts,
        gap_ratio=gap,
        lag=lag,
        q_gap=1.0 if gap <= params.gap_free else 1.0 - gap,
        q_out=1.0,
        q_fresh=1.0 if lag == 0 else params.lag_factor,
        q_grid=1.0 - off_grid / (len(bars) + off_grid),
        q_valid=1.0 - (v.invalid + v.duplicate) / total,
        excluded=excluded,
    )
    if lag > max_lag:
        q = replace(q, status=FactorStatus.STALE)
    elif gap > params.gap_max:
        q = replace(q, status=FactorStatus.GAPPY)
    return Prepared(
        interval,
        bars,
        grid_pos,
        day,
        first_flags,
        slots,
        q,
        tuple(s.session_date for s in sessions),
    )


def _window_start(sessions: list[TradingSession], last_day: date, count: int) -> datetime:
    days = [s for s in sessions if s.session_date <= last_day]
    return days[max(0, len(days) - count)].regular_open


def _split_in_window(series: PriceSeries, bars: Iterable[BarPoint], cal: ExchangeCalendar) -> bool:
    days = [cal.local_date(b.ts) for b in bars]
    if not days or not series.split_dates:
        return False
    lo, hi = min(days), max(days)
    return any(lo < d <= hi for d in series.split_dates)


def aggregate_weekly(
    daily: Prepared, as_of: datetime, cal: ExchangeCalendar, max_lag: int, window: int,
    params: QualityParams,
) -> Prepared:  # fmt: skip
    """Weekly bars from the prepared daily bars; only complete weeks are kept (spec A2)."""
    if not daily.bars:
        return _empty(Interval.W1, daily.quality.status, daily.quality.excluded)
    if daily.quality.status is FactorStatus.BASIS_INVALID:
        return _empty(Interval.W1, FactorStatus.BASIS_INVALID, daily.quality.excluded)
    groups: dict[datetime, list[int]] = {}
    for i, d in enumerate(daily.session_date):
        start = cal.period_bar_start(Interval.W1, d)
        assert start is not None
        groups.setdefault(start, []).append(i)

    expected: list[datetime] = []  # weeks fully completed at as_of
    first_monday = _monday(daily.session_date[0])
    week = first_monday
    while week <= cal.local_date(as_of):
        ss = cal.sessions(week, week + timedelta(days=6))
        if ss and ss[-1].regular_close <= as_of:
            expected.append(ss[0].regular_open)
        week += timedelta(days=7)

    bars: list[BarPoint] = []
    dates: list[date] = []
    incomplete = 0
    for start in sorted(groups):
        idx = groups[start]
        d0 = daily.session_date[idx[0]]
        ss = cal.sessions(_monday(d0), _monday(d0) + timedelta(days=6))
        if len(idx) != len(ss) or ss[-1].regular_close > as_of:
            incomplete += 1
            continue
        part = [daily.bars[i] for i in idx]
        vols = [b.volume for b in part]
        bars.append(
            BarPoint(
                ts=start,
                open=part[0].open,
                high=max(b.high for b in part),
                low=min(b.low for b in part),
                close=part[-1].close,
                volume=None if any(x is None for x in vols) else sum(x or 0.0 for x in vols),
            )
        )
        dates.append(ss[0].session_date)
    excluded = {**daily.quality.excluded, "INCOMPLETE_WEEK": incomplete}
    if not bars:
        return _empty(Interval.W1, FactorStatus.MISSING, excluded)
    position = {ts: i for i, ts in enumerate(expected)}
    grid_pos = tuple(position[b.ts] for b in bars)
    lag = len(expected) - 1 - grid_pos[-1]
    lo = max(0, grid_pos[-1] - window + 1)
    span = grid_pos[-1] - lo + 1
    present = sum(1 for p in grid_pos if p >= lo)
    gap = 1.0 - present / span
    dq = daily.quality
    q = PeriodQuality(
        interval=Interval.W1, status=FactorStatus.OK, bars_used=len(bars), last_bar_ts=bars[-1].ts,
        gap_ratio=gap, lag=lag, q_gap=1.0 if gap <= params.gap_free else 1.0 - gap, q_out=1.0,
        q_fresh=1.0 if lag == 0 else params.lag_factor, q_grid=dq.q_grid, q_valid=dq.q_valid,
        excluded=excluded,
    )  # fmt: skip
    if lag > max_lag:
        q = replace(q, status=FactorStatus.STALE)
    elif gap > params.gap_max:
        q = replace(q, status=FactorStatus.GAPPY)
    n = len(bars)
    return Prepared(
        Interval.W1, tuple(bars), grid_pos, tuple(dates), tuple(i == 0 for i in range(n)),
        (0,) * n, q, daily.sessions,
    )  # fmt: skip


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


# ---- calendar traceability (C11) ---------------------------------------------------------------


@cache
def _package_version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return "unknown"


def calendar_info(code: str, sessions: Iterable[date]) -> CalendarInfo:
    """Library versions plus a SHA-256 of the session table the evaluation relied on."""
    cal = get_calendar(code)
    days = sorted(set(sessions))
    digest = hashlib.sha256()
    if days:
        for s in cal.sessions(days[0], days[-1]):
            line = "|".join(
                str(x)
                for x in (
                    s.session_date.isoformat(),
                    s.pre_open.isoformat() if s.pre_open else "",
                    s.regular_open.isoformat(),
                    s.regular_close.isoformat(),
                    s.post_close.isoformat() if s.post_close else "",
                    int(s.is_early_close),
                )
            )
            digest.update(line.encode() + b"\n")
    return CalendarInfo(
        code=code,
        package=CALENDAR_PACKAGE,
        version=_package_version(CALENDAR_PACKAGE),
        engine=CALENDAR_ENGINE,
        engine_version=_package_version(CALENDAR_ENGINE),
        sessions_sha256=digest.hexdigest(),
        first_session=days[0] if days else None,
        last_session=days[-1] if days else None,
    )


def with_outlier_factor(p: Prepared, outlier: bool, factor: float) -> Prepared:
    if not outlier:
        return p
    flags = (*p.quality.flags, "OUTLIER_BAR")
    return replace(p, quality=replace(p.quality, q_out=factor, flags=flags))


def with_flag(p: Prepared, flag: str) -> Prepared:
    if flag in p.quality.flags:
        return p
    return replace(p, quality=replace(p.quality, flags=(*p.quality.flags, flag)))
