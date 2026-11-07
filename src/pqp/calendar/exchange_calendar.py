"""Exchange trading calendar: sessions, extended hours, DST, holidays, early closes.

This is the only module allowed to talk to pandas_market_calendars. Every timestamp it
accepts must be timezone-aware; every timestamp it returns is UTC.

Bar timestamp conventions (shared by all providers and quality checks):
* Intraday bars are labelled by their start time. With extended hours, each segment
  (pre / regular / post) is anchored to its own start, so regular-hours bars always align
  to the opening bell (e.g. 1h bars at 09:30, 10:30, ... ET) and the last bar of a
  segment may be shorter than the interval.
* 1d bars start at the regular open of their session.
* 1w / 1mo bars start at the regular open of the first session of the ISO week / month.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

import pandas as pd
import pandas_market_calendars as pmc

from pqp.core.enums import Interval, MarketSession

DEFAULT_CALENDAR = "NYSE"


@dataclass(frozen=True, slots=True)
class SessionTimes:
    """One trading session in UTC. Pre/post are None if the exchange has no extended hours."""

    session_date: date
    pre_open: datetime | None
    regular_open: datetime
    regular_close: datetime
    post_close: datetime | None
    is_early_close: bool

    @property
    def extended_open(self) -> datetime:
        return self.pre_open or self.regular_open

    @property
    def extended_close(self) -> datetime:
        return self.post_close or self.regular_close


def _require_aware(ts: datetime, name: str = "timestamp") -> datetime:
    if ts.tzinfo is None or ts.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware, got naive {ts!r}")
    return ts.astimezone(UTC)


class ExchangeCalendar:
    def __init__(self, code: str = DEFAULT_CALENDAR) -> None:
        if code not in pmc.get_calendar_names():
            raise ValueError(f"unknown exchange calendar {code!r}")
        self.code = code
        self._cal = pmc.get_calendar(code)
        self.tz = ZoneInfo(str(self._cal.tz))
        market_times = set(self._cal.market_times)
        self._has_pre = "pre" in market_times
        self._has_post = "post" in market_times
        self._sessions_by_year: dict[int, dict[date, SessionTimes]] = {}

    def __repr__(self) -> str:
        return f"ExchangeCalendar({self.code!r})"

    # ---- schedule ---------------------------------------------------------------------

    def _year(self, year: int) -> dict[date, SessionTimes]:
        cached = self._sessions_by_year.get(year)
        if cached is not None:
            return cached
        start_col = "pre" if self._has_pre else "market_open"
        end_col = "post" if self._has_post else "market_close"
        sched = self._cal.schedule(
            f"{year}-01-01", f"{year}-12-31", tz="UTC", start=start_col, end=end_col
        )
        early = set(self._cal.early_closes(sched).index)
        sessions: dict[date, SessionTimes] = {}
        for idx, row in sched.iterrows():
            d = idx.date()
            sessions[d] = SessionTimes(
                session_date=d,
                pre_open=row["pre"].to_pydatetime() if self._has_pre else None,
                regular_open=row["market_open"].to_pydatetime(),
                regular_close=row["market_close"].to_pydatetime(),
                post_close=row["post"].to_pydatetime() if self._has_post else None,
                is_early_close=idx in early,
            )
        self._sessions_by_year[year] = sessions
        return sessions

    def session(self, d: date) -> SessionTimes | None:
        """Session for an exchange-local date, or None if the exchange is closed."""
        return self._year(d.year).get(d)

    def sessions(self, start: date, end: date) -> list[SessionTimes]:
        """All sessions with start <= session_date <= end (exchange-local dates)."""
        out: list[SessionTimes] = []
        for year in range(start.year, end.year + 1):
            out.extend(s for d, s in sorted(self._year(year).items()) if start <= d <= end)
        return out

    def is_trading_day(self, d: date) -> bool:
        return self.session(d) is not None

    def is_early_close(self, d: date) -> bool:
        s = self.session(d)
        return s is not None and s.is_early_close

    def local_date(self, ts: datetime) -> date:
        return _require_aware(ts).astimezone(self.tz).date()

    # ---- point-in-time queries ----------------------------------------------------------

    def session_of(self, ts: datetime) -> MarketSession:
        """Which part of the trading day `ts` falls into (half-open intervals)."""
        ts = _require_aware(ts)
        s = self.session(self.local_date(ts))
        if s is None:
            return MarketSession.CLOSED
        if s.pre_open is not None and s.pre_open <= ts < s.regular_open:
            return MarketSession.PRE
        if s.regular_open <= ts < s.regular_close:
            return MarketSession.REGULAR
        if s.post_close is not None and s.regular_close <= ts < s.post_close:
            return MarketSession.POST
        return MarketSession.CLOSED

    def is_open(self, ts: datetime, extended: bool = False) -> bool:
        state = self.session_of(ts)
        if extended:
            return state in (MarketSession.PRE, MarketSession.REGULAR, MarketSession.POST)
        return state is MarketSession.REGULAR

    def next_open(self, ts: datetime, extended: bool = False, max_days: int = 30) -> datetime:
        """First session open strictly after `ts`."""
        ts = _require_aware(ts)
        d = self.local_date(ts)
        for _ in range(max_days):
            s = self.session(d)
            if s is not None:
                opening = s.extended_open if extended else s.regular_open
                if opening > ts:
                    return opening
            d += timedelta(days=1)
        raise LookupError(f"no {self.code} session within {max_days} days after {ts}")

    def previous_close(self, ts: datetime, extended: bool = False, max_days: int = 30) -> datetime:
        """Last session close at or before `ts`."""
        ts = _require_aware(ts)
        d = self.local_date(ts)
        for _ in range(max_days):
            s = self.session(d)
            if s is not None:
                closing = s.extended_close if extended else s.regular_close
                if closing <= ts:
                    return closing
            d -= timedelta(days=1)
        raise LookupError(f"no {self.code} session within {max_days} days before {ts}")

    # ---- bar grid -------------------------------------------------------------------------

    def period_bar_start(self, interval: Interval, d: date) -> datetime | None:
        """Start timestamp of the 1d/1w/1mo bar containing local date `d` (None if no session)."""
        if interval.is_intraday:
            raise ValueError("period_bar_start is only defined for 1d / 1w / 1mo")
        if interval is Interval.D1:
            s = self.session(d)
            return s.regular_open if s else None
        if interval is Interval.W1:
            first = d - timedelta(days=d.weekday())
            last = first + timedelta(days=6)
        else:
            first = d.replace(day=1)
            last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        sessions = self.sessions(first, last)
        return sessions[0].regular_open if sessions else None

    def expected_bar_starts(
        self,
        interval: Interval,
        start: datetime,
        end: datetime,
        extended: bool = False,
    ) -> pd.DatetimeIndex:
        """Bar start timestamps (UTC) a complete feed should contain, start <= ts < end."""
        start, end = _require_aware(start, "start"), _require_aware(end, "end")
        if end <= start:
            return pd.DatetimeIndex([], tz="UTC")
        sessions = self.sessions(self.local_date(start) - timedelta(days=1), self.local_date(end))
        stamps: list[datetime] = []
        if interval.is_intraday:
            step = interval.duration
            for s in sessions:
                segments = [(s.regular_open, s.regular_close)]
                if extended:
                    if s.pre_open is not None:
                        segments.insert(0, (s.pre_open, s.regular_open))
                    if s.post_close is not None:
                        segments.append((s.regular_close, s.post_close))
                for seg_start, seg_end in segments:
                    t = seg_start
                    while t < seg_end:
                        stamps.append(t)
                        t += step
        elif interval is Interval.D1:
            stamps = [s.regular_open for s in sessions]
        else:
            seen: set[tuple[int, int]] = set()
            for s in sessions:
                if interval is Interval.W1:
                    iso = s.session_date.isocalendar()
                    key = (iso.year, iso.week)
                else:
                    key = (s.session_date.year, s.session_date.month)
                if key not in seen:
                    seen.add(key)
                    stamps.append(s.regular_open)
        return pd.DatetimeIndex([t for t in stamps if start <= t < end], tz="UTC")


@lru_cache(maxsize=16)
def get_calendar(code: str = DEFAULT_CALENDAR) -> ExchangeCalendar:
    return ExchangeCalendar(code)
