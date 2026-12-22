"""Position sizing (`cta-v1`) - a SIMULATED research size, never an order.

    w_risk   = risk_per_position / (stop_atr x ATR / price)       (risk budget to the stop)
    w_vol    = target_vol_per_position / sizing_vol               (sizing_vol >= vol_floor)
    w_raw    = min(w_risk, w_vol) x |composite| ramp x regime scale
    w        = min(w_raw, max_single_weight, ADV cap)             signed by the direction

ADV cap = max_adv_participation x 20-day average dollar volume / equity. The binding limit is
reported. Low volatility cannot raise the weight above the vol-floor size or the caps."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass

from pqp.strategies.cta.config import CtaConfig


@dataclass(frozen=True, slots=True)
class SizeResult:
    weight: float  # signed fraction of equity
    shares: float
    notional: float
    risk_to_stop: float  # equity units lost if the stop is hit (before gaps)
    binding: str
    components: dict[str, float | None]

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def adv_dollars(
    closes: Sequence[float], volumes: Sequence[float | None], n: int, t: int
) -> float | None:
    if t + 1 < n:
        return None
    vals = [
        c * v
        for c, v in zip(closes[t - n + 1 : t + 1], volumes[t - n + 1 : t + 1], strict=True)
        if v is not None
    ]
    return sum(vals) / len(vals) if len(vals) >= n // 2 else None


def ramp(composite: float, cfg: CtaConfig) -> float:
    """0 below the direction threshold, linear to 1 at the strong threshold."""
    a = abs(composite)
    if a < cfg.direction_threshold:
        return 0.0
    span = cfg.strong_threshold - cfg.direction_threshold
    return min(1.0, 0.5 + 0.5 * (a - cfg.direction_threshold) / span)


def size(
    equity: float,
    price: float,
    atr: float | None,
    sizing_vol: float | None,
    composite: float | None,
    regime: str | None,
    adv: float | None,
    cfg: CtaConfig,
) -> SizeResult:
    comp: dict[str, float | None] = {
        "w_risk": None,
        "w_vol": None,
        "ramp": None,
        "regime_scale": None,
        "adv_cap": None,
    }
    if (
        composite is None
        or atr is None
        or atr <= 0
        or sizing_vol is None
        or price <= 0
        or equity <= 0
    ):
        return SizeResult(0.0, 0.0, 0.0, 0.0, "INSUFFICIENT_DATA", comp)
    direction = 1 if composite > 0 else -1
    if direction < 0 and not cfg.allow_short:
        return SizeResult(0.0, 0.0, 0.0, 0.0, "SHORTS_DISABLED", comp)
    stop_frac = cfg.stop_atr * atr / price
    w_risk = cfg.risk_per_position / stop_frac
    w_vol = cfg.target_vol_per_position / max(sizing_vol, cfg.vol_floor)
    r = ramp(composite, cfg)
    sc = cfg.scale_for(regime) if regime else 1.0
    adv_cap = (cfg.max_adv_participation * adv / equity) if adv else None
    comp.update(
        {
            "w_risk": w_risk,
            "w_vol": w_vol,
            "ramp": r,
            "regime_scale": sc,
            "adv_cap": adv_cap,
            "stop_distance_pct": stop_frac,
        }
    )
    if r == 0:
        return SizeResult(0.0, 0.0, 0.0, 0.0, "BELOW_DIRECTION_THRESHOLD", comp)
    base = min(w_risk, w_vol)
    binding = "RISK_BUDGET" if w_risk <= w_vol else "VOL_TARGET"
    w = base * r * sc
    if w > cfg.max_single_weight:
        w, binding = cfg.max_single_weight, "MAX_SINGLE_WEIGHT"
    if adv_cap is None:
        binding += "+ADV_UNKNOWN"
    elif w > adv_cap:
        w, binding = adv_cap, "LIQUIDITY_ADV"
    w *= direction
    notional = w * equity
    return SizeResult(w, notional / price, notional, abs(w) * stop_frac * equity, binding, comp)
