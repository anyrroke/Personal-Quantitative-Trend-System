"""Deterministic statistics for anomaly scores (pure float arithmetic)."""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from datetime import datetime

MAD_SCALE = 1.4826  # MAD -> sigma for a normal distribution


def median(xs: Sequence[float]) -> float:
    s = sorted(xs)
    n = len(s)
    if n == 0:
        raise ValueError("median of an empty sequence")
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def rolling_z(x: float, history: Sequence[float]) -> float | None:
    """Classical z of x against `history` (sample stdev); None if stdev is 0 or n < 2."""
    n = len(history)
    if n < 2:
        return None
    m = sum(history) / n
    sd = math.sqrt(sum((h - m) ** 2 for h in history) / (n - 1))
    return None if sd == 0 else (x - m) / sd


def robust_z(x: float, history: Sequence[float], floor: float = 1e-9) -> float | None:
    """(x - median) / (1.4826 * MAD); None when MAD <= floor (degenerate history)."""
    if not history:
        return None
    med = median(history)
    mad = median([abs(h - med) for h in history])
    if mad <= floor:
        return None
    return (x - med) / (MAD_SCALE * mad)


def percentile_rank(x: float, history: Sequence[float]) -> float | None:
    """Share of history strictly below x plus half of the ties (0..1); None if empty."""
    if not history:
        return None
    below = sum(1 for h in history if h < x)
    ties = sum(1 for h in history if h == x)
    return (below + 0.5 * ties) / len(history)


def velocity(points: Sequence[tuple[datetime, float]]) -> list[tuple[datetime, float]]:
    """Change per hour between consecutive points (first point has none)."""
    out = []
    for (t0, v0), (t1, v1) in itertools.pairwise(points):
        dt = (t1 - t0).total_seconds() / 3600
        if dt > 0:
            out.append((t1, (v1 - v0) / dt))
    return out


def acceleration(points: Sequence[tuple[datetime, float]]) -> list[tuple[datetime, float]]:
    """Change of velocity per hour."""
    return velocity(velocity(points))


def pearson(a: Sequence[float], b: Sequence[float]) -> float | None:
    n = len(a)
    if n != len(b) or n < 3:
        return None
    ma, mb = sum(a) / n, sum(b) / n
    sa = math.sqrt(sum((x - ma) ** 2 for x in a))
    sb = math.sqrt(sum((y - mb) ** 2 for y in b))
    if sa == 0 or sb == 0:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b, strict=True)) / (sa * sb)


def persistence(flags: Sequence[bool]) -> int:
    """Consecutive True values at the END of the sequence."""
    n = 0
    for f in reversed(flags):
        if not f:
            break
        n += 1
    return n
