"""Helpers shared by both scores (confidence levels, rounding). Holds no score logic, so
Entry Safety never needs to import the Momentum module."""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal

from pqp.factors.params import ConfidenceParams
from pqp.factors.types import ConfidenceLevel


def confidence_level(conf: float, cp: ConfidenceParams) -> ConfidenceLevel:
    """Thresholds 0.80 / 0.60 / 0.40 (inclusive lower bounds); below 0.40 the score is refused.
    Raw float64 comparison unless C8 rounding is configured."""
    value = conf if cp.round_digits is None else round(conf, cp.round_digits)
    if value >= cp.high:
        return ConfidenceLevel.HIGH
    if value >= cp.medium:
        return ConfidenceLevel.MEDIUM
    if value >= cp.low:
        return ConfidenceLevel.LOW
    return ConfidenceLevel.INSUFFICIENT


def round2(x: float) -> float:
    """Round half-even to 2 decimals (the displayed score; grades use this value)."""
    return float(Decimal(repr(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))
