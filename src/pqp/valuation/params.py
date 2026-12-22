"""Phase 6 thresholds and defaults. Every value is an UNVALIDATED initial prior (no real-market
back-test; calibration belongs to Phase 7). Changing a value means a new version string."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

CALIBRATION = "UNVALIDATED"
VERSION = "valuation-v1"

# ---- point in time / freshness ----
MAX_FINANCIAL_AGE_DAYS = 550  # older fiscal data is STALE (about 1.5 years)
MAX_PRICE_AGE_DAYS = 7

# ---- DCF ----
WACC_HARD_RANGE = (0.0, 0.5)  # outside (exclusive low): INVALID_INPUT
WACC_USUAL_RANGE = (0.05, 0.15)  # outside: flagged UNUSUAL_WACC
TERMINAL_GROWTH_USUAL_RANGE = (-0.02, 0.04)  # outside: flagged
MIN_WACC_G_SPREAD = 0.01  # wacc - g below this: TERMINAL_SPREAD_THIN
EXTREME_GROWTH = 0.5  # |annual revenue growth| above this: EXTREME_GROWTH
TERMINAL_DOMINANCE = 0.75  # PV(terminal) / EV above this: TERMINAL_DOMINATED
MAX_FORECAST_YEARS = 15

# ---- relative valuation ----
MIN_PEERS = 3
MIN_HISTORY_OBS = 20  # historical multiple percentile needs at least this many PIT observations

# ---- margin of safety (premium = price / base - 1) ----
UNDERVALUED_PREMIUM = -0.20  # premium <= this: UNDERVALUED
FAIR_PREMIUM_MAX = 0.15  # premium <= this: FAIRLY_VALUED; above: OVERVALUED
# price above the Bull fair value: SEVERELY_OVERVALUED

# ---- model agreement ----
DISAGREEMENT_DISPERSION = 0.5  # (max - min) / median of method fair values above this

# ---- bubble ----
MIN_BUBBLE_COVERAGE = 0.5
SUPPORT_DAMPING = 0.5  # bubble = raw risk * (1 - SUPPORT_DAMPING * support)
BUBBLE_BANDS = ((70.0, "EXTREME"), (50.0, "HIGH"), (30.0, "ELEVATED"), (0.0, "LOW"))
EVIDENCE_WEIGHT: Mapping[str, float] = MappingProxyType({
    "CONFIRMED_FACT": 1.0, "ANALYST_OPINION": 0.5, "MEDIA_REPORT": 0.4, "MODEL_INFERENCE": 0.3,
})  # fmt: skip

# ---- confidence ----
UNVALIDATED_MODEL_CAP = 0.5
PIT_TRUST = MappingProxyType({"COMPLETE": 1.0, "INCOMPLETE": 0.7, "UNPROVEN": 0.4})
