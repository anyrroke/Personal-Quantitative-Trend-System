"""Pure-computation Factor Library (P1): Momentum Score and Entry Safety Score.

No database, network, file writes or persistence. Callers hand in admitted bars; the library
returns scores with factor explanations. All weights and thresholds are UNVALIDATED priors.
"""

from pqp.factors.dual import evaluate, quadrant
from pqp.factors.entry_safety import compute_entry_safety
from pqp.factors.momentum import compute_momentum
from pqp.factors.params import CALIBRATION, ENTRY_SAFETY_V1, MOMENTUM_V1, MomentumSpec, SafetySpec
from pqp.factors.types import (
    BarPoint,
    CalendarInfo,
    ConfidenceLevel,
    DualScore,
    FactorInput,
    FactorStatus,
    FactorValue,
    MomentumResult,
    PriceSeries,
    Quadrant,
    SafetyResult,
    SafetyState,
)
from pqp.factors.validation import FactorInputError

__all__ = [
    "CALIBRATION",
    "ENTRY_SAFETY_V1",
    "MOMENTUM_V1",
    "BarPoint",
    "CalendarInfo",
    "ConfidenceLevel",
    "DualScore",
    "FactorInput",
    "FactorInputError",
    "FactorStatus",
    "FactorValue",
    "MomentumResult",
    "MomentumSpec",
    "PriceSeries",
    "Quadrant",
    "SafetyResult",
    "SafetySpec",
    "SafetyState",
    "compute_entry_safety",
    "compute_momentum",
    "evaluate",
    "quadrant",
]
