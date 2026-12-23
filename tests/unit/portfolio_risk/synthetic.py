"""Deterministic synthetic markets for the Phase 11 tests (seeded; not market data)."""

from __future__ import annotations

import random
from collections.abc import Mapping
from datetime import date, timedelta

from pqp.portfolio_risk.exposure import Taxonomy


def days(n: int, end: date = date(2026, 12, 18)) -> list[date]:
    out: list[date] = []
    d = end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def closes_from_returns(rets: Mapping[str, list[float]], dates: list[date],
                        start: float = 100.0) -> dict[str, dict[date, float]]:  # fmt: skip
    out: dict[str, dict[date, float]] = {}
    for s, r in rets.items():
        px = start
        series = {dates[0]: px}
        for t, x in enumerate(r, start=1):
            px *= 1 + x
            series[dates[t]] = px
        out[s] = series
    return out


def factor_market(n: int = 300, seed: int = 1) -> tuple[dict[str, dict[date, float]], list[date]]:
    """NDX / SPX / SOX / VIX / TNX factors and assets with known loadings:
    SEMI = 1.5 SOX + e, TECH = 1.2 NDX + e, UTIL ~ independent, HEDGE = -0.8 NDX + e."""
    rng = random.Random(seed)
    dates = days(n + 1)
    f: dict[str, list[float]] = {"NDX": [], "SPX": [], "SOX": []}
    vix_lvl, tnx_lvl = [20.0], [4.0]
    for _ in range(n):
        m = rng.gauss(0, 0.01)
        f["SPX"].append(m)
        f["NDX"].append(1.2 * m + rng.gauss(0, 0.004))
        f["SOX"].append(1.6 * m + rng.gauss(0, 0.008))
        vix_lvl.append(max(9.0, vix_lvl[-1] * (1 - 4 * m + rng.gauss(0, 0.02))))
        tnx_lvl.append(tnx_lvl[-1] + rng.gauss(0, 0.03))
    rets = {
        "^NDX": f["NDX"], "^GSPC": f["SPX"], "^SOX": f["SOX"], "SPY": f["SPX"],
        "SEMI": [1.5 * x + rng.gauss(0, 0.004) for x in f["SOX"]],
        "TECH": [1.2 * x + rng.gauss(0, 0.004) for x in f["NDX"]],
        "UTIL": [rng.gauss(0, 0.006) for _ in range(n)],
        "HEDGE": [-0.8 * x + rng.gauss(0, 0.003) for x in f["NDX"]],
    }  # fmt: skip
    closes = closes_from_returns(rets, dates)
    closes["^VIX"] = dict(zip(dates, vix_lvl, strict=True))
    closes["^TNX"] = dict(zip(dates, tnx_lvl, strict=True))
    return closes, dates


TAXONOMY = Taxonomy.from_mapping({
    "version": "test-tax-v1", "updated": "2026-12-23",
    "symbols": {
        "SEMI": {"sector": "Semiconductors", "themes": ["Semiconductor", "AI Infrastructure"]},
        "TECH": {"sector": "Software", "themes": ["AI Application", "Cloud Computing"]},
        "UTIL": {"sector": "Utilities", "themes": []},
        "HEDGE": {"sector": "Index", "asset_class": "ETF"},
        "SPY": {"sector": "Index", "asset_class": "ETF"},
    },
})  # fmt: skip
