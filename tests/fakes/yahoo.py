"""Yahoo / yfinance test doubles.

All prices here are fabricated TEST INPUTS shaped like real yfinance output (column names,
America/New_York index) to exercise parsing, storage and quality logic offline. They are
never market data and only ever reach the *_test database.
"""

from collections.abc import Callable, Iterable, Sequence
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from pqp.calendar import get_calendar

NY = ZoneInfo("America/New_York")
COLUMNS = ["Open", "High", "Low", "Close", "Adj Close", "Volume", "Dividends", "Stock Splits"]


def daily_frame(
    start: date,
    end: date,
    *,
    base: float = 100.0,
    step: float = 0.5,
    adj_factor: float = 0.99,
    volume: float = 1_000_000,
    overrides: dict[date, dict[str, float]] | None = None,
    skip: Iterable[date] = (),
    extra_days: Iterable[date] = (),
) -> pd.DataFrame:
    """One fake daily row per NYSE session in [start, end], Yahoo layout."""
    days = [s.session_date for s in get_calendar().sessions(start, end)]
    days = sorted((set(days) - set(skip)) | set(extra_days))
    rows = []
    for i, d in enumerate(days):
        close = base + i * step
        row = {
            "Open": close - 0.2,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Adj Close": close * adj_factor,
            "Volume": volume,
            "Dividends": 0.0,
            "Stock Splits": 0.0,
        }
        row.update((overrides or {}).get(d, {}))
        rows.append(row)
    index = pd.DatetimeIndex(
        [datetime(d.year, d.month, d.day, tzinfo=NY) for d in days], name="Date"
    )
    return pd.DataFrame(rows, index=index, columns=COLUMNS)


def intraday_frame(stamps: Sequence[pd.Timestamp], base: float = 50.0) -> pd.DataFrame:
    rows = [
        {
            "Open": base,
            "High": base + 0.1,
            "Low": base - 0.1,
            "Close": base + 0.05,
            "Adj Close": base + 0.05,
            "Volume": 1000.0,
            "Dividends": 0.0,
            "Stock Splits": 0.0,
        }
        for _ in stamps
    ]
    index = pd.DatetimeIndex([s.tz_convert(NY) for s in stamps], name="Datetime")
    return pd.DataFrame(rows, index=index, columns=COLUMNS)


class FakeTicker:
    """Serves `history()` from a frame (filtered by start/end like Yahoo) or raises."""

    def __init__(self, symbol: str, script: "Script") -> None:
        self.symbol = symbol
        self.script = script

    def history(self, **kwargs: Any) -> pd.DataFrame:
        self.script.calls.append((self.symbol, kwargs))
        action = self.script.next_action(self.symbol)
        if isinstance(action, BaseException):
            raise action
        frame = action
        start, end = kwargs.get("start"), kwargs.get("end")
        if start is not None and end is not None and not frame.empty:
            lo = (
                pd.Timestamp(start).tz_localize(NY)
                if pd.Timestamp(start).tzinfo is None
                else pd.Timestamp(start)
            )
            hi = (
                pd.Timestamp(end).tz_localize(NY)
                if pd.Timestamp(end).tzinfo is None
                else pd.Timestamp(end)
            )
            if kwargs.get("interval") in ("1d", "1wk", "1mo"):
                # Yahoo treats daily start/end as calendar dates in exchange time.
                lo = pd.Timestamp(lo.tz_convert(NY).date(), tz=NY)
                hi = pd.Timestamp(hi.tz_convert(NY).date(), tz=NY)
            frame = frame[(frame.index >= lo) & (frame.index < hi)]
        if kwargs.get("actions") is False:
            frame = frame.drop(columns=["Dividends", "Stock Splits"], errors="ignore")
        return frame


class Script:
    """Per-symbol queue of responses: DataFrame (served) or exception (raised). The last
    entry repeats once the queue is exhausted."""

    def __init__(self) -> None:
        self.responses: dict[str, list[pd.DataFrame | BaseException]] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def set(self, symbol: str, *responses: pd.DataFrame | BaseException) -> None:
        self.responses[symbol] = list(responses)

    def next_action(self, symbol: str) -> pd.DataFrame | BaseException:
        queue = self.responses.get(symbol)
        if not queue:
            return HTTPError("HTTP Error 404: ")
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def factory(self) -> Callable[[str], FakeTicker]:
        return lambda symbol: FakeTicker(symbol, self)


# Exceptions named like the real ones so map_error() sees realistic types.
class YFRateLimitError(Exception):
    pass


class HTTPError(Exception):
    pass


class Timeout(Exception):
    pass
