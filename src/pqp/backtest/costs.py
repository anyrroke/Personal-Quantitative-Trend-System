"""Trading cost simulation (Phase 7). Costs are SIMULATED - nothing is executed.

Per fill (side = +1 buy / -1 sell, reference price P, shares q, session volume V):

    participation = q / V                       (None when volume unknown -> flagged)
    filled q      = min(q, max_participation * V)   (liquidity limit; rest not filled)
    exec price    = P * (1 + side * (slippage_bps + half_spread_bps) / 1e4
                        + side * impact_coeff * sqrt(participation))
    commission    = max(commission_min, commission_per_share * q + commission_bps/1e4 * q * P_exec)

All parameters are configurable, versioned and recorded with each back-test.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from math import floor, sqrt

from pqp.backtest.types import CALIBRATION, check_finite


@dataclass(frozen=True, slots=True)
class CostModel:
    name: str = "default"
    version: str = "cost-v1"
    commission_bps: float = 1.0
    commission_per_share: float = 0.0
    commission_min: float = 0.0
    slippage_bps: float = 5.0
    half_spread_bps: float = 5.0
    impact_coeff: float = 0.1
    max_participation: float | None = 0.10  # of the session volume; None = no liquidity limit
    calibration: str = CALIBRATION

    def __post_init__(self) -> None:
        for k in ("commission_bps", "commission_per_share", "commission_min", "slippage_bps",
                  "half_spread_bps", "impact_coeff"):  # fmt: skip
            check_finite(f"CostModel.{k}", getattr(self, k))
            if getattr(self, k) < 0:
                raise ValueError(f"CostModel.{k} must be >= 0")
        if self.max_participation is not None:
            check_finite("CostModel.max_participation", self.max_participation)
            if not 0 < self.max_participation <= 1:
                raise ValueError("max_participation must be in (0, 1]")

    def scaled(self, k: float) -> CostModel:
        """All variable costs multiplied by k (robustness: cost assumptions)."""
        check_finite("cost multiplier", k)
        return replace(self, name=f"{self.name}x{k}", commission_bps=self.commission_bps * k,
                       commission_per_share=self.commission_per_share * k,
                       commission_min=self.commission_min * k,
                       slippage_bps=self.slippage_bps * k,
                       half_spread_bps=self.half_spread_bps * k,
                       impact_coeff=self.impact_coeff * k)  # fmt: skip

    def snapshot(self) -> dict[str, object]:
        return asdict(self)


ZERO_COST = CostModel("zero", "cost-v1", 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, None)


@dataclass(frozen=True, slots=True)
class FillResult:
    shares: float  # filled (always <= requested; fractional only after splits)
    price: float  # execution price incl. slippage / spread / impact
    commission: float
    cost: float  # total cost vs the reference price (slippage + spread + impact + commission)
    liquidity_limited: bool
    volume_unknown: bool


def simulate_fill(model: CostModel, side: int, shares: float, ref_price: float,
                  volume: float | None) -> FillResult:  # fmt: skip
    if side not in (1, -1) or shares <= 0 or ref_price <= 0:
        raise ValueError("invalid fill request")
    limited = False
    q: float = shares
    if volume is not None and model.max_participation is not None:
        cap = floor(model.max_participation * volume)
        if q > cap:
            q, limited = float(max(cap, 0)), True
    if volume is not None and volume <= 0:  # R7-06: nothing traded -> no liquidity, no fill
        return FillResult(0, ref_price, 0.0, 0.0, True, False)
    if q == 0:
        return FillResult(0, ref_price, 0.0, 0.0, limited, volume is None)
    part = (q / volume) if volume else None
    impact = model.impact_coeff * sqrt(part) if part is not None else 0.0
    bump = side * ((model.slippage_bps + model.half_spread_bps) / 1e4 + impact)
    price = ref_price * (1 + bump)
    if price <= 0:  # R7-06: costs larger than the price -> the fill is refused, never negative
        return FillResult(0, ref_price, 0.0, 0.0, True, volume is None)
    commission = max(model.commission_min, model.commission_per_share * q
                     + model.commission_bps / 1e4 * q * price)  # fmt: skip
    cost = abs(price - ref_price) * q + commission
    return FillResult(q, price, commission, cost, limited, volume is None)
