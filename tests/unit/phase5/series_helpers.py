"""SYNTHETIC TEST DATA helpers for single-instrument pattern tests (Phase 5)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime

from pqp.core.enums import Interval
from pqp.factors.types import BarPoint, PriceSeries
from tests.unit.factors.synthetic import AS_OF_DAY, after_close, daily_series, intraday_series

AS_OF = after_close(AS_OF_DAY)


def ohlc_from_closes(
    closes: Sequence[float], spread: float = 0.003
) -> list[tuple[float, float, float, float]]:
    out = []
    prev = closes[0]
    for c in closes:
        out.append((prev, max(prev, c) * (1 + spread), min(prev, c) * (1 - spread), c))
        prev = c
    return out


def daily(closes: list[float], volumes: Sequence[float | None] | None = None,
          last: date = AS_OF_DAY, symbol: str = "ZZSYN") -> PriceSeries:  # fmt: skip
    return daily_series(ohlc_from_closes(closes), last, volumes, symbol)


def intraday(interval: Interval, closes: list[float], last: date = AS_OF_DAY) -> PriceSeries:
    return intraday_series(interval, ohlc_from_closes(closes), last)


def weekly(series: PriceSeries) -> PriceSeries:
    """Aggregate daily bars into ISO weeks (stamped at the week's first session open)."""
    groups: dict[tuple[int, int], list[BarPoint]] = {}
    for b in series.bars:
        groups.setdefault(b.ts.isocalendar()[:2], []).append(b)
    bars = tuple(
        BarPoint(ts=g[0].ts, open=g[0].open, high=max(x.high for x in g),
                 low=min(x.low for x in g), close=g[-1].close,
                 volume=None if any(x.volume is None for x in g)
                 else sum(x.volume for x in g if x.volume is not None))
        for _, g in sorted(groups.items())
    )  # fmt: skip
    return replace(series, interval=Interval.W1, bars=bars)


def trend(n: int, start: float, step: float) -> list[float]:
    return [start * (1 + step) ** i for i in range(n)]


def zigzag(n: int, start: float, step: float, amp: float = 0.01, period: int = 6) -> list[float]:
    """Trend with regular pullbacks (keeps RSI away from the extremes)."""
    out, p = [], start
    for i in range(n):
        p *= 1 + step + (amp if (i // period) % 2 == 0 else -amp)
        out.append(p)
    return out


def with_future(series: PriceSeries, as_of: datetime, factor: float) -> PriceSeries:
    """Poison every bar after `as_of` (a point-in-time calculation must not change)."""
    bars = tuple(
        b if b.ts <= as_of else replace(b, open=b.open * factor, high=b.high * factor,
                                        low=b.low * factor, close=b.close * factor)
        for b in series.bars
    )  # fmt: skip
    return replace(series, bars=bars)
