"""Inputs and outputs of the Factor Library (pure data, no behaviour beyond validation).

The library never reads a database or the network: callers load admitted bars (e.g. through
`pqp.market_data.access.load_bars`) and pass them in as `PriceSeries`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from types import MappingProxyType

from pqp.core.enums import AssetType, Interval, MarketSession, PriceAdjustment

PERIODS: tuple[Interval, ...] = (Interval.M5, Interval.M15, Interval.H1, Interval.D1, Interval.W1)

_EMPTY: Mapping[str, int] = MappingProxyType({})


class FactorStatus(StrEnum):
    OK = "OK"
    MISSING = "MISSING"
    NOT_APPLICABLE = "NOT_APPLICABLE"  # structurally absent (e.g. no volume for an index)
    STALE = "STALE"
    INSUFFICIENT_HISTORY = "INSUFFICIENT_HISTORY"
    BASIS_INVALID = "BASIS_INVALID"
    GAPPY = "GAPPY"
    DEGENERATE = "DEGENERATE"  # e.g. constant prices: volatility is zero


# statuses that count as "missing" (neutral value, lower coverage)
UNAVAILABLE = frozenset(FactorStatus) - {FactorStatus.OK, FactorStatus.NOT_APPLICABLE}


class ConfidenceLevel(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    INSUFFICIENT = "INSUFFICIENT"


class Quadrant(StrEnum):
    HIGH_MOMENTUM_HIGH_SAFETY = "HIGH_MOMENTUM_HIGH_SAFETY"
    HIGH_MOMENTUM_LOW_SAFETY = "HIGH_MOMENTUM_LOW_SAFETY"
    LOW_MOMENTUM_HIGH_SAFETY = "LOW_MOMENTUM_HIGH_SAFETY"
    LOW_MOMENTUM_LOW_SAFETY = "LOW_MOMENTUM_LOW_SAFETY"
    MIXED = "MIXED"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"


class SafetyState(StrEnum):
    VALUE_TRAP = "VALUE_TRAP"
    BEAR_RALLY = "BEAR_RALLY"
    CHASE = "CHASE"
    PULLBACK = "PULLBACK"
    BASE = "BASE"


# ---- inputs -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BarPoint:
    """One bar as handed over by the caller. `ts` is the bar start (pqp.calendar convention)."""

    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float | None
    is_final: bool = True
    session: MarketSession | None = None


@dataclass(frozen=True, slots=True)
class PriceSeries:
    instrument_id: int
    symbol: str
    asset_type: AssetType
    interval: Interval
    basis: PriceAdjustment
    source: str
    bars: tuple[BarPoint, ...]
    # counts excluded by the admission layer (by admission class)
    excluded: Mapping[str, int] = field(default_factory=lambda: _EMPTY)
    manifest_id: str | None = None
    split_dates: tuple[date, ...] = ()  # known splits (exchange-local dates), for the basis check


@dataclass(frozen=True, slots=True)
class FactorInput:
    as_of: datetime
    series: Mapping[Interval, PriceSeries]
    market_benchmark: Mapping[Interval, PriceSeries] | None = None
    sector_benchmark: Mapping[Interval, PriceSeries] | None = None
    calendar_code: str = "NYSE"
    # vendor-neutral extension slot (fundamentals, option chains, flow...); v1 ignores it
    extensions: Mapping[str, object] = field(default_factory=dict)


# ---- outputs ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FactorValue:
    name: str
    family: str
    period: Interval | None
    raw: float | None
    normalized: float | None
    weight: float  # effective weight share within the score (0..1)
    contribution: float  # points relative to the neutral 50
    status: FactorStatus
    note: str | None = None


@dataclass(frozen=True, slots=True)
class PeriodQuality:
    interval: Interval
    status: FactorStatus
    bars_used: int
    last_bar_ts: datetime | None
    gap_ratio: float
    lag: int | None
    q_gap: float
    q_out: float
    q_fresh: float
    q_grid: float
    q_valid: float
    excluded: Mapping[str, int]
    flags: tuple[str, ...] = ()

    @property
    def q(self) -> float:
        return self.q_gap * self.q_out * self.q_fresh * self.q_grid * self.q_valid


@dataclass(frozen=True, slots=True)
class CalendarInfo:
    code: str
    package: str
    version: str
    engine: str
    engine_version: str
    sessions_sha256: str
    first_session: date | None
    last_session: date | None


@dataclass(frozen=True, slots=True)
class PeriodScore:
    interval: Interval
    available: bool
    score: float  # S_p in [-1, 1]; 0 when unavailable
    coverage: float
    quality: PeriodQuality
    families: Mapping[str, float]  # s_F
    family_status: Mapping[str, FactorStatus]


@dataclass(frozen=True, slots=True)
class MomentumResult:
    spec: str
    calibration: str
    score: float | None  # rounded to 2 decimals (half-even)
    score_exact: float | None  # unrounded; 50 + sum(contributions) == score_exact
    grade: str | None
    confidence: float
    confidence_level: ConfidenceLevel
    agreement: float  # A
    conflict: float  # K = 1 - A
    shrink_factor: float  # lambda
    raw_composite: float  # S before shrinking
    periods: Mapping[Interval, PeriodScore]
    factors: tuple[FactorValue, ...]
    family_contributions: Mapping[str, float]
    top_contributors: tuple[str, ...]
    conflicts: tuple[str, ...]
    flags: tuple[str, ...]
    explanation: tuple[str, ...]
    refusal_reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SafetyResult:
    spec: str
    calibration: str
    score: float | None  # rounded to 2 decimals (half-even)
    score_exact: float | None  # 50 + sum(contributions) + cap_adjustment == score_exact
    base: float | None
    cap: float | None
    cap_adjustment: float
    binding_cap: str  # NONE / STATE / DD
    state: SafetyState | None
    grade: str | None
    confidence: float
    confidence_level: ConfidenceLevel
    measures: Mapping[str, float | bool | str | None]
    factors: tuple[FactorValue, ...]
    flags: tuple[str, ...]
    explanation: tuple[str, ...]
    refusal_reasons: tuple[str, ...]
    # R5-06: why there is no score - OK / STALE (old or frozen prices) / INSUFFICIENT_DATA /
    # INVALID_INPUT (unusable price basis); malformed input still raises FactorInputError
    data_status: str = "OK"


@dataclass(frozen=True, slots=True)
class DualScore:
    momentum: MomentumResult
    entry_safety: SafetyResult
    quadrant: Quadrant
    interpretation: str
    notes: tuple[str, ...]
    calendar: CalendarInfo
    input_digest: str
    manifest_ids: tuple[str, ...]  # data manifests of the admitted bars (load_bars)
