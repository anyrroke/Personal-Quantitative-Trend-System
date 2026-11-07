"""Expected values are published NYSE calendar facts for 2026 (not market data).

US DST 2026: starts 2026-03-08, ends 2026-11-01.
"""

from datetime import UTC, date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from pqp.calendar import ExchangeCalendar, get_calendar
from pqp.core.enums import Interval, MarketSession

ET = ZoneInfo("America/New_York")


@pytest.fixture(scope="module")
def nyse() -> ExchangeCalendar:
    return get_calendar("NYSE")


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def et(*args: int) -> datetime:
    return datetime(*args, tzinfo=ET)


# ---- holidays & trading days ------------------------------------------------------------


@pytest.mark.parametrize(
    "holiday",
    [
        date(2026, 1, 1),  # New Year's Day
        date(2026, 1, 19),  # MLK Day
        date(2026, 2, 16),  # Presidents' Day
        date(2026, 4, 3),  # Good Friday
        date(2026, 5, 25),  # Memorial Day
        date(2026, 6, 19),  # Juneteenth
        date(2026, 7, 3),  # Independence Day observed (Jul 4 is Saturday)
        date(2026, 9, 7),  # Labor Day
        date(2026, 11, 26),  # Thanksgiving
        date(2026, 12, 25),  # Christmas
    ],
)
def test_holidays_are_closed(nyse: ExchangeCalendar, holiday: date) -> None:
    assert not nyse.is_trading_day(holiday)
    assert nyse.session(holiday) is None
    assert nyse.session_of(et(holiday.year, holiday.month, holiday.day, 11)) is MarketSession.CLOSED


def test_weekend_closed(nyse: ExchangeCalendar) -> None:
    assert not nyse.is_trading_day(date(2026, 11, 7))  # Saturday
    assert not nyse.is_trading_day(date(2026, 11, 8))  # Sunday


def test_2026_trading_day_count(nyse: ExchangeCalendar) -> None:
    assert len(nyse.sessions(date(2026, 1, 1), date(2026, 12, 31))) == 251


# ---- DST ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("d", "pre", "open_", "close", "post"),
    [
        # Winter (EST, UTC-5)
        (
            date(2026, 3, 6),
            utc(2026, 3, 6, 9),
            utc(2026, 3, 6, 14, 30),
            utc(2026, 3, 6, 21),
            utc(2026, 3, 7, 1),
        ),
        # First session after DST starts (EDT, UTC-4)
        (
            date(2026, 3, 9),
            utc(2026, 3, 9, 8),
            utc(2026, 3, 9, 13, 30),
            utc(2026, 3, 9, 20),
            utc(2026, 3, 10),
        ),
        # Last session before DST ends
        (
            date(2026, 10, 30),
            utc(2026, 10, 30, 8),
            utc(2026, 10, 30, 13, 30),
            utc(2026, 10, 30, 20),
            utc(2026, 10, 31),
        ),
        # First session after DST ends
        (
            date(2026, 11, 2),
            utc(2026, 11, 2, 9),
            utc(2026, 11, 2, 14, 30),
            utc(2026, 11, 2, 21),
            utc(2026, 11, 3, 1),
        ),
    ],
)
def test_session_times_across_dst(
    nyse: ExchangeCalendar, d: date, pre: datetime, open_: datetime, close: datetime, post: datetime
) -> None:
    s = nyse.session(d)
    assert s is not None
    assert (s.pre_open, s.regular_open, s.regular_close, s.post_close) == (pre, open_, close, post)
    assert not s.is_early_close
    # Local wall-clock times never change: 04:00 / 09:30 / 16:00 / 20:00 ET.
    assert [t.astimezone(ET).strftime("%H:%M") for t in (pre, open_, close, post)] == [
        "04:00",
        "09:30",
        "16:00",
        "20:00",
    ]


def test_returned_times_are_utc(nyse: ExchangeCalendar) -> None:
    s = nyse.session(date(2026, 6, 1))
    assert s is not None
    for t in (s.pre_open, s.regular_open, s.regular_close, s.post_close):
        assert t is not None
        assert t.utcoffset() == timedelta(0)


# ---- early closes ------------------------------------------------------------------------


@pytest.mark.parametrize("d", [date(2026, 11, 27), date(2026, 12, 24)])
def test_early_close(nyse: ExchangeCalendar, d: date) -> None:
    s = nyse.session(d)
    assert s is not None and s.is_early_close
    assert nyse.is_early_close(d)
    assert s.regular_close.astimezone(ET).strftime("%H:%M") == "13:00"
    assert s.post_close is not None
    assert s.post_close.astimezone(ET).strftime("%H:%M") == "17:00"


