"""Coordination parameters (`coordination-config-v1`). Every threshold is configuration
(config/portfolio_risk.yaml, section `coordination`), versioned and hashed into each result."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields
from typing import Any

from pqp.portfolio_risk.common import RiskError, fingerprint

VERSION = "coordination-config-v1"


@dataclass(frozen=True)
class CoordinationConfig:
    version: str = VERSION
    # normalized direction from a score in [-1, 1]
    directional_threshold: float = 0.2
    strong_threshold: float = 0.6
    # time horizon of each multi-timeframe row (CTA daily ensemble = MEDIUM)
    timeframe_horizons: Mapping[str, str] = field(
        default_factory=lambda: {
            "1d": "MEDIUM",
            "4h": "SHORT",
            "1h": "SHORT",
            "30m": "INTRADAY",
            "15m": "INTRADAY",
        }
    )
    # freshness: maximum age before a signal is STALE
    max_age_days: Mapping[str, float] = field(
        default_factory=lambda: {"CTA": 4.0, "MTF": 4.0, "OPTIONS": 1.0, "DCF": 120.0}
    )
    # options: risk reversal (call25 IV - put25 IV) that maps to a full +-1 score
    rr25_full_scale: float = 0.05
    # sizing: staged entry when timing conflicts (share of the risk-allowed increase taken now)
    timing_conflict_scale: float = 0.5
    # confirmation / valuation conflicts do not resize by default (shown, not hidden)
    confirmation_conflict_scale: float = 1.0
    valuation_conflict_scale: float = 1.0
    severe_valuation_scale: float = 1.0
    # market regime from the benchmark CTA row
    regime_benchmark: str = "SPY"
    low_vol_percentile: float = 0.2
    # price consistency between sources (data conflict)
    price_mismatch_tolerance: float = 0.02
    # marginal-risk probe for diversifiers (weight added from cash)
    probe_weight: float = 0.01

    def __post_init__(self) -> None:
        if not 0 < self.directional_threshold < self.strong_threshold <= 1:
            raise RiskError("need 0 < directional_threshold < strong_threshold <= 1")
        for k in ("timing_conflict_scale", "confirmation_conflict_scale",
                  "valuation_conflict_scale", "severe_valuation_scale"):  # fmt: skip
            v = getattr(self, k)
            if not 0 <= v <= 1:
                raise RiskError(f"{k} must be in [0, 1]")

    @classmethod
    def from_mapping(cls, m: Mapping[str, Any] | None) -> CoordinationConfig:
        if not m:
            return cls()
        names = {f.name for f in fields(cls)}
        unknown = set(m) - names
        if unknown:
            raise RiskError(f"unknown coordination keys: {sorted(unknown)}")
        kw: dict[str, Any] = {k: (dict(v) if isinstance(v, Mapping) else v) for k, v in m.items()}
        return cls(**kw)

    def record(self) -> dict[str, Any]:
        d = asdict(self)
        d["timeframe_horizons"] = dict(self.timeframe_horizons)
        d["max_age_days"] = dict(self.max_age_days)
        return d | {"hash": fingerprint(d)}
