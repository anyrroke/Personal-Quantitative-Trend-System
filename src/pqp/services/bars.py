"""Point-in-time bar access: finality and known_at derived from the trading calendar.

A stored bar carries no finality flag. At a decision time `as_of`:
* a bar is FINAL only when its period has ended by as_of - for a daily bar: its session's
  regular close <= as_of (early closes included); for 1w / 1mo: the close of the last session
  of the period; for intraday: min(start + length, regular close) inside the regular session.
  A bar on no session can never be shown final (fail closed);
* known_at of a final bar = its period close, or the stored known_at if that is later (a
  revision published later is not known earlier);
* bars that start after as_of, or whose stored known_at is after as_of, are not visible.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from pqp.calendar import ExchangeCalendar, get_calendar
from pqp.core.enums import Interval
from pqp.factors.types import BarPoint, PriceSeries
from pqp.portfolio.contract import PricePoint
from pqp.services.repositories import (
    BarSeries,
    InstrumentRecord,
    InstrumentRepository,
    PriceBarRepository,
    StoredBar,
)

PERIOD_INTERVALS: tuple[Interval, ...] = (
    Interval.M5,
    Interval.M15,
    Interval.H1,
    Interval.D1,
    Interval.W1,
)


def period_close(interval: Interval, ts: datetime, cal: ExchangeCalendar) -> datetime | None:
    """When the bar starting at `ts` is complete; None when that cannot be shown. A bar whose
    start is not on the calendar bar grid (e.g. a daily bar stamped 00:00 UTC instead of the
    regular open) can never be shown complete (fail closed)."""
    d = cal.local_date(ts)
    if interval.is_intraday:
        s = cal.session(d)
        if s is None:
            return None
        segments = [(s.regular_open, s.regular_close)]
        if s.pre_open is not None:
            segments.append((s.pre_open, s.regular_open))
        if s.post_close is not None:
            segments.append((s.regular_close, s.post_close))
        for start, stop in segments:
            if start <= ts < stop and (ts - start) % interval.duration == timedelta(0):
                end = min(ts + interval.duration, stop)
                return end if end > ts else None
        return None
    if cal.period_bar_start(interval, d) != ts:
        return None  # off the 1d / 1w / 1mo grid
    if interval is Interval.D1:
        s = cal.session(d)
        return s.regular_close if s is not None else None
    if interval is Interval.W1:
        first = d - timedelta(days=d.weekday())
        last = first + timedelta(days=6)
    else:  # 1mo
        first = d.replace(day=1)
        last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    sessions = cal.sessions(first, last)
    close = sessions[-1].regular_close if sessions else None
    return close if close is not None and close > ts else None


@dataclass(frozen=True, slots=True)
class PitBar:
    bar: StoredBar
    is_final: bool
    known_at: datetime  # final: period close (or later stored known_at); open: first seen
    session: date


def visible_bars(series: BarSeries, as_of: datetime, cal: ExchangeCalendar) -> list[PitBar]:
    """Bars visible at as_of, oldest first, with derived finality."""
    out: list[PitBar] = []
    for b in series.bars:
        if b.ts.utcoffset() is None or (b.known_at is not None and b.known_at.utcoffset() is None):
            continue  # a naive timestamp can never be placed in time (fail closed)
        if b.ts > as_of or (b.known_at is not None and b.known_at > as_of):
            continue
        end = period_close(Interval(series.interval), b.ts, cal)
        final = end is not None and end <= as_of
        if final and end is not None:
            known = max(end, b.known_at) if b.known_at is not None else end
        else:
            known = b.known_at if b.known_at is not None else b.ts
        out.append(PitBar(b, final, known, cal.local_date(b.ts)))
    out.sort(key=lambda p: p.bar.ts)
    return out


def final_bars(series: BarSeries, as_of: datetime, cal: ExchangeCalendar) -> list[PitBar]:
    return [p for p in visible_bars(series, as_of, cal) if p.is_final]


def to_price_series(
    inst: InstrumentRecord, series: BarSeries, as_of: datetime, cal: ExchangeCalendar
) -> PriceSeries:
    bars = tuple(
        BarPoint(p.bar.ts, p.bar.open, p.bar.high, p.bar.low, p.bar.close, p.bar.volume, p.is_final)
        for p in visible_bars(series, as_of, cal)
    )
    return PriceSeries(
        inst.instrument_id,
        inst.symbol,
        inst.asset_type,
        Interval(series.interval),
        series.basis,
        series.source,
        bars,
        split_dates=tuple(series.split_dates),
    )


def to_price_points(
    series: BarSeries, as_of: datetime, cal: ExchangeCalendar
) -> tuple[PricePoint, ...]:
    """Phase 8 price points (daily). RR-06: is_final is derived here, fail-closed."""
    return tuple(
        PricePoint(
            p.session, p.bar.close, p.known_at, p.bar.high, p.bar.low, p.bar.volume, p.is_final
        )
        for p in visible_bars(series, as_of, cal)
    )


@dataclass(frozen=True, slots=True)
class LastClose:
    close: float
    previous: float | None
    session: date
    known_at: datetime

    @property
    def change_pct(self) -> float | None:
        if self.previous is None or self.previous <= 0:
            return None
        return (self.close / self.previous - 1) * 100  # contract: *_pct fields are in percent


class MarketDataAccess:
    """Instrument + bar lookups shared by the services (no computation beyond PIT rules)."""

    def __init__(
        self,
        instruments: InstrumentRepository,
        prices: PriceBarRepository,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.instruments = instruments
        self.prices = prices
        self._clock = clock

    def effective(self, as_of: datetime) -> datetime:
        """Finality is derived against min(as_of, now): a bar can never be final because a
        caller claimed a decision time later than the server clock."""
        return as_of if self._clock is None else min(as_of, self._clock())

    def is_configured(self) -> bool:
        return self.instruments.is_configured() and self.prices.is_configured()

    def instrument(self, instrument_id: int) -> InstrumentRecord | None:
        return self.instruments.get(instrument_id)

    def raw(self, instrument_id: int, interval: Interval) -> BarSeries | None:
        return self.prices.get_series(instrument_id, interval)

    def series(self, instrument_id: int, interval: Interval, as_of: datetime) -> PriceSeries | None:
        inst = self.instruments.get(instrument_id)
        raw = self.prices.get_series(instrument_id, interval)
        if inst is None or raw is None:
            return None
        return to_price_series(inst, raw, self.effective(as_of), get_calendar(inst.calendar_code))

    def series_map(
        self,
        inst: InstrumentRecord,
        as_of: datetime,
        intervals: Sequence[Interval] = PERIOD_INTERVALS,
    ) -> tuple[dict[Interval, PriceSeries], list[BarSeries]]:
        cal = get_calendar(inst.calendar_code)
        out: dict[Interval, PriceSeries] = {}
        raws: list[BarSeries] = []
        for i in intervals:
            raw = self.prices.get_series(inst.instrument_id, i)
            if raw is not None:
                out[i] = to_price_series(inst, raw, self.effective(as_of), cal)
                raws.append(raw)
        return out, raws

    def last_close(self, inst: InstrumentRecord, as_of: datetime) -> LastClose | None:
        raw = self.prices.get_series(inst.instrument_id, Interval.D1)
        if raw is None:
            return None
        done = final_bars(raw, self.effective(as_of), get_calendar(inst.calendar_code))
        if not done:
            return None
        prev = done[-2].bar.close if len(done) >= 2 else None
        return LastClose(done[-1].bar.close, prev, done[-1].session, done[-1].known_at)