def test_session_of_on_early_close_day(nyse: ExchangeCalendar) -> None:
    assert nyse.session_of(et(2026, 11, 27, 12, 59)) is MarketSession.REGULAR
    assert nyse.session_of(et(2026, 11, 27, 13, 0)) is MarketSession.POST
    assert nyse.session_of(et(2026, 11, 27, 16, 59)) is MarketSession.POST
    assert nyse.session_of(et(2026, 11, 27, 17, 0)) is MarketSession.CLOSED


# ---- session_of boundaries -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("ts", "expected"),
    [
        (et(2026, 11, 5, 3, 59), MarketSession.CLOSED),
        (et(2026, 11, 5, 4, 0), MarketSession.PRE),
        (et(2026, 11, 5, 9, 29, 59), MarketSession.PRE),
        (et(2026, 11, 5, 9, 30), MarketSession.REGULAR),
        (et(2026, 11, 5, 15, 59, 59), MarketSession.REGULAR),
        (et(2026, 11, 5, 16, 0), MarketSession.POST),
        (et(2026, 11, 5, 19, 59, 59), MarketSession.POST),
        (et(2026, 11, 5, 20, 0), MarketSession.CLOSED),
    ],
)
def test_session_of_boundaries(
    nyse: ExchangeCalendar, ts: datetime, expected: MarketSession
) -> None:
    assert nyse.session_of(ts) is expected


def test_session_of_accepts_any_timezone(nyse: ExchangeCalendar) -> None:
    dubai = timezone(timedelta(hours=4))
    # 18:30 Dubai = 14:30 UTC = 09:30 EST on 2026-11-05
    assert nyse.session_of(datetime(2026, 11, 5, 18, 30, tzinfo=dubai)) is MarketSession.REGULAR


def test_is_open(nyse: ExchangeCalendar) -> None:
    pre = et(2026, 11, 5, 8)
    assert not nyse.is_open(pre)
    assert nyse.is_open(pre, extended=True)
    assert nyse.is_open(et(2026, 11, 5, 10))


@pytest.mark.parametrize("method", ["session_of", "local_date", "next_open", "previous_close"])
def test_naive_datetime_rejected(nyse: ExchangeCalendar, method: str) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        getattr(nyse, method)(datetime(2026, 11, 5, 10))  # noqa: DTZ001


def test_unknown_calendar() -> None:
    with pytest.raises(ValueError, match="unknown exchange calendar"):
        ExchangeCalendar("NOPE")


# ---- next_open / previous_close -------------------------------------------------------------


def test_next_open_skips_thanksgiving(nyse: ExchangeCalendar) -> None:
    ts = et(2026, 11, 25, 17)
    assert nyse.next_open(ts) == et(2026, 11, 27, 9, 30)
    assert nyse.next_open(ts, extended=True) == et(2026, 11, 27, 4, 0)


def test_next_open_over_weekend(nyse: ExchangeCalendar) -> None:
    assert nyse.next_open(et(2026, 11, 6, 16, 30)) == et(2026, 11, 9, 9, 30)


def test_next_open_is_strictly_after(nyse: ExchangeCalendar) -> None:
    assert nyse.next_open(et(2026, 11, 5, 9, 30)) == et(2026, 11, 6, 9, 30)


def test_previous_close(nyse: ExchangeCalendar) -> None:
    monday_morning = et(2026, 11, 9, 8)
    assert nyse.previous_close(monday_morning) == et(2026, 11, 6, 16)
    assert nyse.previous_close(monday_morning, extended=True) == et(2026, 11, 6, 20)
    # After an early close
    assert nyse.previous_close(et(2026, 11, 28, 12)) == et(2026, 11, 27, 13)


# ---- bar grid -------------------------------------------------------------------------------


def test_regular_1m_bars_full_day(nyse: ExchangeCalendar) -> None:
    bars = nyse.expected_bar_starts(Interval.M1, utc(2026, 11, 5), utc(2026, 11, 6))
    assert len(bars) == 390
    assert bars[0] == et(2026, 11, 5, 9, 30)
    assert bars[-1] == et(2026, 11, 5, 15, 59)
    assert str(bars.tz) == "UTC"


def test_extended_1m_bars_full_day(nyse: ExchangeCalendar) -> None:
    bars = nyse.expected_bar_starts(Interval.M1, et(2026, 11, 5), et(2026, 11, 6), extended=True)
    assert len(bars) == 16 * 60
    assert bars[0] == et(2026, 11, 5, 4, 0)
    assert bars[-1] == et(2026, 11, 5, 19, 59)


@pytest.mark.parametrize(
    ("interval", "regular_count"),
    [(Interval.M5, 78), (Interval.M15, 26), (Interval.H1, 7)],
)
def test_regular_bar_counts(nyse: ExchangeCalendar, interval: Interval, regular_count: int) -> None:
    bars = nyse.expected_bar_starts(interval, utc(2026, 11, 5), utc(2026, 11, 6))
    assert len(bars) == regular_count


