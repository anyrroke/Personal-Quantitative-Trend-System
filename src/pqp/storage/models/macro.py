"""`macro` schema: macroeconomic series with vintages, point-in-time (CLAUDE.md 4.7)."""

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
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from pqp.storage.models.base import (
    AuditMixin,
    Base,
    TraceabilityMixin,
    quality_score_check,
    source_fk,
)

SCHEMA = "macro"


class MacroSeries(AuditMixin, Base):
    __tablename__ = "series"
    __table_args__ = (UniqueConstraint("source", "source_series_id"), {"schema": SCHEMA})

    series_pk: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    source: Mapped[str] = source_fk()
    source_series_id: Mapped[str] = mapped_column(String(64))  # e.g. FRED "DGS10"
    name: Mapped[str] = mapped_column(String(256))
    frequency: Mapped[str | None] = mapped_column(String(16))
    units: Mapped[str | None] = mapped_column(String(128))
    seasonal_adjustment: Mapped[str | None] = mapped_column(String(64))
    country: Mapped[str | None] = mapped_column(String(2))
    attributes: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class MacroObservation(TraceabilityMixin, Base):
    """Value of a series for a date as known in a given vintage (FRED/ALFRED realtime_start)."""

    __tablename__ = "observations"
    __table_args__ = (
        Index(None, "knowledge_time"),
        quality_score_check(),
        {"schema": SCHEMA},
    )

    series_pk: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("macro.series.series_pk"), primary_key=True
    )
    observation_date: Mapped[date] = mapped_column(Date, primary_key=True)
    vintage_date: Mapped[date] = mapped_column(Date, primary_key=True)
    value: Mapped[Decimal | None] = mapped_column(Numeric)  # NULL = reported as missing
    published_at: Mapped[datetime | None]
    knowledge_time: Mapped[datetime]
