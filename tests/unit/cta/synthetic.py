"""Deterministic synthetic bars for CTA tests (no network, no randomness across runs)."""

from __future__ import annotations

import math
import random
from datetime import UTC, date, datetime, timedelta

from pqp.strategies.cta.data_adapter import CBar, Series, make_series


def days(n: int, start: date = date(2015, 1, 5)) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def bars_from_closes(
    closes: list[float], start: date = date(2015, 1, 5), spread: float = 0.01, volume: float = 1e6
) -> list[CBar]:
    out = []
    prev = closes[0]
    for d, c in zip(days(len(closes), start), closes, strict=True):
        o = prev
        hi, lo = max(o, c) * (1 + spread), min(o, c) * (1 - spread)
        out.append(
            CBar(
                datetime(d.year, d.month, d.day, 14, 30, tzinfo=UTC),
                o,
                hi,
                lo,
                c,
                volume,
                "REGULAR",
                d,
            )
        )
        prev = c
    return out


def walk(n: int, drift: float, vol: float = 0.01, seed: int = 7, p0: float = 100.0) -> list[float]:
    rnd = random.Random(seed)
    p, out = p0, []
    for _ in range(n):
        p *= math.exp(drift + vol * rnd.gauss(0, 1))
        out.append(p)
    return out


def series(closes: list[float], symbol: str = "TST") -> Series:
    b = bars_from_closes(closes)
    return make_series(symbol, "1d", b, [x.close for x in b])


def regime_path(seed: int = 3) -> list[float]:
    """Up-trend, range, down-trend, range: 1200 sessions."""
    return (
        walk(300, 0.002, seed=seed)
        + walk(300, 0.0, seed=seed + 1, p0=180)
        + walk(300, -0.002, seed=seed + 2, p0=180)
        + walk(300, 0.0, seed=seed + 3, p0=100)
    )
