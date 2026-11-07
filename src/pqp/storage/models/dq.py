"""`dq` schema: data-quality results and provider health, append-only (CLAUDE.md 5)."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Identity,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from pqp.core.enums import CheckType, DataCategory, Interval, ProviderState, Severity
from pqp.storage.models.base import Base, instrument_fk, source_fk, text_enum

SCHEMA = "dq"


class ProviderStatus(Base):
    """Result of a provider's real verify() call."""

    __tablename__ = "provider_status"
    __table_args__ = (Index(None, "source", "checked_at"), {"schema": SCHEMA})

    status_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    source: Mapped[str] = source_fk()
    capability: Mapped[str] = mapped_column(String(32))
    state: Mapped[ProviderState] = mapped_column(text_enum(ProviderState))
    checked_at: Mapped[datetime] = mapped_column(server_default=func.now())
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    message: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class QualityEvent(Base):
    __tablename__ = "events"
    __table_args__ = (
        Index(None, "instrument_id", "detected_at"),
        Index(None, "check_type", "detected_at"),
        {"schema": SCHEMA},
    )

    event_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    detected_at: Mapped[datetime] = mapped_column(server_default=func.now())
    check_type: Mapped[CheckType] = mapped_column(text_enum(CheckType))
    severity: Mapped[Severity] = mapped_column(text_enum(Severity))
    data_category: Mapped[DataCategory | None] = mapped_column(text_enum(DataCategory))
    source: Mapped[str | None] = source_fk(nullable=True)
    instrument_id: Mapped[int | None] = instrument_fk(nullable=True)
    interval: Mapped[Interval | None] = mapped_column(text_enum(Interval))
    affected_from: Mapped[datetime | None]
    affected_to: Mapped[datetime | None]
    # e.g. {"table": "md.bars", "key": {...}}
    record_ref: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    message: Mapped[str] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class CrossValidation(Base):
    __tablename__ = "cross_validations"
    __table_args__ = (Index(None, "instrument_id", "reference_ts"), {"schema": SCHEMA})

    validation_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    checked_at: Mapped[datetime] = mapped_column(server_default=func.now())
    instrument_id: Mapped[int] = instrument_fk()
    data_category: Mapped[DataCategory] = mapped_column(text_enum(DataCategory))
    interval: Mapped[Interval | None] = mapped_column(text_enum(Interval))
    reference_ts: Mapped[datetime]
    field: Mapped[str] = mapped_column(String(32))
    observations: Mapped[dict[str, Any]]  # {source: value}
    reference_value: Mapped[Decimal | None]
    max_deviation_pct: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    threshold_pct: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    passed: Mapped[bool] = mapped_column(Boolean)


class QualityScore(Base):
    """Aggregate score for a source over a window (per instrument / category / interval)."""

    __tablename__ = "quality_scores"
    __table_args__ = (
        CheckConstraint("score BETWEEN 0 AND 100", name="score_range"),
        CheckConstraint("window_end > window_start", name="window"),
        Index(None, "source", "instrument_id", "window_end"),
        {"schema": SCHEMA},
    )

    score_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    computed_at: Mapped[datetime] = mapped_column(server_default=func.now())
    source: Mapped[str] = source_fk()
    instrument_id: Mapped[int | None] = instrument_fk(nullable=True)
    data_category: Mapped[DataCategory] = mapped_column(text_enum(DataCategory))
    interval: Mapped[Interval | None] = mapped_column(text_enum(Interval))
    window_start: Mapped[datetime]
    window_end: Mapped[datetime]
    score: Mapped[int] = mapped_column(SmallInteger)
    components: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
