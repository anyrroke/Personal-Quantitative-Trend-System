"""5 Portfolio risk (`cta-v1`) for a set of SIMULATED CTA positions.

Inputs per symbol: signed weight, daily return series (aligned on dates), sector and distance
to stop. Outputs: gross / net exposure, sector exposure, concentration (max weight, HHI),
correlation matrix, portfolio volatility, risk contribution (w_i (Sigma w)_i / w'Sigma w),
portfolio heat (sum |w| x stop distance), a volatility-target scale and limit breaches.
An index position (SPY / QQQ / ...) can be used as a hedge: it is shown separately."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from pqp.strategies.cta.config import CtaConfig

ANNUAL = 252


@dataclass(frozen=True, slots=True)
class Holding:
    symbol: str
    weight: float
    sector: str
    stop_distance: float | None  # fraction of price
    returns: Mapping[date, float]  # daily simple returns
    is_index: bool = False  # index ETFs are reported as hedges


def _aligned(hs: Sequence[Holding], window: int) -> tuple[list[date], list[list[float]]]:
    common = set.intersection(*(set(h.returns) for h in hs)) if hs else set()
    days = sorted(common)[-window:]
    return days, [[h.returns[d] for d in days] for h in hs]


def _cov(x: Sequence[float], y: Sequence[float]) -> float:
    n = len(x)
    mx, my = sum(x) / n, sum(y) / n
    return sum((a - mx) * (b - my) for a, b in zip(x, y, strict=True)) / (n - 1)


def assess(
    hs: Sequence[Holding],
    cfg: CtaConfig,
    window: int = 252,
    equity_curve: Sequence[float] | None = None,
) -> dict[str, Any]:
    flags: list[str] = []
    gross = sum(abs(h.weight) for h in hs)
    net = sum(h.weight for h in hs)
    sectors: dict[str, dict[str, float]] = {}
    for h in hs:
        s = sectors.setdefault(h.sector, {"gross": 0.0, "net": 0.0})
        s["gross"] += abs(h.weight)
        s["net"] += h.weight
    hedge = {h.symbol: h.weight for h in hs if h.is_index}
    weights = [abs(h.weight) for h in hs]
    hhi = sum((w / gross) ** 2 for w in weights) if gross > 0 else None
    heat_items = {
        h.symbol: abs(h.weight) * h.stop_distance for h in hs if h.stop_distance is not None
    }
    heat = sum(heat_items.values())
    if any(h.stop_distance is None for h in hs):
        flags.append("HEAT_PARTIAL: some positions have no stop distance")
    days, rets = _aligned(hs, window) if hs else ([], [])
    corr: dict[str, dict[str, float | None]] = {}
    pvol = None
    rc: dict[str, float | None] = {h.symbol: None for h in hs}
    if len(days) >= 60:
        n = len(hs)
        cov = [[_cov(rets[i], rets[j]) * ANNUAL for j in range(n)] for i in range(n)]
        for i, a in enumerate(hs):
            corr[a.symbol] = {}
            for j, b in enumerate(hs):
                d = math.sqrt(cov[i][i] * cov[j][j])
                corr[a.symbol][b.symbol] = cov[i][j] / d if d > 0 else None
        w = [h.weight for h in hs]
        sw = [sum(cov[i][j] * w[j] for j in range(n)) for i in range(n)]
        var = sum(w[i] * sw[i] for i in range(n))
        if var > 0:
            pvol = math.sqrt(var)
            rc = {h.symbol: w[i] * sw[i] / var for i, h in enumerate(hs)}
    elif hs:
        flags.append(f"TOO_FEW_COMMON_DAYS:{len(days)} (< 60) - no correlation / volatility")
    scale = min(1.0, cfg.portfolio_target_vol / pvol) if pvol else None
    dd = None
    if equity_curve and len(equity_curve) > 1:
        peak = equity_curve[0]
        worst = cur = 0.0
        for e in equity_curve:
            peak = max(peak, e)
            cur = e / peak - 1
            worst = min(worst, cur)
        dd = {"current": cur, "max": worst, "alert": cur <= -cfg.max_drawdown_alert}
    breaches = []
    if gross > cfg.max_gross:
        breaches.append({"limit": "max_gross", "value": gross, "max": cfg.max_gross})
    if abs(net) > cfg.max_net:
        breaches.append({"limit": "max_net", "value": net, "max": cfg.max_net})
    for name, s in sectors.items():
        if name != "Index" and s["gross"] > cfg.max_sector_weight:
            breaches.append(
                {
                    "limit": "max_sector_weight",
                    "sector": name,
                    "value": s["gross"],
                    "max": cfg.max_sector_weight,
                }
            )
    for h in hs:
        if abs(h.weight) > cfg.max_single_weight + 1e-12:
            breaches.append(
                {
                    "limit": "max_single_weight",
                    "symbol": h.symbol,
                    "value": abs(h.weight),
                    "max": cfg.max_single_weight,
                }
            )
    if heat > cfg.max_heat:
        breaches.append({"limit": "max_heat", "value": heat, "max": cfg.max_heat})
    if pvol is not None and pvol > cfg.portfolio_target_vol * 1.2:
        breaches.append(
            {"limit": "portfolio_target_vol", "value": pvol, "max": cfg.portfolio_target_vol}
        )
    if dd is not None and dd["alert"]:
        breaches.append(
            {"limit": "max_drawdown_alert", "value": dd["current"], "max": -cfg.max_drawdown_alert}
        )
    return {
        "positions": len(hs),
        "gross": gross,
        "net": net,
        "long": sum(h.weight for h in hs if h.weight > 0),
        "short": sum(h.weight for h in hs if h.weight < 0),
        "sectors": sectors,
        "index_hedge": hedge,
        "max_weight": max(weights) if weights else None,
        "hhi": hhi,
        "heat": heat,
        "heat_by_symbol": heat_items,
        "correlation": corr,
        "common_days": len(days),
        "portfolio_vol": pvol,
        "risk_contribution": rc,
        "vol_target_scale": scale,
        "drawdown": dd,
        "breaches": breaches,
        "flags": flags,
        "note": "simulated research positions; no account, no orders",
    }
