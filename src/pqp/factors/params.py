"""Every weight, threshold and window of the Factor Library, in one place.

All values are v1 priors approved for implementation on 2026-11-14. **None of them has been
validated on historical data** (`CALIBRATION = "UNVALIDATED"`); calibration needs the backtesting
engine, which is not yet allowed. A changed value must ship as a new spec version.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from math import sqrt
from types import MappingProxyType

from pqp.core.enums import Interval

CALIBRATION = "UNVALIDATED"


BAR_MINUTES: Mapping[Interval, int] = MappingProxyType(
    {Interval.M1: 1, Interval.M5: 5, Interval.M15: 15, Interval.H1: 60, Interval.D1: 390,
     Interval.W1: 1950}
)  # fmt: skip
DAILY_VOL_FLOOR = 0.0005  # C6: 5 bp per regular session (approved initial prior, UNVALIDATED)


def _sqrt_time_floors(daily: float) -> Mapping[Interval, float]:
    """Derivation: random-walk scaling sigma_p = sigma_1d * sqrt(bar minutes / 390). Only the
    daily value was approved; every other period is derived, not calibrated (UNVALIDATED)."""
    return MappingProxyType({i: daily * sqrt(m / 390) for i, m in BAR_MINUTES.items()})


@dataclass(frozen=True, slots=True)
class VolatilityFloor:
    """C6: absolute floor of the per-bar volatility, one value per period.

    Used for sigma (returns) and, multiplied by the close, for ATR (price units), so constant
    prices never turn float64 noise into a direction. Each period has its own entry so it can be
    calibrated separately later; today all are UNVALIDATED.
    """

    per_interval: Mapping[Interval, float] = field(
        default_factory=lambda: _sqrt_time_floors(DAILY_VOL_FLOOR)
    )
    derivation: str = "sqrt-time scaling of the daily 5 bp floor"
    calibration: str = CALIBRATION

    def for_interval(self, interval: Interval) -> float:
        try:
            return self.per_interval[interval]
        except KeyError:
            raise ValueError(f"no volatility floor for {interval.value}") from None


@dataclass(frozen=True, slots=True)
class PeriodParams:
    pm: tuple[tuple[int, int], ...]  # (L, skip)
    ema: tuple[int, int, int]  # fast, medium, slow
    rs_lookback: int
    dv_window: int
    volume_base_sessions: int  # intraday: same time slot over K sessions
    volume_base_bars: int  # daily / weekly: plain average over this many bars
    bo_n: int
    bo_hold: int
    bo_decay: int
    max_lag: int
    sigma_window: int
    sigma_long_window: int
    min_history: int  # bars (1d, 1w) or sessions (intraday); C5
    vwap: str  # "session", "rolling20" or "none"


def _p(**kw: object) -> PeriodParams:
    return PeriodParams(**kw)  # type: ignore[arg-type]


PERIOD_PARAMS: Mapping[Interval, PeriodParams] = MappingProxyType({
    Interval.M5: _p(pm=((6, 0), (24, 0)), ema=(9, 21, 50), rs_lookback=24, dv_window=12,
                    volume_base_sessions=10, volume_base_bars=0, bo_n=24, bo_hold=2, bo_decay=12,
                    max_lag=2, sigma_window=156, sigma_long_window=252, min_history=11,
                    vwap="session"),
    Interval.M15: _p(pm=((4, 0), (16, 0)), ema=(9, 21, 50), rs_lookback=16, dv_window=8,
                     volume_base_sessions=10, volume_base_bars=0, bo_n=26, bo_hold=2, bo_decay=8,
                     max_lag=2, sigma_window=104, sigma_long_window=252, min_history=11,
                     vwap="session"),
    Interval.H1: _p(pm=((7, 0), (35, 0)), ema=(10, 20, 50), rs_lookback=35, dv_window=7,
                    volume_base_sessions=20, volume_base_bars=0, bo_n=35, bo_hold=2, bo_decay=7,
                    max_lag=1, sigma_window=70, sigma_long_window=252, min_history=22,
                    vwap="session"),
    Interval.D1: _p(pm=((21, 0), (63, 0), (126, 5)), ema=(20, 50, 200), rs_lookback=63,
                    dv_window=20, volume_base_sessions=0, volume_base_bars=60, bo_n=55, bo_hold=2,
                    bo_decay=10, max_lag=1, sigma_window=63, sigma_long_window=252,
                    min_history=600, vwap="rolling20"),
    Interval.W1: _p(pm=((13, 0), (26, 0), (52, 4)), ema=(10, 30, 40), rs_lookback=26,
                    dv_window=4, volume_base_sessions=0, volume_base_bars=26, bo_n=52, bo_hold=1,
                    bo_decay=4, max_lag=1, sigma_window=52, sigma_long_window=104,
                    min_history=120, vwap="none"),
})  # fmt: skip


_PERIOD_WEIGHTS: Mapping[Interval, float] = MappingProxyType(
    {Interval.M5: 10.0, Interval.M15: 15.0, Interval.H1: 20.0, Interval.D1: 35.0, Interval.W1: 20.0}
)
_STATE_CAPS: Mapping[str, float] = MappingProxyType(
    {"VALUE_TRAP": 25.0, "BEAR_RALLY": 35.0, "CHASE": 40.0, "PULLBACK": 100.0, "BASE": 70.0}
)


@dataclass(frozen=True, slots=True)
class QualityParams:
    gap_free: float = 0.05  # g <= gap_free: no penalty
    gap_max: float = 0.20  # g > gap_max: period GAPPY
    outlier_sigma: float = 8.0
    outlier_factor: float = 0.8
    winsor_sigma: float = 5.0
    lag_factor: float = 0.9  # 0 < lag <= max_lag
    min_returns: int = 20
    sigma_long_share: float = 0.1  # sigma >= 0.1 * sigma_long


@dataclass(frozen=True, slots=True)
class ConfidenceParams:
    high: float = 0.80
    medium: float = 0.60
    low: float = 0.40  # below: the score is refused
    # C8 (approved 2026-11-14): round(confidence, 6) before the thresholds; the reported
    # confidence itself stays unrounded. Shared by Momentum and Entry Safety.
    round_digits: int | None = 6


@dataclass(frozen=True, slots=True)
class MomentumSpec:
    version: str = "momentum-v1"
    calibration: str = CALIBRATION
    period_weights: Mapping[Interval, float] = field(default_factory=lambda: _PERIOD_WEIGHTS)
    family_weights: Mapping[str, float] = field(
        default_factory=lambda: MappingProxyType(
            {"T": 35.0, "R": 20.0, "V": 15.0, "B": 15.0, "O": 15.0}
        )
    )
    rs_weights: Mapping[str, float] = field(
        default_factory=lambda: MappingProxyType({"RS_mkt": 0.6, "RS_sec": 0.4})
    )
    direction_dead_zone: float = 0.10
    shrink_floor: float = 0.6  # lambda = shrink_floor + (1 - shrink_floor) * A
    k_pm: float = 2.0
    k_rs: float = 2.0
    k_ema_slope: float = 1.0
    k_vwap: float = 1.5
    k_macd: float = 0.5
    ema_slope_lag: int = 5
    macd_slope_lag: int = 3
    bo_atr_buffer: float = 0.25
    bo_rv_min: float = 1.5
    bo_close_location: float = 0.7
    bo_failed_value: float = 0.5
    narrow_min_deviation: float = 10.0
    narrow_family_points: float = 1.0
    narrow_share: float = 0.75
    conflict_points: float = 1.0
    periods: Mapping[Interval, PeriodParams] = field(default_factory=lambda: PERIOD_PARAMS)
    quality: QualityParams = field(default_factory=QualityParams)
    confidence: ConfidenceParams = field(default_factory=ConfidenceParams)
    vol_floor: VolatilityFloor = field(default_factory=VolatilityFloor)


@dataclass(frozen=True, slots=True)
class SafetySpec:
    version: str = "entry-safety-v1"
    calibration: str = CALIBRATION
    min_history: int = 270  # C5
    weights: Mapping[str, float] = field(
        default_factory=lambda: MappingProxyType(
            {"X": 25.0, "P": 20.0, "Vo": 15.0, "H": 10.0, "Dv": 10.0, "En": 10.0, "St": 10.0}
        )
    )
    neutral: float = 0.5  # C1: missing sub-scores / components
    state_caps: Mapping[str, float] = field(default_factory=lambda: _STATE_CAPS)
    state_structure: Mapping[str, float] = field(
        default_factory=lambda: MappingProxyType(
            {"VALUE_TRAP": 0.0, "BEAR_RALLY": 0.2, "CHASE": 0.4, "PULLBACK": 1.0, "BASE": 0.6}
        )
    )
    dd_guard_threshold: float = 0.25
    dd_guard_cap: float = 50.0
    extension_ramp: tuple[float, float] = (0.67, 1.33)
    extension_divisors: tuple[float, float, float, float] = (3.0, 5.0, 7.0, 9.0)
    chase_extension: float = 1.0  # C12: on max(devA20/3, devA50/5) only
    chase_rsi: float = 75.0
    chase_support_atr: float = 4.0
    chase_ret10_z: float = 3.0
    support_band: tuple[float, float, float] = (0.3, 2.0, 4.0)
    support_near_value: float = 0.6
    atr_pct_ramp: tuple[float, float] = (0.02, 0.06)
    rsi_daily_ramp: tuple[float, float] = (65.0, 80.0)
    rsi_hourly_ramp: tuple[float, float] = (75.0, 90.0)
    overheat_weights: tuple[float, float] = (0.7, 0.3)  # C2: daily, hourly
    divergence_penalties: tuple[float, float, float] = (0.5, 0.3, 0.6)
    distribution_window: int = 25
    environment_weights: tuple[float, float] = (0.6, 0.4)  # market, sector
    vt_drawdown: float = 0.25
    vt_distribution_days: int = 5
    pb_range_atr: tuple[float, float] = (1.0, 3.0)
    pb_rsi: tuple[float, float] = (40.0, 55.0)
    br_rsi_max: float = 60.0
    grades: tuple[float, float, float] = (75.0, 55.0, 35.0)
    quality: QualityParams = field(default_factory=QualityParams)
    confidence: ConfidenceParams = field(default_factory=ConfidenceParams)
    vol_floor: VolatilityFloor = field(default_factory=VolatilityFloor)


MOMENTUM_V1 = MomentumSpec()
ENTRY_SAFETY_V1 = SafetySpec()

QUADRANT_HIGH = 60.0
QUADRANT_LOW = 40.0
