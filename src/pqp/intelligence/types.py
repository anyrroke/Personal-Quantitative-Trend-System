"""Shared vocabulary of the Phase 5 intelligence layer (pure data)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

NO_EXECUTION = (
    "Automated Opportunity Detection, Human Trading Decision, No Automated Execution - "
    "analysis only; nothing here places, cancels or changes orders"
)


class Direction(StrEnum):
    UP = "UP"
    DOWN = "DOWN"
    FLAT = "FLAT"
    UNKNOWN = "UNKNOWN"  # not enough data - never treated as FLAT


class SignalStatus(StrEnum):
    """How much a signal can be relied on (ordered from usable to unusable)."""

    OK = "OK"  # only possible once the model is validated (Phase 7); not reachable in v1
    UNVERIFIED_SIGNAL = "UNVERIFIED_SIGNAL"  # data fine, model not validated on history
    NOT_COMPARABLE = "NOT_COMPARABLE"  # sources disagree in kind (feed / basis / currency)
    STALE_DATA = "STALE_DATA"  # newest data too old for the signal's horizon
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"  # required inputs missing


@dataclass(frozen=True, slots=True)
class DataContext:
    """What the caller knows about the data behind a signal. Plain strings on purpose: the
    intelligence layer depends on no market-data module (values come from the Phase 3C
    contract: FeedType / TimestampBasis / xsrc agreement)."""

    source: str
    data_as_of: datetime | None  # newest bar / quote time actually used (None = unknown)
    feed: str = "UNKNOWN"  # REALTIME / DELAYED / FROZEN / DELAYED_FROZEN / HISTORICAL / UNKNOWN
    timestamp_basis: str = "UNKNOWN"
    mapping_verified: bool = False  # symbol mapping verified against the vendor
    cross_source: str | None = None  # AGREE / DIVERGE / NOT_COMPARABLE / None (single source)
    notes: tuple[str, ...] = field(default_factory=tuple)
