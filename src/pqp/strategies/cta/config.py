"""CTA-1 parameters (`cta-v1`). Every number the engine uses lives here, is versioned and is
hashed into each result (`params_hash`). All values are UNVALIDATED priors from the classic CTA
literature (time-series momentum, Donchian/turtle breakouts, volatility targeting), not fitted
to the observation pool."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from typing import Any

VERSION = "cta-v1"
CALIBRATION = "UNVALIDATED"
TIMEFRAMES = ("1d", "4h", "1h", "30m", "15m")
FAMILIES = ("momentum", "moving_average", "breakout", "vol_trend", "multi_timeframe")

# The observation pool, sectors and ticker aliases are configuration (config/cta_universe.yaml,
# loaded by the service layer), not code.


@dataclass(frozen=True, slots=True)
class CtaConfig:
    # 3.1 time-series momentum
    momentum_lookbacks: tuple[int, ...] = (20, 60, 120, 250)
    momentum_weights: tuple[float, ...] = (0.1, 0.2, 0.3, 0.4)
    momentum_vol_window: int = 60
    momentum_z_scale: float = 1.0  # signal = clip(z / scale, -1, 1)
    # 3.2 moving averages
    ema_windows: tuple[int, ...] = (20, 50, 100, 200)
    sma_windows: tuple[int, ...] = (50, 200)
    ma_slope_window: int = 20
    cross_recent_days: int = 20
    # 3.3 Donchian
    breakout_fast: int = 20
    breakout_slow: int = 55
    exit_fast: int = 20  # the 20-day system exits on a 20-day low (spec 3.3)
    exit_slow: int = 55  # the 55-day system exits on a 55-day low (spec 3.3)
    breakout_atr_filter: float = 0.25  # close must clear the channel by this many ATRs
    # 3.4 volatility
    atr_window: int = 20
    hv_windows: tuple[int, ...] = (20, 60)
    ewma_lambda: float = 0.94
    vol_floor: float = 0.15  # annualised; low volatility never sizes above this floor
    vol_trend_ema: int = 100
    vol_trend_atr_scale: float = 3.0
    # 3.5 regime
    adx_window: int = 14
    adx_trending: float = 25.0
    adx_ranging: float = 20.0
    persistence_window: int = 20
    persistence_trending: float = 0.7
    high_vol_percentile: float = 0.9
    high_vol_ratio: float = 1.5
    regime_lookback: int = 252
    # 3.6 multi-timeframe (weights renormalised over the timeframes that have data)
    timeframe_weights: tuple[tuple[str, float], ...] = (
        ("1d", 0.35),
        ("4h", 0.30),
        ("1h", 0.20),
        ("30m", 0.10),
        ("15m", 0.05),
    )
    intraday_fast: int = 20
    intraday_slow: int = 50
    extended_max_influence: float = 0.10  # pre/post can only damp the short-term score
    # 4 ensemble
    family_weights: tuple[tuple[str, float], ...] = (
        ("momentum", 0.30),
        ("moving_average", 0.20),
        ("breakout", 0.20),
        ("vol_trend", 0.10),
        ("multi_timeframe", 0.20),
    )
    correlation_window: int = 250
    direction_threshold: float = 0.20  # |composite| above -> LONG / SHORT
    strong_threshold: float = 0.50
    regime_scale: tuple[tuple[str, float], ...] = (
        ("TRENDING", 1.0),
        ("TRANSITION", 0.75),
        ("RANGING", 0.5),
        ("HIGH_VOLATILITY", 0.5),
    )
    # sizing (research / simulation only)
    risk_per_position: float = 0.005  # equity at risk to the stop
    stop_atr: float = 3.0
    target_vol_per_position: float = 0.10
    max_single_weight: float = 0.20
    max_gross: float = 1.5
    max_net: float = 1.0
    adv_window: int = 20
    max_adv_participation: float = 0.01  # position notional <= 1% of 20-day dollar volume
    allow_short: bool = True
    # portfolio risk
    portfolio_target_vol: float = 0.12
    max_sector_weight: float = 0.40
    max_heat: float = 0.06  # sum of |weight| x distance to stop
    max_drawdown_alert: float = 0.15
    # back-test
    rebalance_band: float = 0.25  # trade when |target - held| > band x |target|
    short_borrow_bps: float = 50.0  # annual borrow cost for short positions
    initial_equity: float = 1_000_000.0
    warmup: int = 260
    universe: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if len(self.momentum_lookbacks) != len(self.momentum_weights):
            raise ValueError("momentum_lookbacks and momentum_weights differ in length")
        for name, w in (*self.timeframe_weights, *self.family_weights):
            if w < 0:
                raise ValueError(f"negative weight for {name}")
        if not 0 < self.direction_threshold < self.strong_threshold < 1:
            raise ValueError("need 0 < direction_threshold < strong_threshold < 1")

    def tf_weights(self) -> dict[str, float]:
        return dict(self.timeframe_weights)

    def fam_weights(self) -> dict[str, float]:
        return dict(self.family_weights)

    def scale_for(self, regime: str) -> float:
        return dict(self.regime_scale).get(regime, 0.5)

    def snapshot(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("universe")
        return d

    def params_hash(self) -> str:
        blob = json.dumps(self.snapshot(), sort_keys=True, default=str).encode()
        return hashlib.sha256(blob).hexdigest()[:12]

    def with_(self, **kw: Any) -> CtaConfig:
        return replace(self, **kw)

    def record(self) -> dict[str, Any]:
        return {
            "version": VERSION,
            "params_hash": self.params_hash(),
            "calibration": CALIBRATION,
            "params": self.snapshot(),
        }


DEFAULT = CtaConfig()


def normalize_symbol(s: str, aliases: Mapping[str, str] | None = None) -> str:
    s = s.strip().upper()
    return (aliases or {}).get(s, s)
