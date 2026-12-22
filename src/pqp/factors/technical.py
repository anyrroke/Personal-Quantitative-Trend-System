"""R9-5: technical indicators for the research terminal (pure float64, no I/O, deterministic).

Display / research indicators on ONE price series (ascending time). Standard textbook
definitions with the usual default parameters (UNVALIDATED display choices, not signals):

  MA      simple moving averages (5 / 10 / 20 / 50 / 200)
  BB      Bollinger Bands: SMA20 +/- 2 * population stdev of the same 20 closes; %B, width
  RSI     Wilder RSI(14) (reuses `indicators.rsi_wilder`)
  WR      Williams %R(14) = (HH14 - C) / (HH14 - LL14) * -100
  MTM     momentum(12) = C_t - C_{t-12};  MA-MTM = SMA6 of MTM
  MACD    EMA12 - EMA26, signal EMA9, histogram
  ATR     Wilder ATR(14) (reuses `indicators.atr_wilder`; intraday: each session's first bar
          uses H - L, no overnight gap)
  VOLUME  volume and its SMA20 (None when the vendor gives no volume - never zero-filled)
  RS      relative strength vs a benchmark: C / B rebased to 100 at the first common bar, and
          its 20-bar change (only bars present in BOTH series, matched by bar start)

4h bars are DERIVED from 1h regular-session bars (`derive_4h`): per session, buckets start at
the regular open (09:30 ET -> 09:30-13:30, 13:30-close); the last bucket may be shorter (the
pqp.calendar convention: the session's last bar can be shorter than one period). A bucket is
final only when all its expected 1h bars are present and final."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from pqp.factors.indicators import atr_wilder, ema, rsi_wilder, sma
from pqp.factors.types import BarPoint

Num = float | None
MA_WINDOWS = (5, 10, 20, 50, 200)
BB_N, BB_K = 20, 2.0
RSI_N = 14
WR_N = 14
MTM_N, MA_MTM_N = 12, 6
ATR_N = 14
VOL_N = 20
RS_CHANGE_N = 20
FOUR_HOURS = timedelta(hours=4)


def rolling_std(values: Sequence[float], n: int) -> list[Num]:
    """Population stdev of the last n values (the Bollinger convention)."""
    out: list[Num] = [None] * len(values)
    for i in range(n - 1, len(values)):
        w = values[i - n + 1 : i + 1]
        m = sum(w) / n
        out[i] = (sum((x - m) ** 2 for x in w) / n) ** 0.5
    return out


def bollinger(closes: Sequence[float], n: int = BB_N, k: float = BB_K) -> dict[str, list[Num]]:
    mid, sd = sma(closes, n), rolling_std(closes, n)
    up: list[Num] = []
    lo: list[Num] = []
    pct: list[Num] = []
    width: list[Num] = []
    for c, m, s in zip(closes, mid, sd, strict=True):
        if m is None or s is None:
            for lst in (up, lo, pct, width):
                lst.append(None)
            continue
        u, d = m + k * s, m - k * s
        up.append(u)
        lo.append(d)
        pct.append((c - d) / (u - d) if u > d else None)  # flat window: %B undefined
        width.append((u - d) / m if m else None)
    return {"bb_mid": mid, "bb_upper": up, "bb_lower": lo, "bb_pct_b": pct, "bb_width": width}


def williams_r(high: Sequence[float], low: Sequence[float], close: Sequence[float],
               n: int = WR_N) -> list[Num]:  # fmt: skip
    out: list[Num] = [None] * len(close)
    for i in range(n - 1, len(close)):
        hh, ll = max(high[i - n + 1 : i + 1]), min(low[i - n + 1 : i + 1])
        out[i] = (hh - close[i]) / (hh - ll) * -100.0 if hh > ll else None
    return out


def momentum(closes: Sequence[float], n: int = MTM_N) -> list[Num]:
    return [None if i < n else closes[i] - closes[i - n] for i in range(len(closes))]


def sma_defined(values: Sequence[Num], n: int) -> list[Num]:
    """SMA over a series that starts with undefined values (None): defined once n values exist."""
    out: list[Num] = [None] * len(values)
    idx = [i for i, v in enumerate(values) if v is not None]
    for j in range(n - 1, len(idx)):
        w = [values[idx[x]] for x in range(j - n + 1, j + 1)]
        out[idx[j]] = sum(w) / n  # type: ignore[arg-type]
    return out


def macd(closes: Sequence[float]) -> dict[str, list[Num]]:
    e12, e26 = ema(closes, 12), ema(closes, 26)
    line: list[Num] = [a - b if a is not None and b is not None else None
                       for a, b in zip(e12, e26, strict=True)]  # fmt: skip
    idx = [i for i, v in enumerate(line) if v is not None]
    sig_vals = ema([line[i] for i in idx], 9)  # type: ignore[misc]
    signal: list[Num] = [None] * len(closes)
    for j, i in enumerate(idx):
        signal[i] = sig_vals[j]
    hist: list[Num] = [a - b if a is not None and b is not None else None
                       for a, b in zip(line, signal, strict=True)]  # fmt: skip
    return {"macd": line, "macd_signal": signal, "macd_hist": hist}


def relative_strength(ts: Sequence[datetime], closes: Sequence[float],
                      bench: Mapping[datetime, float]) -> dict[str, list[Num]]:  # fmt: skip
    rs: list[Num] = []
    base: float | None = None
    for t, c in zip(ts, closes, strict=True):
        b = bench.get(t)
        if b is None or b <= 0:
            rs.append(None)
            continue
        ratio = c / b
        base = base if base is not None else ratio
        rs.append(ratio / base * 100.0)
    chg: list[Num] = [None] * len(rs)
    for i in range(RS_CHANGE_N, len(rs)):
        a, b0 = rs[i], rs[i - RS_CHANGE_N]
        chg[i] = a / b0 - 1 if a is not None and b0 else None
    return {"rs": rs, "rs_change_20": chg}


def compute(bars: Sequence[BarPoint], session_first: Sequence[bool] | None = None,
            bench: Mapping[datetime, float] | None = None) -> dict[str, list[Num]]:  # fmt: skip
    """All indicators for one series; every list is aligned with `bars`."""
    c = [b.close for b in bars]
    h = [b.high for b in bars]
    lo = [b.low for b in bars]
    vol = [b.volume for b in bars]
    out: dict[str, list[Num]] = {f"ma{n}": sma(c, n) for n in MA_WINDOWS}
    out |= bollinger(c)
    out["rsi14"] = rsi_wilder(c, RSI_N)
    out["wr14"] = williams_r(h, lo, c)
    out["mtm12"] = momentum(c)
    out["ma_mtm6"] = sma_defined(out["mtm12"], MA_MTM_N)
    out |= macd(c)
    out["atr14"] = atr_wilder(h, lo, c, ATR_N, session_first)
    out["volume"] = list(vol)
    out["volume_ma20"] = (sma_defined(vol, VOL_N) if all(v is not None for v in vol)
                          else [None] * len(vol))  # fmt: skip
    if bench is not None:
        out |= relative_strength([b.ts for b in bars], c, bench)
    return out


@dataclass(frozen=True, slots=True)
class Derived:
    bars: tuple[BarPoint, ...]
    incomplete: int  # buckets with a missing / non-final 1h bar (kept, marked non-final)


def derive_4h(h1: Sequence[BarPoint], session_of: Callable[[date], tuple[datetime, datetime]
              | None], local_date: Callable[[datetime], date]) -> Derived:  # fmt: skip
    """4h bars from REGULAR-session 1h bars. `session_of(day)` -> (regular_open, regular_close)
    in UTC; bars outside the regular session are ignored (pre / post are never mixed in)."""
    buckets: dict[datetime, list[BarPoint]] = {}
    ends: dict[datetime, datetime] = {}
    for b in sorted(h1, key=lambda x: x.ts):
        sess = session_of(local_date(b.ts))
        if sess is None:
            continue
        op, cl = sess
        if not (op <= b.ts < cl):
            continue
        k = (b.ts - op) // FOUR_HOURS
        start = op + k * FOUR_HOURS
        buckets.setdefault(start, []).append(b)
        ends[start] = min(start + FOUR_HOURS, cl)
    out: list[BarPoint] = []
    incomplete = 0
    for start in sorted(buckets):
        g = buckets[start]
        expected = -(-int((ends[start] - start).total_seconds()) // 3600)  # ceil hours
        final = len(g) == expected and all(x.is_final for x in g)
        incomplete += not final
        vols = [x.volume for x in g]
        out.append(BarPoint(start, g[0].open, max(x.high for x in g), min(x.low for x in g),
                            g[-1].close, None if any(v is None for v in vols)
                            else sum(vols), final))  # type: ignore[arg-type]  # fmt: skip
    return Derived(tuple(out), incomplete)