def test_hourly_bars_anchor_on_open(nyse: ExchangeCalendar) -> None:
    bars = nyse.expected_bar_starts(Interval.H1, utc(2026, 11, 5), utc(2026, 11, 6))
    assert [b.astimezone(ET).strftime("%H:%M") for b in bars] == [
        "09:30", "10:30", "11:30", "12:30", "13:30", "14:30", "15:30",
    ]  # fmt: skip


def test_early_close_bar_count(nyse: ExchangeCalendar) -> None:
    bars = nyse.expected_bar_starts(Interval.M1, utc(2026, 11, 27), utc(2026, 11, 28))
    assert len(bars) == 210  # 09:30 - 13:00
    assert bars[-1] == et(2026, 11, 27, 12, 59)


def test_utc_day_includes_previous_post_session(nyse: ExchangeCalendar) -> None:
    # 2026-11-04 post-market runs until 20:00 ET = 01:00 UTC on 11-05.
    bars = nyse.expected_bar_starts(Interval.M1, utc(2026, 11, 5), utc(2026, 11, 6), extended=True)
    assert bars[0] == utc(2026, 11, 5, 0, 0)
    assert nyse.session_of(bars[0].to_pydatetime()) is MarketSession.POST


def test_bar_window_is_half_open(nyse: ExchangeCalendar) -> None:
    start, end = et(2026, 11, 5, 10, 0), et(2026, 11, 5, 10, 5)
    bars = nyse.expected_bar_starts(Interval.M1, start, end)
    assert list(bars) == [et(2026, 11, 5, 10, m) for m in range(5)]


def test_bar_grid_spans_dst_change(nyse: ExchangeCalendar) -> None:
    bars = nyse.expected_bar_starts(Interval.D1, utc(2026, 10, 29), utc(2026, 11, 4))
    assert list(bars) == [
        utc(2026, 10, 29, 13, 30),
        utc(2026, 10, 30, 13, 30),
        utc(2026, 11, 2, 14, 30),
        utc(2026, 11, 3, 14, 30),
    ]


def test_empty_range(nyse: ExchangeCalendar) -> None:
    assert len(nyse.expected_bar_starts(Interval.D1, utc(2026, 11, 7), utc(2026, 11, 7))) == 0
    assert len(nyse.expected_bar_starts(Interval.M1, utc(2026, 11, 7), utc(2026, 11, 9))) == 0


def test_daily_bars_skip_holidays(nyse: ExchangeCalendar) -> None:
    bars = nyse.expected_bar_starts(Interval.D1, utc(2026, 11, 23), utc(2026, 11, 28))
    assert [b.astimezone(ET).date() for b in bars] == [
        date(2026, 11, 23), date(2026, 11, 24), date(2026, 11, 25), date(2026, 11, 27),
    ]  # fmt: skip


def test_weekly_bar_starts_on_first_session_of_week(nyse: ExchangeCalendar) -> None:
    # Week of 2026-01-19 starts on Tuesday (MLK Day Monday)
    assert nyse.period_bar_start(Interval.W1, date(2026, 1, 22)) == et(2026, 1, 20, 9, 30)
    bars = nyse.expected_bar_starts(Interval.W1, utc(2026, 1, 12), utc(2026, 1, 31))
    assert list(bars) == [et(2026, 1, 12, 9, 30), et(2026, 1, 20, 9, 30), et(2026, 1, 26, 9, 30)]


def test_monthly_bar_starts_on_first_session_of_month(nyse: ExchangeCalendar) -> None:
    # 2026-01-01 is a holiday -> first session Jan 2; 2026-11-01 is a Sunday -> Nov 2
    assert nyse.period_bar_start(Interval.MO1, date(2026, 1, 15)) == et(2026, 1, 2, 9, 30)
    assert nyse.period_bar_start(Interval.MO1, date(2026, 11, 30)) == et(2026, 11, 2, 9, 30)
    bars = nyse.expected_bar_starts(Interval.MO1, utc(2026, 1, 1), utc(2026, 4, 1))
    assert [b.astimezone(ET).date() for b in bars] == [
        date(2026, 1, 2), date(2026, 2, 2), date(2026, 3, 2),
    ]  # fmt: skip


def test_period_bar_start_daily(nyse: ExchangeCalendar) -> None:
    assert nyse.period_bar_start(Interval.D1, date(2026, 11, 5)) == et(2026, 11, 5, 9, 30)
    assert nyse.period_bar_start(Interval.D1, date(2026, 11, 26)) is None


def test_period_bar_start_rejects_intraday(nyse: ExchangeCalendar) -> None:
    with pytest.raises(ValueError):
        nyse.period_bar_start(Interval.M5, date(2026, 11, 5))


def test_interval_duration() -> None:
    assert Interval.M15.duration == timedelta(minutes=15)
    assert Interval.H1.is_intraday and not Interval.D1.is_intraday
    with pytest.raises(ValueError):
        _ = Interval.W1.duration
