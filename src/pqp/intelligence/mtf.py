"""Multi-timeframe pattern analysis (Phase 5-B, `mtf-v1`, parameters UNVALIDATED).

Each period is analysed ONLY from its own bar series - 5m, 15m, 1h, 1d and 1w data are
never mixed in one calculation. Cross-period statements (resonance, divergence) compare the
per-period RESULTS (directions), never their raw numbers.

Per period: trend direction and strength, momentum strengthening / decaying, volume
confirmation of the last move, breakout / false breakout / breakdown, reversal signs (EMA
cross, RSI divergence) and a volatility squeeze (Bollinger bandwidth in its lowest quintile).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from math import tanh
from types import MappingProxyType

from pqp.core.enums import Interval
from pqp.factors.indicators import atr_wilder, ema, mean, rsi_wilder, sample_std
from pqp.factors.types import BarPoint, PriceSeries
from pqp.intelligence.regime import closes_until, is_stale
from pqp.intelligence.types import Direction

VERSION = "mtf-v1"
ORDER: tuple[Interval, ...] = (Interval.M5, Interval.M15, Interval.H1, Interval.D1, Interval.W1)


@dataclass(frozen=True, slots=True)
class MTFParams:
    ema_fast: int = 20
    ema_slow: int = 50
    roc: int = 10
    roc_shift: int = 5
    breakout_n: int = 20
    breakout_atr_buffer: float = 0.25
    false_breakout_window: int = 3
    volume_window: int = 20
    volume_high: float = 1.5
    volume_low: float = 0.7
    squeeze_window: int = 120
    squeeze_quantile: float = 0.2
    divergence_window: int = 20
    divergence_rsi_gap: float = 5.0
    cross_window: int = 3
    steady_band: float = 0.002  # |roc change| below this is STEADY
    calibration: str = "UNVALIDATED"

    @property
    def min_bars(self) -> int:
        return max(self.ema_slow, self.breakout_n + self.false_breakout_window,
                   self.roc + self.roc_shift) + 2  # fmt: skip


MTF_V1 = MTFParams()


@dataclass(frozen=True, slots=True)
class PeriodPattern:
    interval: Interval
    status: str  # OK / MISSING / INSUFFICIENT_HISTORY / STALE
    bars_used: int
    last_bar_ts: datetime | None
    trend: Direction = Direction.UNKNOWN
    trend_strength: float | None = None  # tanh((ema_fast - ema_slow) / atr): -1 .. 1
    momentum_change: str | None = None  # STRENGTHENING / DECAYING / STEADY
    roc_now: float | None = None
    roc_prev: float | None = None
    volume_state: str | None = None  # VOLUME_CONFIRMED_UP / LOW_VOLUME_UP / HIGH_VOLUME_DOWN /
    #                                   LOW_VOLUME_DOWN / NEUTRAL / NO_VOLUME
    relative_volume: float | None = None
    breakout: str | None = None  # BREAKOUT / FALSE_BREAKOUT / BREAKDOWN / NONE
    breakout_level: float | None = None
    reversal: tuple[str, ...] = ()
    rsi: float | None = None
    atr: float | None = None
    squeeze: bool | None = None
    bandwidth_pct: float | None = None
    last_close: float | None = None
    ema_fast: float | None = None
    flags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MTFReport:
    version: str
    calibration: str
    as_of: datetime
    periods: Mapping[Interval, PeriodPattern]
    resonance: Direction  # all usable periods agree; UNKNOWN when < 2 usable or mixed
    alignment: float | None  # share of usable periods agreeing with the majority direction
    divergences: tuple[tuple[Interval, Interval], ...]  # (shorter, longer) pointing opposite
    flags: tuple[str, ...] = field(default_factory=tuple)

    def usable(self) -> list[PeriodPattern]:
        return [p for p in self.periods.values() if p.status == "OK"]


def _clean(series: PriceSeries, as_of: datetime, cal_code: str = "NYSE") -> list[BarPoint]:
    """Final, valid bars COMPLETED by as_of (point in time, R5-01: filtered on the bar end),
    ascending, de-duplicated by ts."""
    return closes_until(series, as_of, cal_code)


def _direction(x: float, tol: float = 0.05) -> Direction:
    return Direction.UP if x > tol else Direction.DOWN if x < -tol else Direction.FLAT


def analyse_period(series: PriceSeries | None, interval: Interval, as_of: datetime,
                   p: MTFParams = MTF_V1, cal_code: str = "NYSE") -> PeriodPattern:  # fmt: skip
    if series is None:
        return PeriodPattern(interval, "MISSING", 0, None)
    if series.interval is not interval:
        raise ValueError(f"series of {series.interval} passed as {interval}: periods never mix")
    bars = _clean(series, as_of, cal_code)
    if is_stale(series, bars, as_of, cal_code):  # R5-03: old data is never a current pattern
        return PeriodPattern(interval, "STALE", len(bars), bars[-1].ts,
                             flags=("STALE_DATA",))  # fmt: skip
    if len(bars) < p.min_bars:
        return PeriodPattern(interval, "INSUFFICIENT_HISTORY", len(bars),
                             bars[-1].ts if bars else None)  # fmt: skip
    closes = [b.close for b in bars]
    highs, lows = [b.high for b in bars], [b.low for b in bars]
    vols = [b.volume for b in bars]
    flags: list[str] = []
    ef, es = ema(closes, p.ema_fast), ema(closes, p.ema_slow)
    atr = atr_wilder(highs, lows, closes)[-1] or 0.0
    atr = max(atr, closes[-1] * 1e-4)
    fast, slow = ef[-1], es[-1]
    assert fast is not None and slow is not None
    strength = tanh((fast - slow) / atr)
    trend = _direction(strength, 0.1)
    roc_now = closes[-1] / closes[-1 - p.roc] - 1
    base = -1 - p.roc_shift
    roc_prev = closes[base] / closes[base - p.roc] - 1
    delta = roc_now - roc_prev
    if abs(delta) < p.steady_band:
        change = "STEADY"
    elif (delta > 0) == (roc_now >= 0):
        change = "STRENGTHENING"  # move in the current direction is accelerating
    else:
        change = "DECAYING"
    # volume confirmation of the last bar's move
    volume_state, rv = "NO_VOLUME", None
    window = [v for v in vols[-1 - p.volume_window : -1] if v is not None and v > 0]
    if vols[-1] is not None and len(window) >= p.volume_window // 2:
        rv = float(vols[-1]) / mean(window)
        up = closes[-1] >= closes[-2]
        if up:
            volume_state = ("VOLUME_CONFIRMED_UP" if rv >= p.volume_high else
                            "LOW_VOLUME_UP" if rv <= p.volume_low else "NEUTRAL")  # fmt: skip
        else:
            volume_state = ("HIGH_VOLUME_DOWN" if rv >= p.volume_high else
                            "LOW_VOLUME_DOWN" if rv <= p.volume_low else "NEUTRAL")  # fmt: skip
    else:
        flags.append("VOLUME_UNAVAILABLE")
    # breakout / false breakout / breakdown against the prior range
    w = p.false_breakout_window
    prior_hi = max(highs[-1 - w - p.breakout_n : -1 - w])
    prior_lo = min(lows[-1 - w - p.breakout_n : -1 - w])
    buffer = p.breakout_atr_buffer * atr
    recent_closes = closes[-1 - w : -1]
    if closes[-1] > prior_hi + buffer:
        breakout, level = "BREAKOUT", prior_hi
        if volume_state == "NO_VOLUME":
            flags.append("BREAKOUT_VOLUME_UNCONFIRMED")
    elif any(c > prior_hi + buffer for c in recent_closes) and closes[-1] < prior_hi:
        breakout, level = "FALSE_BREAKOUT", prior_hi
    elif closes[-1] < prior_lo - buffer:
        breakout, level = "BREAKDOWN", prior_lo
    else:
        breakout, level = "NONE", None
    # reversal signs
    reversal: list[str] = []
    diffs = [
        (a - b) if a is not None and b is not None else None for a, b in zip(ef, es, strict=True)
    ]
    tail = [d for d in diffs[-1 - p.cross_window :] if d is not None]
    if len(tail) >= 2 and tail[0] < 0 < tail[-1]:
        reversal.append("EMA_CROSS_UP")
    if len(tail) >= 2 and tail[0] > 0 > tail[-1]:
        reversal.append("EMA_CROSS_DOWN")
    rsi_series = rsi_wilder(closes)
    rsi = rsi_series[-1]
    dw = p.divergence_window
    prior_rsi = [r for r in rsi_series[-1 - dw : -1] if r is not None]
    if rsi is not None and prior_rsi:
        if closes[-1] >= max(closes[-1 - dw : -1]) and rsi < max(prior_rsi) - p.divergence_rsi_gap:
            reversal.append("RSI_BEARISH_DIVERGENCE")
        if closes[-1] <= min(closes[-1 - dw : -1]) and rsi > min(prior_rsi) + p.divergence_rsi_gap:
            reversal.append("RSI_BULLISH_DIVERGENCE")
    # volatility squeeze: bandwidth percentile
    squeeze, pct = None, None
    if len(closes) >= p.squeeze_window + 20:
        bws = []
        for i in range(len(closes) - p.squeeze_window, len(closes)):
            seg = closes[i - 19 : i + 1]
            m = mean(seg)
            bws.append(4 * sample_std(seg) / m if m else 0.0)
        pct = sum(1 for b in bws if b <= bws[-1]) / len(bws)
        squeeze = pct <= p.squeeze_quantile
    else:
        flags.append("SQUEEZE_HISTORY_SHORT")
    return PeriodPattern(interval, "OK", len(bars), bars[-1].ts, trend, strength, change,
                         roc_now, roc_prev, volume_state, rv, breakout, level, tuple(reversal),
                         rsi, atr, squeeze, pct, closes[-1], fast, tuple(flags))  # fmt: skip


def analyse(series: Mapping[Interval, PriceSeries], as_of: datetime,
            p: MTFParams = MTF_V1, intervals: Sequence[Interval] = ORDER,
            cal_code: str = "NYSE") -> MTFReport:  # fmt: skip
    periods = {i: analyse_period(series.get(i), i, as_of, p, cal_code) for i in intervals}
    usable = [x for x in periods.values() if x.status == "OK" and x.trend is not Direction.UNKNOWN]
    directions = [x.trend for x in usable]
    flags: list[str] = []
    if len(usable) < 2:
        resonance, alignment = Direction.UNKNOWN, None
        flags.append("FEWER_THAN_TWO_USABLE_PERIODS")
    else:
        counts = {d: directions.count(d) for d in set(directions)}
        majority = max(counts, key=lambda d: (counts[d], d.value))
        alignment = counts[majority] / len(directions)
        resonance = majority if alignment == 1.0 and majority is not Direction.FLAT else (
            Direction.UNKNOWN)  # fmt: skip
    ordered = [i for i in intervals if periods[i].status == "OK"]
    divergences = tuple(
        (a, b) for k, a in enumerate(ordered) for b in ordered[k + 1 :]
        if {periods[a].trend, periods[b].trend} == {Direction.UP, Direction.DOWN})  # fmt: skip
    if divergences:
        flags.append("SHORT_LONG_DIVERGENCE")
    return MTFReport(VERSION, p.calibration, as_of, MappingProxyType(periods), resonance,
                     alignment, divergences, tuple(flags))  # fmt: skip
