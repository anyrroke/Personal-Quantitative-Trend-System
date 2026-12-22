"""Bars into the CTA engine (`cta-v1`): adjustment, cleaning, session tags, resampling.

- Daily bars are total-return adjusted: factor = adjusted close / close (splits + dividends)
  applied to open/high/low/close, so a dividend never looks like a breakdown. Ratios (returns,
  ATR / price, channel breaks) are unchanged by a constant factor; price *levels* shown to the
  user are converted back to actual prices with the latest factor.
- Intraday bars carry their session (PRE / REGULAR / POST). Trend computations use REGULAR bars
  only; extended-hours bars are kept apart (spec 3.6) and never merged into one series.
- 4H and 30M bars are built from REGULAR 1H / 15M bars on a grid anchored at each session's
  regular open; a bucket with missing constituents is marked incomplete and dropped.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

SESSIONS = ("PRE", "REGULAR", "POST")


@dataclass(frozen=True, slots=True)
class CBar:
    ts: datetime  # bar start (intraday) or session close (daily), timezone-aware
    open: float
    high: float
    low: float
    close: float
    volume: float | None = None
    session: str = "REGULAR"
    day: date | None = None  # exchange-local session date


@dataclass(slots=True)
class Series:
    symbol: str
    timeframe: str
    bars: list[CBar]
    adj_factor_last: float = 1.0
    quality: dict[str, object] = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)

    @property
    def closes(self) -> list[float]:
        return [b.close for b in self.bars]

    @property
    def highs(self) -> list[float]:
        return [b.high for b in self.bars]

    @property
    def lows(self) -> list[float]:
        return [b.low for b in self.bars]

    @property
    def opens(self) -> list[float]:
        return [b.open for b in self.bars]

    @property
    def volumes(self) -> list[float | None]:
        return [b.volume for b in self.bars]

    def __len__(self) -> int:
        return len(self.bars)


def _ok(b: CBar) -> bool:
    vals = (b.open, b.high, b.low, b.close)
    return all(math.isfinite(v) and v > 0 for v in vals) and b.high >= b.low


def clean(bars: Sequence[CBar]) -> tuple[list[CBar], dict[str, object]]:
    """Ascending, de-duplicated, finite, positive bars + what was removed and why."""
    seen: set[datetime] = set()
    out: list[CBar] = []
    dropped_invalid = dropped_dup = repaired = 0
    for b in sorted(bars, key=lambda x: x.ts):
        if b.ts in seen:
            dropped_dup += 1
            continue
        if not _ok(b):
            dropped_invalid += 1
            continue
        hi, lo = max(b.high, b.open, b.close), min(b.low, b.open, b.close)
        if (hi, lo) != (b.high, b.low):
            repaired += 1
            b = CBar(b.ts, b.open, hi, lo, b.close, b.volume, b.session, b.day)
        seen.add(b.ts)
        out.append(b)
    zero_vol = sum(1 for b in out if b.volume is not None and b.volume <= 0)
    missing_vol = sum(1 for b in out if b.volume is None)
    return out, {
        "bars": len(out),
        "dropped_invalid": dropped_invalid,
        "dropped_duplicate": dropped_dup,
        "repaired_high_low": repaired,
        "zero_volume_bars": zero_vol,
        "missing_volume_bars": missing_vol,
    }


def adjust_daily(
    bars: Sequence[CBar], adj_close: Sequence[float | None]
) -> tuple[list[CBar], float, list[str]]:
    """Total-return adjust daily OHLC; returns (bars, latest factor, flags). Missing adjusted
    closes reuse the next known factor (a factor only changes on an ex-date)."""
    if len(bars) != len(adj_close):
        raise ValueError("bars and adjusted closes differ in length")
    factors: list[float | None] = [
        (a / b.close) if a is not None and math.isfinite(a) and a > 0 else None
        for b, a in zip(bars, adj_close, strict=True)
    ]
    flags: list[str] = []
    if any(f is None for f in factors):
        flags.append("ADJ_CLOSE_PARTLY_MISSING")
    nxt = 1.0
    for i in range(len(factors) - 1, -1, -1):
        f = factors[i]
        if f is None:
            factors[i] = nxt
        else:
            nxt = f
    out = [
        CBar(b.ts, b.open * f, b.high * f, b.low * f, b.close * f, b.volume, b.session, b.day)
        for b, f in zip(bars, (f or 1.0 for f in factors), strict=True)
    ]
    last = factors[-1] if factors and factors[-1] is not None else 1.0
    return out, float(last), flags


def tag_sessions(
    bars: Sequence[CBar], session_of: Callable[[datetime], str], day_of: Callable[[datetime], date]
) -> list[CBar]:
    """Attach PRE / REGULAR / POST (anything else is dropped: closed-market prints)."""
    out = []
    for b in bars:
        s = session_of(b.ts)
        if s in SESSIONS:
            out.append(CBar(b.ts, b.open, b.high, b.low, b.close, b.volume, s, day_of(b.ts)))
    return out


def regular(bars: Sequence[CBar]) -> list[CBar]:
    return [b for b in bars if b.session == "REGULAR"]


def extended(bars: Sequence[CBar]) -> list[CBar]:
    return [b for b in bars if b.session in ("PRE", "POST")]


def resample(
    bars: Sequence[CBar],
    minutes: int,
    base_minutes: int,
    session_bounds: Callable[[date], tuple[datetime, datetime] | None],
) -> tuple[list[CBar], int]:
    """REGULAR bars -> `minutes` buckets anchored at each regular open. Returns (complete
    buckets, number of incomplete buckets dropped). A bucket needs every constituent bar that
    fits between its start and the session close."""
    width = timedelta(minutes=minutes)
    groups: dict[tuple[date, int], list[CBar]] = {}
    bounds: dict[tuple[date, int], tuple[datetime, datetime]] = {}
    for b in regular(bars):
        if b.day is None:
            continue
        sb = session_bounds(b.day)
        if sb is None:
            continue
        op, cl = sb
        k = int((b.ts - op) // width)
        if k < 0 or b.ts >= cl:
            continue
        groups.setdefault((b.day, k), []).append(b)
        start = op + k * width
        bounds[(b.day, k)] = (start, min(start + width, cl))
    out: list[CBar] = []
    incomplete = 0
    for key in sorted(groups):
        g = sorted(groups[key], key=lambda x: x.ts)
        start, end = bounds[key]
        need = math.ceil((end - start) / timedelta(minutes=base_minutes))
        if len(g) < need:
            incomplete += 1
            continue
        vols = [x.volume for x in g]
        vol = None if any(v is None for v in vols) else float(sum(v or 0.0 for v in vols))
        out.append(
            CBar(
                start,
                g[0].open,
                max(x.high for x in g),
                min(x.low for x in g),
                g[-1].close,
                vol,
                "REGULAR",
                key[0],
            )
        )
    return out, incomplete


def daily_gaps(days: Sequence[date], expected: Sequence[date]) -> list[date]:
    """Expected sessions with no bar (inside the series' own date range)."""
    if not days:
        return []
    have, lo, hi = set(days), min(days), max(days)
    return [d for d in expected if lo <= d <= hi and d not in have]


def make_series(
    symbol: str,
    timeframe: str,
    bars: Sequence[CBar],
    adj_close: Sequence[float | None] | None = None,
    expected_days: Sequence[date] | None = None,
) -> Series:
    """One cleaned (and, daily, adjusted) series with its data-quality record."""
    flags: list[str] = []
    factor = 1.0
    pairs = list(zip(bars, adj_close, strict=True)) if adj_close is not None else None
    cleaned, quality = clean(bars)
    if pairs is not None:
        adj_map = {b.ts: a for b, a in pairs}
        cleaned, factor, f2 = adjust_daily(cleaned, [adj_map.get(b.ts) for b in cleaned])
        flags += f2
    elif timeframe == "1d":
        flags.append("NOT_DIVIDEND_ADJUSTED")
    if expected_days is not None and timeframe == "1d":
        gaps = daily_gaps([b.day or b.ts.date() for b in cleaned], expected_days)
        quality["missing_sessions"] = len(gaps)
        quality["missing_session_sample"] = [d.isoformat() for d in gaps[:10]]
        if gaps:
            flags.append(f"MISSING_SESSIONS:{len(gaps)}")
    if quality.get("dropped_invalid"):
        flags.append(f"INVALID_BARS_DROPPED:{quality['dropped_invalid']}")
    if cleaned:
        quality["first"] = cleaned[0].ts.isoformat()
        quality["last"] = cleaned[-1].ts.isoformat()
    return Series(symbol, timeframe, cleaned, factor, quality, flags)
