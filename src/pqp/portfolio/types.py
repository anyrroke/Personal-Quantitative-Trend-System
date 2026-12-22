"""Shared vocabulary of the Phase 8 portfolio / risk layer (WP8-0)."""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from math import isfinite

VERSION = "portfolio-v1"
CALIBRATION = "UNVALIDATED"  # every threshold / limit / parameter is a prior, not calibrated
PERIODS_PER_YEAR = 252
NO_EXECUTION = (
    "Portfolio and risk analysis for a human decision only - suggestions, not orders. Nothing "
    "here places, cancels or changes orders, rebalances, or touches a broker or an account."
)


class Status(StrEnum):
    OK = "OK"
    PARTIAL = "PARTIAL"  # computed on a subset; the excluded part is listed
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"  # required data missing / too short / stale
    NOT_COMPARABLE = "NOT_COMPARABLE"  # e.g. a different currency without FX
    INVALID_INPUT = "INVALID_INPUT"  # invalid / non-finite input or non-representable result


STATUS_ORDER = (Status.OK, Status.PARTIAL, Status.INSUFFICIENT_DATA, Status.NOT_COMPARABLE,
                Status.INVALID_INPUT)  # fmt: skip


def worst(statuses: Sequence[Status]) -> Status:
    return max(statuses, key=STATUS_ORDER.index) if statuses else Status.INSUFFICIENT_DATA


class Trust(StrEnum):
    VERIFIED = "VERIFIED"
    UNVERIFIED = "UNVERIFIED"  # e.g. Phase 6 valuation pending independent review


def finite(x: object) -> bool:
    """A real, finite number (int / float, not bool): NaN and +-Infinity are never valid."""
    if not isinstance(x, (int, float)) or isinstance(x, bool):
        return False
    try:  # an int beyond the float range is not a representable finite number (R6-05 pattern)
        return isfinite(float(x))
    except OverflowError:
        return False


class Errors:
    """Collects 'field: problem' validation errors (never raises on bad data)."""

    def __init__(self) -> None:
        self.items: list[str] = []

    def add(self, msg: str) -> None:
        self.items.append(msg)

    def num(self, name: str, x: object, lo: float | None = None, hi: float | None = None,
            lo_open: bool = False, hi_open: bool = False) -> bool:  # fmt: skip
        if x is None:
            self.items.append(f"{name}: MISSING")
            return False
        if not finite(x):
            self.items.append(f"{name}: not a finite number ({x!r})")
            return False
        v = float(x)  # type: ignore[arg-type]
        if lo is not None and (v < lo or (lo_open and v == lo)):
            self.items.append(f"{name}: {v!r} below {'(' if lo_open else '['}{lo}")
            return False
        if hi is not None and (v > hi or (hi_open and v == hi)):
            self.items.append(f"{name}: {v!r} above {hi}{')' if hi_open else ']'}")
            return False
        return True


class NonFinite(ArithmeticError):
    pass


def chk(label: str, x: float) -> float:
    """Every intermediate / result goes through this: a non-finite value is an error, never a
    clipped, zeroed or replaced number."""
    if not finite(x):
        raise NonFinite(f"{label} not finite ({x!r})")
    return x
