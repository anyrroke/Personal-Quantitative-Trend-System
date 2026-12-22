"""Shared vocabulary for Phase 7."""

from __future__ import annotations

from enum import StrEnum
from math import isfinite

CALIBRATION = "UNVALIDATED"
NO_TRADING = (
    "Historical simulation only - no order is sent, no broker or account is touched. "
    "Back-tested results are not a forecast and do not imply future returns."
)
PERIODS_PER_YEAR = 252
MARKET = 0  # instrument_id for market-level signals (e.g. regime), applies to every instrument
PHASE6_SOURCE_PREFIX = "phase6-valuation"
PHASE6_SIGNAL_PREFIX = "valuation."  # reserved signal namespace of Phase 6 outputs (T-18)
PHASE6_DEFAULT = "DISABLED"  # strategies ignore UNVERIFIED inputs unless allow_unverified
PHASE6_REVIEW_STATUS = "PENDING_SECOND_INDEPENDENT_REVIEW"  # V-15 / V-16 not yet re-reviewed


class Status(StrEnum):
    OK = "OK"
    PARTIAL = "PARTIAL"  # RR-10: a result with a disclosed defect (see warnings), not plain OK
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    INVALID_INPUT = "INVALID_INPUT"


class Trust(StrEnum):
    VERIFIED = "VERIFIED"
    UNVERIFIED = "UNVERIFIED"  # e.g. Phase 6 valuation outputs pending independent review


class Fill(StrEnum):
    NEXT_OPEN = "NEXT_OPEN"  # default: decide at the close, fill at the next session's open
    NEXT_CLOSE = "NEXT_CLOSE"
    SAME_CLOSE = "SAME_CLOSE"  # decide and fill at the same close: flagged UNREALISTIC_FILL


def finite(x: object) -> bool:
    if not isinstance(x, (int, float)) or isinstance(x, bool):
        return False
    try:  # an int beyond the float range is not a representable finite number (R6-05 pattern)
        return isfinite(float(x))
    except OverflowError:
        return False


def check_finite(name: str, x: object) -> None:
    if not finite(x):
        raise ValueError(f"{name} must be a finite number, got {x!r}")
