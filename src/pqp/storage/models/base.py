"""Declarative base, naming conventions and shared column mixins."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column

from pqp.core.enums import QualityStatus

# Data layers from CLAUDE.md 4.4. Future engines get their own schemas.
SCHEMAS = ("ref", "raw", "md", "fund", "macro", "dq", "curated")

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

PRICE = Numeric(20, 6)
QUANTITY = Numeric(24, 4)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = {  # noqa: RUF012
        datetime: DateTime(timezone=True),
        dict[str, Any]: JSONB,
        Decimal: PRICE,
    }


def text_enum(enum_cls: type[StrEnum]) -> Enum:
    """Store an enum as VARCHAR + CHECK (cheap to extend, unlike native PG enums)."""
    return Enum(
        enum_cls,
        name=enum_cls.__name__.lower(),
        native_enum=False,
        create_constraint=True,
        length=32,
        values_callable=lambda e: [m.value for m in e],
        validate_strings=True,
    )


def source_fk(nullable: bool = False) -> Any:
    return mapped_column(String(32), ForeignKey("ref.data_sources.code"), nullable=nullable)


def instrument_fk(nullable: bool = False) -> Any:
    return mapped_column(BigInteger, ForeignKey("ref.instruments.instrument_id"), nullable=nullable)


class AuditMixin:
    """created_at / updated_at for mutable reference data. updated_at is maintained by trigger."""

    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class TraceabilityMixin:
    """Lineage columns required on every market/financial record (CLAUDE.md 4.5)."""

    @declared_attr
    def source(cls) -> Mapped[str]:
        return mapped_column(String(32), ForeignKey("ref.data_sources.code"), nullable=False)

    # Timestamp as reported by the source (event / trade / bar label / publication), UTC.
    source_ts: Mapped[datetime]
    # When this system received the data.
    received_at: Mapped[datetime]
    ingested_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())

    @declared_attr
    def quality_status(cls) -> Mapped[QualityStatus]:
        return mapped_column(text_enum(QualityStatus), server_default=QualityStatus.UNCHECKED.value)

    quality_score: Mapped[int | None] = mapped_column(SmallInteger)

    @declared_attr
    def raw_ref_id(cls) -> Mapped[int | None]:
        return mapped_column(BigInteger, ForeignKey("raw.payloads.raw_id"))


def quality_score_check() -> CheckConstraint:
    """Add to __table_args__ of every TraceabilityMixin table."""
    return CheckConstraint("quality_score BETWEEN 0 AND 100", name="quality_score_range")
