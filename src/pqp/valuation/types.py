"""Shared status vocabulary for Phase 6."""

from __future__ import annotations

from enum import StrEnum
from math import isfinite

NO_ADVICE = (
    "Valuation research only - not a buy or sell instruction; nothing here places, cancels or "
    "changes orders. Thresholds UNVALIDATED."
)


class Status(StrEnum):
    OK = "OK"
    MISSING = "MISSING"  # required input not available
    NOT_APPLICABLE = "NOT_APPLICABLE"  # metric meaningless here (e.g. PE with negative EPS)
    NOT_COMPARABLE = "NOT_COMPARABLE"  # peers / sources cannot be compared
    INVALID_INPUT = "INVALID_INPUT"  # mathematically or economically invalid parameters
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    NOT_MEANINGFUL = "NOT_MEANINGFUL"  # computed, but the result cannot be used (e.g. TV < 0)


class PitStatus(StrEnum):
    COMPLETE = "COMPLETE"  # every datum used has known_at <= as_of
    INCOMPLETE = "INCOMPLETE"  # some datum proven only by published_at (known_at missing)
    UNPROVEN = "UNPROVEN"  # some datum has no timestamp proving it was public at as_of


class ValuationStatus(StrEnum):
    UNDERVALUED = "UNDERVALUED"
    FAIRLY_VALUED = "FAIRLY_VALUED"
    OVERVALUED = "OVERVALUED"
    SEVERELY_OVERVALUED = "SEVERELY_OVERVALUED"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"


NON_FINITE = "NON_FINITE"  # reason prefix: a computed result is not representable (V-21 / V-22)


def finite(x: object) -> bool:
    """True for a real, finite number (int / float, not bool). NaN and +/-Infinity are never
    valid valuation inputs or results: NaN defeats ordinary comparisons, so every public entry
    point checks with this instead of relying on range tests."""
    if not isinstance(x, (int, float)) or isinstance(x, bool):
        return False
    try:  # R6-05: an int beyond the float range is not a representable finite number
        return isfinite(float(x))
    except OverflowError:
        return False


def check_finite(name: str, x: object) -> None:
    if not finite(x):
        raise ValueError(f"{name} must be a finite number, got {x!r}")
