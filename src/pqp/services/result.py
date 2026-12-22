"""Unified service result (contract `meta` + value)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Generic, TypeVar

T = TypeVar("T")

CALIBRATION = "UNVALIDATED"  # no Phase 5-8 parameter has been calibrated on real history
NO_DATA_SOURCE_CONFIGURED = "NO_DATA_SOURCE_CONFIGURED"
NO_EXECUTION = "Research only: nothing places, changes or cancels orders or touches an account."


class ContractStatus(StrEnum):
    """API contract status vocabulary, ordered from best to worst."""

    OK = "OK"
    PARTIAL = "PARTIAL"
    STALE = "STALE"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    NOT_COMPARABLE = "NOT_COMPARABLE"
    INVALID_INPUT = "INVALID_INPUT"


STATUS_ORDER: tuple[ContractStatus, ...] = tuple(ContractStatus)


class Trust(StrEnum):
    VERIFIED = "VERIFIED"
    UNVERIFIED = "UNVERIFIED"


@dataclass(frozen=True, slots=True)
class PageInfo:
    limit: int
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class ServiceResult(Generic[T]):
    """status / trust / calibration / as_of / known_at / sources / flags / errors / value.

    Invariant (enforced here, so no service can forget it): an UNVERIFIED result is never
    reported as plain OK - it is at best PARTIAL."""

    status: ContractStatus
    value: T | None = None
    trust: Trust = Trust.VERIFIED
    as_of: datetime | None = None
    known_at: datetime | None = None
    sources: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    calibration: str = CALIBRATION
    page: PageInfo | None = field(default=None)

    def __post_init__(self) -> None:
        status = ContractStatus(self.status)
        trust = Trust(self.trust)
        if trust is Trust.UNVERIFIED and status is ContractStatus.OK:
            status = ContractStatus.PARTIAL
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "trust", trust)
        for name in ("as_of", "known_at"):
            ts = getattr(self, name)
            if ts is not None and ts.utcoffset() is None:
                raise ValueError(f"ServiceResult.{name} must be timezone-aware")

    def worsened(self, status: ContractStatus, *flags: str) -> ServiceResult[T]:
        """Keep or worsen the status (never improve) and append flags."""
        return replace(
            self, status=worst_of(self.status, status), flags=_unique(self.flags + flags)
        )


def worst_of(*statuses: ContractStatus) -> ContractStatus:
    """Worst status; an empty input is INSUFFICIENT_DATA (nothing contributed)."""
    if not statuses:
        return ContractStatus.INSUFFICIENT_DATA
    return max((ContractStatus(s) for s in statuses), key=STATUS_ORDER.index)


def worst_trust(*trusts: Trust) -> Trust:
    return (
        Trust.UNVERIFIED if any(Trust(t) is Trust.UNVERIFIED for t in trusts) else (Trust.VERIFIED)
    )


def _unique(items: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


def unique(items: Iterable[str]) -> tuple[str, ...]:
    return _unique(items)


def no_data(
    as_of: datetime | None, *flags: str, trust: Trust = Trust.VERIFIED, errors: Iterable[str] = ()
) -> ServiceResult[T]:
    """INSUFFICIENT_DATA with value None (contract: data=null)."""
    return ServiceResult(
        ContractStatus.INSUFFICIENT_DATA,
        None,
        trust,
        as_of,
        None,
        (),
        _unique(flags),
        tuple(errors),
    )


def not_configured(
    as_of: datetime | None,
    *flags: str,
    trust: Trust = Trust.VERIFIED,
) -> ServiceResult[T]:
    """No data source wired in: 200 + INSUFFICIENT_DATA + NO_DATA_SOURCE_CONFIGURED."""
    return no_data(as_of, NO_DATA_SOURCE_CONFIGURED, *flags, trust=trust)
