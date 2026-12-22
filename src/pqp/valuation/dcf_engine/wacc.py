"""Weighted average cost of capital (`dcf-engine-v1`).

    cost of equity (CAPM)     Ke = risk_free + beta * equity_risk_premium
    after-tax cost of debt    Kd = pre_tax_cost_of_debt * (1 - tax_rate)
    weights (market values)   wE = E / (D + E), wD = D / (D + E)
    WACC                      = wE * Ke + wD * Kd

All inputs are explicit (no live risk-free rate, beta or debt data); nothing is defaulted. The
result must be finite and inside WACC_RANGE (0, 0.5], otherwise INVALID - never a fallback WACC.
"""

from __future__ import annotations

from dataclasses import dataclass

from pqp.valuation.dcf_engine.model import (
    WACC_RANGE,
    WACC_USUAL_RANGE,
    Errors,
    WACCInputs,
    finite,
    validate_wacc_inputs,
)


@dataclass(frozen=True, slots=True)
class WACCResult:
    cost_of_equity: float
    after_tax_cost_of_debt: float
    equity_weight: float
    debt_weight: float
    wacc: float
    flags: tuple[str, ...]


class WACCError(ValueError):
    pass


def compute_wacc(w: WACCInputs, prefix: str = "wacc") -> WACCResult:
    """Raises WACCError (with every problem) for missing / invalid inputs or result."""
    e = Errors()
    validate_wacc_inputs(e, prefix, w)
    if e.items:
        raise WACCError("; ".join(e.items))
    ke = w.risk_free_rate + w.beta * w.equity_risk_premium
    kd = w.pre_tax_cost_of_debt * (1 - w.tax_rate)
    total = w.debt_value + w.equity_value
    if not finite(total) or total <= 0:
        raise WACCError(f"{prefix}: debt + equity value not a positive finite number")
    we, wd = w.equity_value / total, w.debt_value / total
    wacc = we * ke + wd * kd
    if not all(finite(x) for x in (ke, kd, we, wd, wacc)):
        raise WACCError(f"{prefix}: result not finite")
    lo, hi = WACC_RANGE
    if not lo < wacc <= hi:
        raise WACCError(f"{prefix}: WACC {wacc!r} outside ({lo}, {hi}]")
    flags = (
        [] if WACC_USUAL_RANGE[0] <= wacc <= WACC_USUAL_RANGE[1] else [f"UNUSUAL_WACC:{wacc:.4f}"]
    )
    if ke <= 0:
        flags.append(f"NON_POSITIVE_COST_OF_EQUITY:{ke:.4f}")
    return WACCResult(ke, kd, we, wd, wacc, tuple(flags))
