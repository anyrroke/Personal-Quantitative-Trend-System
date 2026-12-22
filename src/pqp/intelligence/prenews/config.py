"""Configurable, documented thresholds (rule version `prenews-v1`). Every number is an UNVALIDATED
starting value: no threshold is claimed to be universally valid. Strength scores are robust
z-scores / percentiles against the subject's OWN history (time-of-day adjusted for intraday
volume), so the thresholds compare like with like rather than fixed absolute levels."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

RULE_VERSION = "prenews-v1"

# prior reliability of each source family / provider (0..1) - configuration, not a measurement
DEFAULT_RELIABILITY: Mapping[str, float] = MappingProxyType({
    "kalshi": 0.7, "yahoo_market": 0.6, "yahoo_options": 0.55, "yahoo_news": 0.6,
    "gdelt": 0.4, "sec_edgar": 0.95, "company_press_release": 0.95, "official": 0.95,
    "unknown": 0.3,
})  # fmt: skip


@dataclass(frozen=True)
class PreNewsConfig:
    rule_version: str = RULE_VERSION
    # --- baselines -----------------------------------------------------------------------
    min_history: int = 20  # observations needed before any score is computed (else no signal)
    tod_baseline_sessions: int = 10  # sessions in the time-of-day volume baseline
    mad_floor: float = 1e-9  # MAD below this -> degenerate (no score)
    # --- single-signal qualification (|robust z| or percentile) ---------------------------
    z_threshold: float = 3.0  # robust z (MAD-scaled) needed for one signal to qualify
    percentile_threshold: float = 0.98  # alternative: value above this share of its history
    rvol_threshold: float = 3.0  # time-of-day relative volume
    persistence_bars: int = 2  # consecutive qualifying observations to count as persistent
    max_signal_age_s: float = 3 * 3600  # a signal older than this is stale -> ignored
    # --- prediction markets ----------------------------------------------------------------
    prob_horizon_bars: int = 15  # change measured over this many candles (e.g. 15 x 1 min)
    min_market_volume: float = 50.0  # contracts in the window; below -> LOW_LIQUIDITY flag
    max_spread: float = 0.10  # USD; wider -> spread anomaly / low-quality price
    # --- news clusters -----------------------------------------------------------------------
    news_window_s: float = 2 * 3600
    news_min_sources: int = 3  # distinct sources about one entity inside the window
    # --- cross asset -------------------------------------------------------------------------
    sync_min_share: float = 0.6  # share of related assets moving the same way with |z| >= 2
    sync_z: float = 2.0
    # --- levels ------------------------------------------------------------------------------
    level2_evidence: float = 1.2  # combined independent evidence (see levels.py)
    level3_evidence: float = 2.2
    level3_min_persistence: int = 2
    high_severity_categories: frozenset[str] = frozenset({
        "LEADERSHIP", "M&A", "REGULATORY", "LEGAL", "GUIDANCE", "GOVERNMENT"})  # fmt: skip
    # --- historical false-positive priors per signal kind (replay can update them) ----------
    false_positive_rate: Mapping[str, float] = field(default_factory=lambda: MappingProxyType({}))
    default_false_positive_rate: float = 0.5  # unknown -> assume half the alerts are noise
    reliability: Mapping[str, float] = field(default_factory=lambda: DEFAULT_RELIABILITY)
    # --- monitoring frequency ------------------------------------------------------------------
    base_interval_s: float = 300.0
    boosted_interval_s: float = 60.0  # never below a provider's own minimum interval
    dedup_window_s: float = 6 * 3600  # one alert per event cluster inside this window


DEFAULT_CONFIG = PreNewsConfig()
