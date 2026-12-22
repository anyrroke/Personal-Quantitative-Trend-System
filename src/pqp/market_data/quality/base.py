"""Data-quality contract: checks produce issues; issues drive status and score.

A check never mutates or drops data. It returns QualityIssue objects that the ingestion
layer writes to dq.events and uses to set quality_status / quality_score on the records.
Applicability is decided from the instrument's AssetProfile (indices have no bid/ask or
volume; ETFs and stocks do), never by assuming every instrument is a common stock.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from pydantic import Field

from pqp.core.asset_profiles import AssetProfile
from pqp.core.enums import AssetType, CheckType, Interval, QualityStatus, Severity
from pqp.core.models import DomainModel, SourcedData
from pqp.core.models.base import UtcDatetime


class QualityIssue(DomainModel):
    """One finding. Maps to dq.events."""

    check_type: CheckType
    severity: Severity
    message: str
    source: str | None = None
    instrument_id: int | None = None
    interval: Interval | None = None
    affected_from: UtcDatetime | None = None
    affected_to: UtcDatetime | None = None
    record_ref: dict[str, Any] = Field(default_factory=dict)
    details: dict[str, Any] = Field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Thresholds:
    """Per-asset-type tolerances. Defaults are starting points to be tuned with real data."""

    max_abs_return_1m: Decimal = Decimal("0.10")  # |close/prev_close - 1| for 1m bars
    max_abs_return_1d: Decimal = Decimal("0.35")
    cross_source_tolerance: Decimal = Decimal("0.005")  # 0.5% close-to-close
    max_quote_latency_s: float = 5.0
    max_future_skew_s: float = 5.0  # source_ts later than received_at by more = clock issue
    volume_spike_factor: Decimal = Decimal(20)  # vs rolling median


DEFAULT_THRESHOLDS: dict[AssetType, Thresholds] = {
    AssetType.STOCK: Thresholds(),
    AssetType.ETF: Thresholds(
        max_abs_return_1d=Decimal("0.25"), cross_source_tolerance=Decimal("0.003")
    ),
    AssetType.INDEX: Thresholds(
        max_abs_return_1m=Decimal("0.03"),
        max_abs_return_1d=Decimal("0.15"),
        cross_source_tolerance=Decimal("0.002"),
        max_quote_latency_s=20.0,  # many feeds publish index levels every few seconds
    ),
}


@dataclass(frozen=True, slots=True)
class CheckContext:
    instrument_id: int
    profile: AssetProfile
    thresholds: Thresholds
    interval: Interval | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class QualityCheck(Protocol):
    check_type: CheckType

    def applies_to(self, context: CheckContext) -> bool: ...

    def run(self, records: Sequence[SourcedData], context: CheckContext) -> list[QualityIssue]: ...


# ---- scoring --------------------------------------------------------------------------------

# Component weights (sum 1). completeness: share of expected records present;
# validity: share without ERROR issues; timeliness: latency vs threshold;
# consistency: agreement with other sources (1.0 when no second source exists).
SCORE_WEIGHTS = {"completeness": 0.30, "validity": 0.35, "timeliness": 0.15, "consistency": 0.20}


def combine_score(components: dict[str, float]) -> int:
    """Weighted 0-100 score from components in [0, 1]. Missing components count as 0."""
    unknown = set(components) - set(SCORE_WEIGHTS)
    if unknown:
        raise ValueError(f"unknown score components: {sorted(unknown)}")
    for name, value in components.items():
        if not 0.0 <= value <= 1.0:
            raise ValueError(f"{name}={value} outside [0, 1]")
    total = sum(SCORE_WEIGHTS[k] * components.get(k, 0.0) for k in SCORE_WEIGHTS)
    return round(total * 100)


def status_for(issues: Sequence[QualityIssue]) -> QualityStatus:
    """Record status from its issues: any ERROR/CRITICAL -> INVALID, any WARNING -> SUSPECT."""
    if any(i.severity in (Severity.ERROR, Severity.CRITICAL) for i in issues):
        return QualityStatus.INVALID
    if any(i.severity is Severity.WARNING for i in issues):
        return QualityStatus.SUSPECT
    return QualityStatus.VALID
