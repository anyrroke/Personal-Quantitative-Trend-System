"""`ref` schema: master / reference data (CLAUDE.md 4.2, 4.6)."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Identity,
    Index,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from pqp.core.enums import (
    AssetType,
    CorporateActionType,
    DataCategory,
    InstrumentStatus,
    Interval,
    SourceKind,
)
from pqp.storage.models.base import (
    AuditMixin,
    Base,
    TraceabilityMixin,
    instrument_fk,
    quality_score_check,
    source_fk,
    text_enum,
)

SCHEMA = "ref"


class DataSource(AuditMixin, Base):
    __tablename__ = "data_sources"
    __table_args__ = {"schema": SCHEMA}  # noqa: RUF012

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    kind: Mapped[SourceKind] = mapped_column(text_enum(SourceKind))
    website: Mapped[str | None] = mapped_column(String(256))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    notes: Mapped[str | None] = mapped_column(Text)


class Exchange(AuditMixin, Base):
    __tablename__ = "exchanges"
    __table_args__ = {"schema": SCHEMA}  # noqa: RUF012

    mic: Mapped[str] = mapped_column(String(10), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    country: Mapped[str] = mapped_column(String(2))
    timezone: Mapped[str] = mapped_column(String(64))
    calendar_code: Mapped[str] = mapped_column(String(32))


class Instrument(AuditMixin, Base):
    __tablename__ = "instruments"
    __table_args__ = (
        # A ticker may be reused after delisting, so uniqueness only applies to live listings.
        Index(
            "uq_instruments_live_symbol",
            "market",
            "canonical_symbol",
            unique=True,
            postgresql_where=text("delisted_on IS NULL"),
        ),
        CheckConstraint("delisted_on IS NULL OR listed_on IS NULL OR delisted_on >= listed_on",
                        name="listing_dates"),
        {"schema": SCHEMA},
    )  # fmt: skip

    instrument_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    canonical_symbol: Mapped[str] = mapped_column(String(32))
    market: Mapped[str] = mapped_column(String(8))
    asset_type: Mapped[AssetType] = mapped_column(text_enum(AssetType))
    status: Mapped[InstrumentStatus] = mapped_column(
        text_enum(InstrumentStatus), server_default=InstrumentStatus.ACTIVE.value
    )
    primary_exchange_mic: Mapped[str | None] = mapped_column(
        String(10), ForeignKey("ref.exchanges.mic")
    )
    currency: Mapped[str] = mapped_column(String(3))
    name: Mapped[str | None] = mapped_column(String(256))
    listed_on: Mapped[date | None] = mapped_column(Date)
    delisted_on: Mapped[date | None] = mapped_column(Date)
    attributes: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class SymbolMapping(AuditMixin, Base):
    __tablename__ = "symbol_mappings"
    __table_args__ = (
        UniqueConstraint("source", "vendor_symbol", "valid_from"),
        UniqueConstraint("instrument_id", "source", "valid_from"),
        CheckConstraint("valid_to IS NULL OR valid_to > valid_from", name="validity"),
        {"schema": SCHEMA},
    )

    mapping_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instrument_id: Mapped[int] = instrument_fk()
    source: Mapped[str] = source_fk()
    vendor_symbol: Mapped[str] = mapped_column(String(64))
    valid_from: Mapped[date] = mapped_column(Date, server_default=text("'1900-01-01'"))
    valid_to: Mapped[date | None] = mapped_column(Date)


class Watchlist(AuditMixin, Base):
    __tablename__ = "watchlists"
    __table_args__ = {"schema": SCHEMA}  # noqa: RUF012

    watchlist_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    description: Mapped[str | None] = mapped_column(Text)


class WatchlistMember(Base):
    """Membership history: removal sets removed_at instead of deleting the row."""

    __tablename__ = "watchlist_members"
    __table_args__ = (
        Index(
            "uq_watchlist_members_active",
            "watchlist_id",
            "instrument_id",
            unique=True,
            postgresql_where=text("removed_at IS NULL"),
        ),
        CheckConstraint("removed_at IS NULL OR removed_at >= added_at", name="membership_dates"),
        {"schema": SCHEMA},
    )

    member_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    watchlist_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("ref.watchlists.watchlist_id", ondelete="CASCADE")
    )
    instrument_id: Mapped[int] = instrument_fk()
    added_at: Mapped[datetime] = mapped_column(server_default=func.now())
    removed_at: Mapped[datetime | None]
    note: Mapped[str | None] = mapped_column(Text)


class SourcePriority(AuditMixin, Base):
    """Lower `priority` wins. NULL scope columns mean "applies to all"."""

    __tablename__ = "source_priority"
    __table_args__ = (
        UniqueConstraint(
            "data_category",
            "asset_type",
            "instrument_id",
            "interval",
            "source",
            name="uq_source_priority_scope",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("priority > 0", name="priority_positive"),
        {"schema": SCHEMA},
    )

    priority_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    data_category: Mapped[DataCategory] = mapped_column(text_enum(DataCategory))
    asset_type: Mapped[AssetType | None] = mapped_column(text_enum(AssetType))
    instrument_id: Mapped[int | None] = instrument_fk(nullable=True)
    interval: Mapped[Interval | None] = mapped_column(text_enum(Interval))
    source: Mapped[str] = source_fk()
    priority: Mapped[int] = mapped_column(SmallInteger)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class CorporateAction(TraceabilityMixin, Base):
    """Splits, dividends etc. Bars are stored unadjusted; adjustments are derived from here."""

    __tablename__ = "corporate_actions"
    __table_args__ = (
        UniqueConstraint("instrument_id", "source", "action_type", "ex_date"),
        quality_score_check(),
        {"schema": SCHEMA},
    )

    action_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instrument_id: Mapped[int] = instrument_fk()
    action_type: Mapped[CorporateActionType] = mapped_column(text_enum(CorporateActionType))
    ex_date: Mapped[date] = mapped_column(Date)
    record_date: Mapped[date | None] = mapped_column(Date)
    pay_date: Mapped[date | None] = mapped_column(Date)
    announced_on: Mapped[date | None] = mapped_column(Date)
    # new shares per old share, e.g. 10-for-1 split -> 10
    split_ratio: Mapped[Decimal | None] = mapped_column(Numeric(20, 10))
    cash_amount: Mapped[Decimal | None]
    currency: Mapped[str | None] = mapped_column(String(3))
    details: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
