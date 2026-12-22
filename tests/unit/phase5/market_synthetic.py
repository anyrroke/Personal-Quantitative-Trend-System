"""SYNTHETIC TEST DATA for the Phase 5 intelligence tests.

Stylized, deterministic (fixed seeds) market scenarios built from phases. They are NOT
historical data and say nothing about how the rules behave on real markets; real-history
replay is BLOCKED until an approved historical data source is available. Never written to any
database.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, datetime
from math import exp

from pqp.core.enums import AssetType, Interval, PriceAdjustment
from pqp.factors.types import BarPoint, PriceSeries
from pqp.intelligence.regime import MarketInput
from tests.unit.factors.synthetic import AS_OF_DAY, CAL, LABEL, after_close, sessions_ending


@dataclass(frozen=True, slots=True)
class Phase:
    days: int
    drift: float  # index daily log drift
    vol: float  # index daily vol
    vix: tuple[float, float]  # VIX level at start / end of the phase (linear)
    member_drift: float = 0.0  # extra drift for breadth members vs the index
    leader_drift: float = 0.0  # extra drift for leaders
    defensive_tilt: float = 0.0  # daily extra drift of defensive sectors vs cyclicals
    hy_change: float = 0.0  # HY OAS total change over the phase (pct pts)
    rate_change: float = 0.0  # 10y yield total change over the phase (pct pts)
    dxy_change: float = 0.0  # DXY total relative change over the phase
    distribution: bool = False  # heavier volume on down days
    rut_drift: float = 0.0  # Russell extra drift vs the S&P


SCENARIOS: dict[str, list[Phase]] = {
    "BULL": [Phase(600, 0.0007, 0.007, (13, 13))],
    "BEAR": [Phase(350, 0.0005, 0.008, (14, 15)),
             Phase(250, -0.0018, 0.016, (18, 32), member_drift=-0.0005, defensive_tilt=0.0015,
                   hy_change=2.0, distribution=True, rut_drift=-0.0008)],
    "RANGE": [Phase(600, 0.0, 0.006, (16, 16))],
    "HIGH_VOL": [Phase(560, 0.0004, 0.008, (15, 16)),
                 Phase(40, 0.0, 0.03, (16, 34), hy_change=0.5)],
    # crash replay: calm bull, a false alarm, deterioration under the surface, crash, recovery
    "CRASH_REPLAY": [
        Phase(250, 0.0006, 0.007, (14, 14)),
        Phase(25, 0.0, 0.010, (14, 21), hy_change=0.3),  # false alarm: no crash follows
        Phase(175, 0.0007, 0.007, (21, 14), hy_change=-0.3),
        Phase(45, 0.0003, 0.009, (14, 23), member_drift=-0.004, leader_drift=-0.002,
              defensive_tilt=0.002, hy_change=1.0, rate_change=0.5, dxy_change=0.03,
              distribution=True, rut_drift=-0.002),  # deterioration: index still near highs
        Phase(40, -0.008, 0.02, (23, 45), member_drift=-0.002, defensive_tilt=0.002,
              hy_change=2.0, distribution=True),  # crash
        Phase(120, 0.002, 0.011, (45, 16), member_drift=0.001, hy_change=-2.5,
              rate_change=-0.5, dxy_change=-0.03),  # recovery
    ],
}  # fmt: skip

DEFENSIVE = ("XLU", "XLP", "XLV")
CYCLICAL = ("XLK", "XLY", "XLI", "XLF")


def _series(symbol: str, asset: AssetType, days: list[date], closes: list[float],
            volumes: list[float | None]) -> PriceSeries:  # fmt: skip
    bars = []
    prev = closes[0]
    for d, c, v in zip(days, closes, volumes, strict=True):
        s = CAL.session(d)
        assert s is not None
        bars.append(BarPoint(ts=s.regular_open, open=prev, high=max(prev, c) * 1.002,
                             low=min(prev, c) * 0.998, close=c, volume=v))  # fmt: skip
        prev = c
    return PriceSeries(1, symbol, asset, Interval.D1, PriceAdjustment.SPLIT_DIVIDEND, LABEL,
                       tuple(bars))  # fmt: skip


def _path(rets: list[float], start: float) -> list[float]:
    out, p = [], start
    for r in rets:
        p *= exp(r)
        out.append(p)
    return out


@dataclass(frozen=True, slots=True)
class Market:
    inp: MarketInput
    days: list[date]
    phase_of_day: list[int]


def build(scenario: str, seed: int = 7, last: date = AS_OF_DAY) -> Market:
    phases = SCENARIOS[scenario]
    n = sum(p.days for p in phases)
    days = sessions_ending(last, n)
    rng = random.Random(seed)
    per_day: list[Phase] = []
    phase_idx: list[int] = []
    for k, p in enumerate(phases):
        per_day += [p] * p.days
        phase_idx += [k] * p.days
    # noise is de-meaned in 20-day chunks so each phase follows its designed path (realized
    # volatility is kept; random-walk excursions that would mislabel the scenario are not)
    mkt: list[float] = []
    for p in phases:
        for start in range(0, p.days, 20):
            chunk = [rng.gauss(0, p.vol) for _ in range(min(20, p.days - start))]
            mu = sum(chunk) / len(chunk)
            mkt += [p.drift + x - mu for x in chunk]
    spx = _path(mkt, 4000.0)

    def follow(beta: float, extra: list[float], noise: float, start: float, s: int) -> list[float]:
        r = random.Random(s)
        return _path([beta * m + e + r.gauss(0, noise) for m, e in zip(mkt, extra, strict=True)],
                     start)  # fmt: skip

    zero = [0.0] * n
    vols_idx: list[float | None] = []
    for i, (p, m) in enumerate(zip(per_day, mkt, strict=True)):
        base = 2e9 * (1 + 0.1 * rng.uniform(-1, 1))
        if p.distribution and m < -0.002 and i > 0:
            base *= 1.4
        vols_idx.append(base)
    indices = {
        "SPX": _series("SPX", AssetType.INDEX, days, spx, vols_idx),
        "NDX": _series("NDX", AssetType.INDEX, days,
                       follow(1.2, zero, 0.002, 15000.0, seed + 1), vols_idx),
        "DJI": _series("DJI", AssetType.INDEX, days,
                       follow(0.9, zero, 0.002, 35000.0, seed + 2), vols_idx),
        "RUT": _series("RUT", AssetType.INDEX, days,
                       follow(1.1, [p.rut_drift for p in per_day], 0.003, 2000.0, seed + 3),
                       vols_idx),
    }  # fmt: skip
    # VIX: linear inside each phase plus small noise
    vix: list[float] = []
    for p in phases:
        for j in range(p.days):
            lvl = p.vix[0] + (p.vix[1] - p.vix[0]) * (j + 1) / p.days
            vix.append(max(9.0, lvl * (1 + 0.03 * rng.uniform(-1, 1))))
    vix_series = _series("VIX", AssetType.INDEX, days, vix, [None] * n)
    members = [
        _series(f"ZZM{k:02d}", AssetType.STOCK, days,
                follow(1.0, [p.member_drift for p in per_day], 0.008, 50.0 + k, seed + 10 + k),
                [1e6] * n)
        for k in range(12)
    ]  # fmt: skip
    leaders = [
        _series(f"ZZL{k}", AssetType.STOCK, days,
                follow(1.3, [p.leader_drift + 0.0003 for p in per_day], 0.01, 100.0 + k,
                       seed + 40 + k), [1e6] * n)
        for k in range(4)
    ]  # fmt: skip
    sectors = {}
    for k, code in enumerate(DEFENSIVE + CYCLICAL):
        tilt = [p.defensive_tilt if code in DEFENSIVE else -p.defensive_tilt / 2 for p in per_day]
        beta = 0.6 if code in DEFENSIVE else 1.1
        sectors[code] = _series(
            code, AssetType.ETF, days, follow(beta, tilt, 0.004, 60.0 + k, seed + 60 + k), [1e6] * n
        )
    rates: dict[str, list[tuple[date, float]]] = {}
    specs: tuple[tuple[str, float, str], ...] = (
        ("HY_OAS", 3.2, "hy_change"),
        ("DGS10", 4.2, "rate_change"),
        ("DGS2", 3.9, "rate_change"),
        ("DXY", 100.0, "dxy_change"),
    )
    for key, level0, attr in specs:
        vals: list[float] = []
        x = level0
        for p in per_day:
            step = getattr(p, attr) / p.days
            x = x * (1 + step) if key == "DXY" else x + step
            vals.append(x + rng.gauss(0, 0.01 if key != "DXY" else 0.05))
        rates[key] = list(zip(days, vals, strict=True))
    inp = MarketInput(after_close(last), indices, vix_series, rates, members, sectors, leaders,
                      "SPX", frozenset(DEFENSIVE))  # fmt: skip
    return Market(inp, days, phase_idx)


def close_of(d: date) -> datetime:
    return after_close(d)
