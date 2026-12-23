"""11.5 Risk-adjusted position sizing (`risk-sizing-v1`). SIMULATED targets only.

Per instrument:
  1. model target  = the CTA engine's own size (volatility targeting + ATR stop risk + liquidity
                     caps, `position_sizing`), reused - not recomputed. CTA NEUTRAL -> 0.
  2. risk-allowed  = current + f* (target - current), f* = the largest f in [0, 1] such that,
                     after the trade (funded from cash), NO budget check is in breach unless it
                     was already in breach and the trade does not make it worse. Checks at the
                     asset, sector, theme and portfolio level (risk contribution, volatility,
                     beta, VaR, gross, net, cash) - never a single metric (scenario I).
                     Correlation enters through the covariance: an asset that is highly
                     correlated with the book raises sector / portfolio risk faster.
  3. conflicts     = staged by configured scales (timing, confirmation, valuation); 1 = no
                     effect, shown either way.
  4. reductions    (target below current) are never blocked by budgets.
Marginal risk: MCR_i = (S w)_i / sigma_p (annualized); risk contribution RC_i = w_i MCR_i / sigma_p.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pqp.portfolio_risk import covariance as cv
from pqp.portfolio_risk.config import BudgetConfig
from pqp.portfolio_risk.exposure import UNCLASSIFIED, Taxonomy

VERSION = "risk-sizing-v1"
TOL = 1e-12


@dataclass(frozen=True)
class RiskBook:
    """Parametric risk of any weight vector on one covariance (daily) - fast enough to be
    evaluated inside the sizing bisection."""

    symbols: Sequence[str]
    cov: Sequence[Sequence[float]]  # daily
    betas: Mapping[str, float | None]
    taxonomy: Taxonomy
    budget: BudgetConfig
    periods: int = 252
    z95: float = 1.6448536269514722

    def summary(self, w: Mapping[str, float], cash: float) -> dict[str, Any]:
        x = [w.get(s, 0.0) for s in self.symbols]
        m = [list(r) for r in self.cov]
        v = cv.quad(x, m)
        sd = math.sqrt(max(v, 0.0))
        sx = cv.mat_vec(m, x)
        rc = {s: x[i] * sx[i] / v for i, s in enumerate(self.symbols)} if v > 0 else {}
        mcr = {s: sx[i] / sd * math.sqrt(self.periods) for i, s in enumerate(self.symbols)} \
            if sd > 0 else {}  # fmt: skip
        betas = [self.betas.get(s) for s in self.symbols]
        beta = (sum(x[i] * (b or 0.0) for i, b in enumerate(betas))
                if any(b is not None for b in betas) else None)  # fmt: skip
        sectors: dict[str, float] = {}
        sector_w: dict[str, float] = {}
        themes: dict[str, float] = {}
        for s in self.symbols:
            c = self.taxonomy.of(s)
            sectors[c.sector] = sectors.get(c.sector, 0.0) + rc.get(s, 0.0)
            sector_w[c.sector] = sector_w.get(c.sector, 0.0) + w.get(s, 0.0)
            for t in c.themes:
                themes[t] = themes.get(t, 0.0) + abs(w.get(s, 0.0))
        return {"volatility": sd * math.sqrt(self.periods), "var_95_1d": self.z95 * sd,
                "beta": beta, "risk_contribution": rc, "marginal_risk": mcr,
                "sector_risk": sectors, "sector_weight": sector_w, "theme_exposure": themes,
                "gross": sum(abs(a) for a in x), "net": sum(x), "cash": cash}  # fmt: skip

    def checks(self, r: Mapping[str, Any]) -> list[dict[str, Any]]:
        b = self.budget
        out: list[dict[str, Any]] = []

        def add(obj: str, metric: str, value: float | None, limit: float | None,
                lower: bool = False) -> None:  # fmt: skip
            if limit is None:
                return
            if value is None:
                st = "UNKNOWN"
            elif lower:
                st = "BREACH" if value < limit - TOL else "WITHIN"
            else:
                st = (
                    "BREACH"
                    if value > limit + TOL
                    else ("NEAR" if value >= b.near_fraction * limit else "WITHIN")
                )
            out.append({"object": obj, "metric": metric, "value": value, "limit": limit,
                        "status": st, "lower_bound": lower})  # fmt: skip

        for s, v in r["risk_contribution"].items():
            add(s, "asset_risk_contribution", v, b.max_asset_risk_contribution)
        for g, v in r["sector_risk"].items():
            if g != UNCLASSIFIED:
                add(g, "sector_risk_contribution", v, b.max_sector_risk_contribution)
        for t, v in r["theme_exposure"].items():
            add(t, "theme_exposure", v, b.max_theme_exposure)
        add("portfolio", "portfolio_volatility", r["volatility"], b.max_volatility)
        add("portfolio", "portfolio_beta", r["beta"], b.max_beta)
        add("portfolio", "var_95_1d", r["var_95_1d"], b.max_var_95_1d)
        add("portfolio", "gross_exposure", r["gross"], b.max_gross)
        add("portfolio", "net_exposure", abs(r["net"]), b.max_net)
        add("portfolio", "cash_reserve", r["cash"], b.min_cash, lower=True)
        return out


def worsened(before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]]
             ) -> list[dict[str, Any]]:  # fmt: skip
    """Breaches after the change that are new, or existing breaches made worse."""
    prev = {(c["object"], c["metric"]): c for c in before}
    bad = []
    for c in after:
        if c["status"] != "BREACH":
            continue
        p = prev.get((c["object"], c["metric"]))
        if p is not None and p["status"] == "BREACH" and p["value"] is not None:
            worse = (
                c["value"] < p["value"] - TOL if c["lower_bound"] else c["value"] > p["value"] + TOL
            )
            if not worse:
                continue
        bad.append(dict(c) | {"before": p["value"] if p else None})
    return bad


def max_feasible(fn: Callable[[float], list[dict[str, Any]]], iters: int = 40) -> float:
    """Largest f in [0, 1] with fn(f) == [] (assumes the violations grow with f)."""
    if not fn(1.0):
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(iters):
        mid = (lo + hi) / 2
        if fn(mid):
            hi = mid
        else:
            lo = mid
    return lo


def size(symbol: str, target: float | None, weights: Mapping[str, float], cash: float,
         book: RiskBook, scales: Sequence[tuple[str, float]]) -> dict[str, Any]:  # fmt: skip
    cur = weights.get(symbol, 0.0)
    before = book.summary(weights, cash)
    before_checks = book.checks(before)
    if target is None:
        return {"symbol": symbol, "status": "UNKNOWN", "current_weight": cur,
                "model_target_weight": None, "suggested_weight": cur, "suggested_change": 0.0,
                "explanation": ["no usable CTA size: no suggestion"]}  # fmt: skip
    if symbol not in book.symbols:
        return {"symbol": symbol, "status": "UNKNOWN", "current_weight": cur,
                "model_target_weight": target, "suggested_weight": cur, "suggested_change": 0.0,
                "explanation": ["no aligned price history: marginal risk cannot be measured, so "
                                "no new risk is suggested"]}  # fmt: skip
    desired = target - cur
    steps = [f"model target {target:.2%} (CTA volatility / ATR sizing), current {cur:.2%}"]

    def state(f: float) -> tuple[dict[str, float], float]:
        w = dict(weights)
        w[symbol] = cur + f * desired
        return w, cash - f * desired

    def viol(f: float) -> list[dict[str, Any]]:
        w, c = state(f)
        return worsened(before_checks, book.checks(book.summary(w, c)))

    binding: list[dict[str, Any]] = []
    if desired <= 0:
        f = 1.0
        status = "REDUCE" if desired < -TOL else "HOLD"
        steps.append("reduction / hold: not limited by risk budgets")
    else:
        f = max_feasible(viol)
        binding = viol(min(1.0, f + 1e-6)) if f < 1 else []
        if f >= 1:
            steps.append("full increase fits every budget (asset, sector, theme, portfolio)")
        elif f <= 1e-9:
            steps.append("no increase fits: " + "; ".join(
                f"{b['object']} {b['metric']} {b['value']:.3f} > {b['limit']:.3f}"
                if not b["lower_bound"] else f"{b['metric']} below {b['limit']:.3f}"
                for b in binding))  # fmt: skip
        else:
            steps.append(
                f"budgets allow {f:.0%} of the increase (binding: "
                + ", ".join(f"{b['object']} {b['metric']}" for b in binding)
                + ")"
            )
        status = "INCREASE" if f > 1e-9 else "NO_NEW_RISK"
    allowed = cur + f * desired
    scale = 1.0
    if desired > 0:
        for name, s in scales:
            if s < 1:
                steps.append(f"{name}: increase staged to {s:.0%}")
            scale *= s
    final = cur + (allowed - cur) * scale if desired > 0 else allowed
    w_after, c_after = state((final - cur) / desired if abs(desired) > TOL else 0.0)
    after = book.summary(w_after, c_after)
    sec = book.taxonomy.of(symbol).sector
    utilization = [
        {"object": c["object"], "metric": c["metric"], "value": c["value"], "limit": c["limit"],
         "utilization": (c["value"] / c["limit"] if not c["lower_bound"] and c["limit"]
                         and c["value"] is not None else None), "status": c["status"]}
        for c in book.checks(after)
        if c["object"] in (symbol, sec, "portfolio") or c["object"] in
        book.taxonomy.of(symbol).themes
    ]  # fmt: skip
    if status == "INCREASE" and final - cur < 1e-6:
        status = "NO_NEW_RISK"
    return {
        "symbol": symbol, "status": status,
        "model_target_weight": target, "current_weight": cur,
        "risk_allowed_weight": allowed, "suggested_weight": final,
        "suggested_change": final - cur, "risk_fraction_allowed": f,
        "conflict_scale": scale, "binding_constraints": binding,
        "marginal_risk": {
            "mcr_before": before["marginal_risk"].get(symbol),
            "volatility": [before["volatility"], after["volatility"]],
            "var_95_1d": [before["var_95_1d"], after["var_95_1d"]],
            "beta": [before["beta"], after["beta"]],
            "asset_risk_contribution": [before["risk_contribution"].get(symbol),
                                        after["risk_contribution"].get(symbol)],
            "sector": sec,
            "sector_risk_contribution": [before["sector_risk"].get(sec),
                                         after["sector_risk"].get(sec)],
        },
        "risk_budget_utilization": utilization,
        "explanation": steps,
    }  # fmt: skip


def correlation_to_book(book: RiskBook, weights: Mapping[str, float], symbol: str
                        ) -> float | None:  # fmt: skip
    if symbol not in book.symbols:
        return None
    m = [list(r) for r in book.cov]
    i = list(book.symbols).index(symbol)
    rest = [weights.get(s, 0.0) if s != symbol else 0.0 for s in book.symbols]
    vr = cv.quad(rest, m)
    if vr <= 0 or m[i][i] <= 0:
        return None
    c = sum(m[i][j] * rest[j] for j in range(len(rest)))
    return c / math.sqrt(m[i][i] * vr)
