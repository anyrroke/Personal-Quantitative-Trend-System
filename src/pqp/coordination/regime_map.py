"""11.6 CTA market regime -> portfolio risk regime (`regime-map-v1`). The label is read from the
CTA result of the benchmark (default SPY); the risk engine never reads it - only the user's limits
are adjusted, through portfolio_risk.regime and the configurable RegimeMap.

    CTA HIGH_VOLATILITY                                    -> HIGH_VOLATILITY
    CTA TRENDING and composite >= +t                       -> BULL_TREND
    CTA TRENDING and composite <= -t                       -> BEAR_TREND
    CTA RANGING / TRANSITION and HV20 percentile <= p_low  -> LOW_VOLATILITY
    CTA RANGING                                            -> SIDEWAYS
    otherwise (TRANSITION, trending without direction)     -> TRANSITION
    no CTA result                                          -> UNKNOWN (limits unchanged)
t = directional_threshold, p_low = low_vol_percentile (configuration)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pqp.coordination.config import CoordinationConfig

VERSION = "regime-map-v1"


def classify(row: Mapping[str, Any] | None, cfg: CoordinationConfig) -> dict[str, Any]:
    if not row or row.get("regime") is None:
        return {"regime": "UNKNOWN", "source": cfg.regime_benchmark,
                "reason": "no CTA result for the benchmark"}  # fmt: skip
    r = str(row["regime"])
    comp = row.get("composite")
    pct = row.get("vol_percentile")
    t = cfg.directional_threshold
    if r == "HIGH_VOLATILITY":
        out = "HIGH_VOLATILITY"
    elif r == "TRENDING" and comp is not None and comp >= t:
        out = "BULL_TREND"
    elif r == "TRENDING" and comp is not None and comp <= -t:
        out = "BEAR_TREND"
    elif r in ("RANGING", "TRANSITION") and pct is not None and pct <= cfg.low_vol_percentile:
        out = "LOW_VOLATILITY"
    elif r == "RANGING":
        out = "SIDEWAYS"
    else:
        out = "TRANSITION"
    return {"regime": out, "source": cfg.regime_benchmark, "cta_regime": r,
            "composite": comp, "vol_percentile": pct, "date": row.get("date"),
            "rule": VERSION}  # fmt: skip
