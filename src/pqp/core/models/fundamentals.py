"""Normalized fundamental, filing and macro data (point-in-time).

Point-in-time rule: `published_at` is when the market could first see a value,
`knowledge_time` when this system first had it. Backtests filter on knowledge_time.
Indices and ETFs have no company financial statements; providers must not fabricate them.
"""

from datetime import date
from decimal import Decimal
from typing import Any

from pydantic import Field

from pqp.core.enums import FiscalPeriod, StatementType
from pqp.core.models.base import SourcedData, SourcedRecord, UtcDatetime


class FinancialFact(SourcedRecord):
    """One reported statement value (long format). Maps to fund.financial_facts."""

    statement: StatementType
    metric: str = Field(min_length=1, max_length=128)  # normalized name, e.g. "revenue"
    vendor_metric: str | None = Field(default=None, max_length=256)
    fiscal_year: int
    fiscal_period: FiscalPeriod
    period_start: date | None = None
    period_end: date
    value: Decimal | None = None
    unit: str = Field(min_length=1, max_length=32)
    published_at: UtcDatetime
    knowledge_time: UtcDatetime
    filing_id: int | None = None  # set by the ingestion layer, not by providers


class FundamentalMetric(SourcedRecord):
    """Vendor-computed snapshot metric (market cap, shares outstanding, PE...).

    Not a reported fact: it is the vendor's value as of `as_of`. Storage table is planned
    for Phase 3D (migration), so this model has no table yet.
    """

    metric: str = Field(min_length=1, max_length=128)
    value: Decimal | None = None
    unit: str = Field(min_length=1, max_length=32)
    as_of: UtcDatetime
    knowledge_time: UtcDatetime


class Filing(SourcedRecord):
    """Regulatory filing metadata. Maps to fund.filings."""

    accession_no: str = Field(min_length=1, max_length=32)
    form_type: str = Field(min_length=1, max_length=16)
    filed_at: UtcDatetime
    accepted_at: UtcDatetime | None = None
    period_of_report: date | None = None
    url: str | None = None
    published_at: UtcDatetime
    knowledge_time: UtcDatetime
    details: dict[str, Any] = Field(default_factory=dict)


class MacroObservation(SourcedData):
    """Value of a macro series on a date, as known in a vintage. Maps to macro.observations
    (the ingestion layer resolves source_series_id to series_pk)."""

    source_series_id: str = Field(min_length=1, max_length=64)
    observation_date: date
    vintage_date: date
    value: Decimal | None = None  # None = reported as missing
    published_at: UtcDatetime | None = None
    knowledge_time: UtcDatetime
