"""`dq` schema: data-quality results and provider health, append-only (CLAUDE.md 5)."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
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
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from pqp.core.enums import (
    CheckType,
    DataCategory,
    Interval,
    MaintenanceOperation,
    PriceAdjustment,
    ProviderState,
    Purpose,
    QualityStatus,
    ReviewDecision,
    Severity,
)
from pqp.storage.models.base import Base, instrument_fk, source_fk, text_enum

SCHEMA = "dq"

# Tables created by the migration 0004 PROPOSAL. alembic/env.py leaves them out of
# autogenerate/check until that revision exists in alembic/versions (see PENDING_REVISION).
PENDING_0004 = {"pending_revision": "0004"}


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


# ---- migration 0004 (proposal; DDL and triggers in docs/migrations/0004/upgrade.sql) -------


class Review(Base):
    """Human review of SUSPECT bars (append-only; evidence and CONFIRMED_REAL permission are
    enforced by trigger dq.pqp_validate_review)."""

    __tablename__ = "reviews"
    __table_args__ = (
        CheckConstraint("bar_to >= bar_from", name="range"),
        CheckConstraint("jsonb_typeof(evidence) = 'object'", name="evidence_object"),
        CheckConstraint(
            "decision <> 'CONFIRMED_REAL' OR evidence <> '{}'::jsonb", name="evidence"
        ),
        Index(
            "ix_reviews_series",
            "instrument_id", "source", "interval", "adjustment", "bar_from", "bar_to",
        ),
        {"schema": SCHEMA, "info": PENDING_0004},
    )  # fmt: skip

    review_id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    reviewed_at: Mapped[datetime] = mapped_column(server_default=func.now())
    reviewer: Mapped[str] = mapped_column(String(64), server_default=text("SESSION_USER"))
    instrument_id: Mapped[int] = instrument_fk()
    source: Mapped[str] = source_fk()
    interval: Mapped[Interval] = mapped_column(text_enum(Interval))
    adjustment: Mapped[PriceAdjustment] = mapped_column(text_enum(PriceAdjustment))
    bar_from: Mapped[datetime]
    bar_to: Mapped[datetime]
    decision: Mapped[ReviewDecision] = mapped_column(text_enum(ReviewDecision))
    evidence: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    note: Mapped[str | None] = mapped_column(Text)


class RuleSet(Base):
    """Versioned quality rule definitions; immutable, one-way lifecycle (trigger
    dq.pqp_rule_set_immutable), at most one active version per kind."""

    __tablename__ = "rule_sets"
    __table_args__ = (
        CheckConstraint(
            "retired_at IS NULL OR activated_at IS NULL OR retired_at >= activated_at",
            name="dates",
        ),
        Index(
            "uq_rule_sets_one_active",
            "kind",
            unique=True,
            postgresql_where=text("activated_at IS NOT NULL AND retired_at IS NULL"),
        ),
        {"schema": SCHEMA, "info": PENDING_0004},
    )

    version: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    description: Mapped[str] = mapped_column(Text)
    definition: Mapped[dict[str, Any]]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    activated_at: Mapped[datetime | None]
    retired_at: Mapped[datetime | None]


class AdmissionManifest(Base):
    """Data manifest of one strategy / backtest data request (append-only)."""

    __tablename__ = "admission_manifests"
    __table_args__ = (Index(None, "created_at"), {"schema": SCHEMA, "info": PENDING_0004})

    manifest_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    created_at: Mapped[datetime]
    purpose: Mapped[Purpose] = mapped_column(text_enum(Purpose))
    run_ref: Mapped[str | None] = mapped_column(String(128))
    request: Mapped[dict[str, Any]]
    used_bars: Mapped[int] = mapped_column(BigInteger)
    excluded_bars: Mapped[int] = mapped_column(BigInteger)
    groups: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)


class MaintenanceRun(Base):
    """Audit row of a guarded apply / rollback of bar quality statuses (append-only)."""

    __tablename__ = "maintenance_runs"
    __table_args__ = (
        CheckConstraint(
            "(operation = 'ROLLBACK_ADJUSTED_STATUS') = (reverts_run_id IS NOT NULL)",
            name="reverts",
        ),
        Index(
            "uq_maintenance_runs_reverts",
            "reverts_run_id",
            unique=True,
            postgresql_where=text("reverts_run_id IS NOT NULL"),
        ),
        {"schema": SCHEMA, "info": PENDING_0004},
    )

    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    operation: Mapped[MaintenanceOperation] = mapped_column(text_enum(MaintenanceOperation))
    reverts_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("dq.maintenance_runs.run_id")
    )
    executed_at: Mapped[datetime] = mapped_column(server_default=func.now())
    db_user: Mapped[str] = mapped_column(String(64), server_default=text("SESSION_USER"))
    operator: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = source_fk()
    rule_version: Mapped[str | None] = mapped_column(String(32), ForeignKey("dq.rule_sets.version"))
    expected: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    observed: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    snapshot_rows: Mapped[int] = mapped_column(BigInteger)
    snapshot_sha256: Mapped[str] = mapped_column(CHAR(64))


class StatusSnapshotRow(Base):
    """Pre-apply quality state of one md.bars row, captured in the apply transaction."""

    __tablename__ = "status_snapshot_rows"
    __table_args__ = ({"schema": SCHEMA, "info": PENDING_0004},)

    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("dq.maintenance_runs.run_id"), primary_key=True
    )
    instrument_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("ref.instruments.instrument_id"), primary_key=True
    )
    source: Mapped[str] = mapped_column(
        String(32), ForeignKey("ref.data_sources.code"), primary_key=True
    )
    interval: Mapped[Interval] = mapped_column(text_enum(Interval), primary_key=True)
    adjustment: Mapped[PriceAdjustment] = mapped_column(
        text_enum(PriceAdjustment), primary_key=True
    )
    bar_start_ts: Mapped[datetime] = mapped_column(primary_key=True)
    quality_status: Mapped[QualityStatus] = mapped_column(text_enum(QualityStatus))
    quality_score: Mapped[int | None] = mapped_column(SmallInteger)
    updated_at: Mapped[datetime]  # copied value of md.bars.updated_at (not maintained)
