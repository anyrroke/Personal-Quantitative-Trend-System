"""Step 2: indicator primitives (pure float64 arithmetic, no I/O, deterministic).

Series are plain lists in ascending time order. Functions return a value per input position,
`None` where the indicator is not yet defined. Both Momentum and Entry Safety use only this
layer; neither imports the other.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from math import isfinite, log, log2, sqrt, tanh

EPS = 1e-12


def normalize(z: float, k: float) -> float:
    """N(z; k) = tanh(z / k), in the closed interval [-1, 1] (float64 saturates)."""
    if not isfinite(z):
        raise ValueError(f"non-finite factor input {z!r}")
    return tanh(z / k)


def ramp(x: float, a: float, b: float) -> float:
    """R(x; a, b) = clip((x - a) / (b - a), 0, 1)."""
    if not a < b:
        raise ValueError("ramp needs a < b")
    return min(max((x - a) / (b - a), 0.0), 1.0)


def clip(x: float, lo: float, hi: float) -> float:
    return min(max(x, lo), hi)


def sgn(x: float, tol: float = 0.0) -> int:
    """Sign with a dead band: |x| <= tol counts as 0 (absorbs float64 rounding noise)."""
    return (x > tol) - (x < -tol)


def median(values: Sequence[float]) -> float:
    s = sorted(values)
    n = len(s)
    if n == 0:
        raise ValueError("median of an empty sequence")
    mid = n // 2
    return s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2


def mean(values: Sequence[float]) -> float:
    if not values:
        raise ValueError("mean of an empty sequence")
    return sum(values) / len(values)


def sample_std(values: Sequence[float]) -> float:
    n = len(values)
    if n < 2:
        raise ValueError("sample std needs at least 2 values")
    m = sum(values) / n
    return sqrt(sum((v - m) ** 2 for v in values) / (n - 1))


def log_return(a: float, b: float) -> float:
    """ln(b / a) for positive prices."""
    return log(b / a)


def sma(values: Sequence[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    running = 0.0
    for i, v in enumerate(values):
        running += v
        if i >= n:
            running -= values[i - n]
        if i >= n - 1:
            out[i] = running / n
    return out


def ema(values: Sequence[float], n: int) -> list[float | None]:
    """EMA with alpha = 2 / (n + 1), seeded with the SMA of the first n values."""
    out: list[float | None] = [None] * len(values)
    if len(values) < n:
        return out
    alpha = 2.0 / (n + 1)
    prev = sum(values[:n]) / n
    out[n - 1] = prev
    for i in range(n, len(values)):
        prev = alpha * values[i] + (1 - alpha) * prev
        out[i] = prev
    return out


def rsi_wilder(closes: Sequence[float], n: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    if len(closes) < n + 1:
        return out
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    ag = sum(max(d, 0.0) for d in deltas[:n]) / n
    al = sum(max(-d, 0.0) for d in deltas[:n]) / n
    out[n] = _rsi(ag, al)
    for i in range(n, len(deltas)):
        d = deltas[i]
        ag += (max(d, 0.0) - ag) / n
        al += (max(-d, 0.0) - al) / n
        out[i + 1] = _rsi(ag, al)
    return out


def _rsi(ag: float, al: float) -> float:
    if al == 0:
        return 100.0 if ag > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + ag / al)


def true_ranges(
    high: Sequence[float],
    low: Sequence[float],
    close: Sequence[float],
    session_first: Sequence[bool] | None = None,
) -> list[float]:
    """TR_i; the first bar (and, intraday, each session's first bar) uses H - L only."""
    out: list[float] = []
    for i in range(len(close)):
        if i == 0 or (session_first is not None and session_first[i]):
            out.append(high[i] - low[i])
        else:
            pc = close[i - 1]
            out.append(max(high[i] - low[i], abs(high[i] - pc), abs(low[i] - pc)))
    return out


def atr_wilder(
    high: Sequence[float],
    low: Sequence[float],
    close: Sequence[float],
    n: int = 14,
    session_first: Sequence[bool] | None = None,
) -> list[float | None]:
    """Wilder ATR, seeded with the mean of TR_1..TR_n; defined from index n (needs n+1 bars).
    Each value is floored at EPS * close (no zero divisors downstream)."""
    out: list[float | None] = [None] * len(close)
    if len(close) < n + 1:
        return out
    tr = true_ranges(high, low, close, session_first)
    prev = sum(tr[1 : n + 1]) / n
    out[n] = max(prev, EPS * close[n])
    for i in range(n + 1, len(close)):
        prev += (tr[i] - prev) / n
        out[i] = max(prev, EPS * close[i])
    return out


def macd_histogram(closes: Sequence[float]) -> list[float | None]:
    """h = (EMA12 - EMA26) - EMA9(EMA12 - EMA26); defined once every part is defined."""
    e12, e26 = ema(closes, 12), ema(closes, 26)
    line_idx = [i for i in range(len(closes)) if e12[i] is not None and e26[i] is not None]
    line = [e12[i] - e26[i] for i in line_idx]  # type: ignore[operator]
    sig = ema(line, 9)
    out: list[float | None] = [None] * len(closes)
    for j, i in enumerate(line_idx):
        if sig[j] is not None:
            out[i] = line[j] - sig[j]  # type: ignore[operator]
    return out


@dataclass(frozen=True, slots=True)
class Sigma:
    value: float  # floored sigma used for normalisation
    raw: float
    median: float
    degenerate: bool  # sigma_raw == sigma_long == 0: price never moved
    low_vol: bool  # sigma_raw below the absolute floor


def robust_sigma(values: Sequence[float], winsor_sigma: float = 5.0) -> tuple[float, float]:
    """(sigma, median): MAD-based initial sigma, winsorise at +-winsor_sigma, sample std."""
    m = median(values)
    sigma0 = 1.4826 * median([abs(v - m) for v in values])
    if sigma0 > 0:
        lo, hi = m - winsor_sigma * sigma0, m + winsor_sigma * sigma0
        values = [clip(v, lo, hi) for v in values]
    return sample_std(values), m


def floored_sigma(
    window: Sequence[float],
    long_window: Sequence[float],
    abs_floor: float,
    long_share: float = 0.1,
    winsor_sigma: float = 5.0,
) -> Sigma:
    raw, m = robust_sigma(window, winsor_sigma)
    long_raw, _ = robust_sigma(long_window, winsor_sigma)
    degenerate = raw == 0.0 and long_raw == 0.0
    value = max(raw, long_share * long_raw, abs_floor, EPS)
    return Sigma(value, raw, m, degenerate, raw < abs_floor)


def volume_direction(
    prev_close: Sequence[float], close: Sequence[float], volume: Sequence[float]
) -> tuple[float, float, float]:
    """(up, down, total) volume. C13: an unchanged close splits its volume 50/50."""
    up = down = 0.0
    for pc, c, v in zip(prev_close, close, volume, strict=True):
        if c > pc:
            up += v
        elif c < pc:
            down += v
        else:
            up += v / 2
            down += v / 2
    return up, down, up + down


def volume_gain(rv: float) -> float:
    """g = clip(0.5 + 0.5 * log2(rv), 0, 1); rv = 0 gives 0 without taking a logarithm."""
    if rv <= 0:
        return 0.0
    return clip(0.5 + 0.5 * log2(rv), 0.0, 1.0)
