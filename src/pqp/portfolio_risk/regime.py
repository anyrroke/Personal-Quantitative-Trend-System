"""Regime-to-risk mapping (11.6, `regime-risk-v1`). The regime label comes from OUTSIDE the risk
engine (the coordination layer classifies the CTA market regime); here it only adjusts the
user's LIMITS and adds review checks - it never changes a computed risk number and never sets a
position size. Mapping = RegimeMap (config/portfolio_risk.yaml), so it is configurable,
testable and explained."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pqp.portfolio_risk.config import BudgetConfig, RegimeMap

VERSION = "regime-risk-v1"
SCALED = ("max_asset_risk_contribution", "max_sector_risk_contribution", "max_theme_exposure",
          "max_var_95_1d")  # fmt: skip


def apply(regime: str, budget: BudgetConfig, mapping: RegimeMap,
          exposures: Mapping[str, float] | None = None,
          betas: Mapping[str, float | None] | None = None) -> dict[str, Any]:  # fmt: skip
    rule = mapping.rule(regime)
    if rule is None:
        return {"regime": regime, "rule": None, "budget": budget, "checks": [],
                "note": "no rule for this regime: limits unchanged"}  # fmt: skip
    adj = budget.scaled(rule.budget_scale, SCALED)
    if adj.max_volatility is not None:
        adj = adj.scaled(rule.volatility_target_scale, ("max_volatility",))
    checks: list[dict[str, Any]] = []
    if rule.check_high_beta_concentration and exposures and betas:
        hb = {s: w for s, w in exposures.items() if (betas.get(s) or 0) >= 1.3 and w > 0}
        checks.append({"check": "HIGH_BETA_CONCENTRATION",
                       "value": sum(hb.values()), "members": sorted(hb),
                       "explanation": "share of NAV in assets with beta >= 1.3"})  # fmt: skip
    if rule.check_whipsaw_turnover:
        checks.append(
            {
                "check": "WHIPSAW_TURNOVER",
                "explanation": "range market: trend signals flip often; review turnover "
                "and costs before adding; a breakout may be false",
            }
        )
    if rule.simulate_derisking:
        checks.append(
            {
                "check": "SIMULATE_DERISKING",
                "explanation": "bear trend: compare the book with a de-risked version "
                "(what-if) and watch drawdown / correlation",
            }
        )
    changes = []
    for k in (*SCALED, "max_volatility"):
        b, a = getattr(budget, k), getattr(adj, k)
        if b != a:
            changes.append({"limit": k, "before": b, "after": a})
    return {"regime": regime, "rule": rule.__dict__, "budget": adj, "limit_changes": changes,
            "checks": checks, "stress_frequency": rule.stress_frequency,
            "mapping_version": mapping.version}  # fmt: skip
