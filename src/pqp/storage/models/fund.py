"""`fund` schema: fundamentals and regulatory filings, point-in-time (CLAUDE.md 4.7)."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Date,
    ForeignKey,
    Identity,
    Index,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from pqp.core.enums import FiscalPeriod, StatementType
from pqp.storage.models.base import (
    Base,
    TraceabilityMixin,
    instrument_fk,
    quality_score_check,
    text_enum,
)

SCHEMA = "fund"


class Filing(TraceabilityMixin, Base):
    """A regulatory filing (e.g. SEC 10-K / 10-Q / 8-K)."""

    __tablename__ = "filings"
    __table_args__ = (
        UniqueConstraint("source", "accession_no"),
        Index(None, "instrument_id", "filed_at"),
        quality_score_check(),
        {"schema": SCHEMA},
    )

    filing_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instrument_id: Mapped[int] = instrument_fk()
    accession_no: Mapped[str] = mapped_column(String(32))
    form_type: Mapped[str] = mapped_column(String(16))
    filed_at: Mapped[datetime]
    accepted_at: Mapped[datetime | None]
    period_of_report: Mapped[date | None] = mapped_column(Date)
    url: Mapped[str | None] = mapped_column(Text)
    # When the market could first see it, and when this system first had it.
    published_at: Mapped[datetime]
    knowledge_time: Mapped[datetime]
    details: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class FinancialFact(TraceabilityMixin, Base):
    """One reported value in long format (metric x period). Restatements are new rows.

    Backtests must filter on knowledge_time <= as-of time.
    """

    __tablename__ = "financial_facts"
    __table_args__ = (
        UniqueConstraint(
            "instrument_id",
            "source",
            "metric",
            "fiscal_period",
            "period_end",
            "published_at",
            name="uq_financial_facts_pit_key",
        ),
        Index(None, "instrument_id", "metric", "period_end"),
        Index(None, "knowledge_time"),
        quality_score_check(),
        {"schema": SCHEMA},
    )

    fact_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instrument_id: Mapped[int] = instrument_fk()
    filing_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("fund.filings.filing_id"))
    statement: Mapped[StatementType] = mapped_column(text_enum(StatementType))
    metric: Mapped[str] = mapped_column(String(128))  # normalized name, e.g. "revenue"
    vendor_metric: Mapped[str | None] = mapped_column(String(256))  # name as delivered
    fiscal_year: Mapped[int] = mapped_column(SmallInteger)
    fiscal_period: Mapped[FiscalPeriod] = mapped_column(text_enum(FiscalPeriod))
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    value: Mapped[Decimal | None] = mapped_column(Numeric)
    unit: Mapped[str] = mapped_column(String(32))
    published_at: Mapped[datetime]
    knowledge_time: Mapped[datetime]
