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
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column

from pqp.core.enums import (
    AssetType,
    CorporateActionType,
    DataCategory,
    IdentifierType,
    InstrumentStatus,
    Interval,
    OptionRight,
    RegistryAction,
    RelationType,
    SourceKind,
    ValueUnit,
    VerificationStatus,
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

# [valid_from, valid_to) as a range; NULL valid_to means open-ended.
VALIDITY = text("daterange(valid_from, valid_to)")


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
    """One financial instrument. `instrument_id` is permanent and never reused; the
    canonical symbol is a mutable label (history in symbol_history), vendor symbols live
    only in symbol_mappings."""

    __tablename__ = "instruments"
    __table_args__ = (
        # Live listings are unique per market + asset type + symbol, so an index can never
        # collide with a stock/ETF ticker. Tickers may be reused after delisting.
        Index(
            "uq_instruments_live_symbol",
            "market",
            "asset_type",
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
    # Defaults come from pqp.core.asset_profiles; stored so exceptions need no code change.
    value_unit: Mapped[ValueUnit] = mapped_column(text_enum(ValueUnit))
    is_tradable: Mapped[bool] = mapped_column(Boolean)
    has_financial_statements: Mapped[bool] = mapped_column(Boolean)
    attributes: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class SymbolMapping(AuditMixin, Base):
    """How one data source names an instrument over a period. Changing a vendor symbol
    closes the old row (valid_to) and opens a new one; rows are never repointed."""

    __tablename__ = "symbol_mappings"
    __table_args__ = (
        # At any date: one mapping per instrument per source, one instrument per vendor symbol.
        ExcludeConstraint(
            ("instrument_id", "="), ("source", "="), (VALIDITY, "&&"),
            name="ex_symbol_mappings_instrument_period", using="gist",
        ),
        ExcludeConstraint(
            ("source", "="), ("vendor_symbol", "="), (VALIDITY, "&&"),
            name="ex_symbol_mappings_vendor_symbol_period", using="gist",
        ),
        Index(None, "source", "vendor_symbol"),
        CheckConstraint("valid_to IS NULL OR valid_to > valid_from", name="validity"),
        CheckConstraint(
            "vendor_symbol IS NOT NULL OR verification_status = 'UNKNOWN'", name="symbol_known"
        ),
        {"schema": SCHEMA},
    )  # fmt: skip

    mapping_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instrument_id: Mapped[int] = instrument_fk()
    source: Mapped[str] = source_fk()
    vendor_symbol: Mapped[str | None] = mapped_column(String(64))
    valid_from: Mapped[date] = mapped_column(Date, server_default=text("'1900-01-01'"))
    valid_to: Mapped[date | None] = mapped_column(Date)
    verification_status: Mapped[VerificationStatus] = mapped_column(
        text_enum(VerificationStatus), server_default=VerificationStatus.UNVERIFIED.value
    )
    verified_at: Mapped[datetime | None]
    verification_note: Mapped[str | None] = mapped_column(Text)
    attributes: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class InstrumentIdentifier(AuditMixin, Base):
    """Vendor-neutral identifiers (ISIN, FIGI, CIK...). Identity decisions use these and
    instrument_id, never ticker symbols."""

    __tablename__ = "instrument_identifiers"
    __table_args__ = (
        ExcludeConstraint(
            ("instrument_id", "="), ("id_type", "="), (VALIDITY, "&&"),
            name="ex_instrument_identifiers_instrument_period", using="gist",
        ),
        # Issuer-level ids (CIK, LEI) are shared by share classes; the rest are unique.
        ExcludeConstraint(
            ("id_type", "="), ("value", "="), (VALIDITY, "&&"),
            name="ex_instrument_identifiers_value_period", using="gist",
            where=text("id_type NOT IN ('CIK', 'LEI')"),
        ),
        Index(None, "id_type", "value"),
        CheckConstraint("valid_to IS NULL OR valid_to > valid_from", name="validity"),
        {"schema": SCHEMA},
    )  # fmt: skip

    identifier_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instrument_id: Mapped[int] = instrument_fk()
    id_type: Mapped[IdentifierType] = mapped_column(text_enum(IdentifierType))
    value: Mapped[str] = mapped_column(String(64))
    valid_from: Mapped[date] = mapped_column(Date, server_default=text("'1900-01-01'"))
    valid_to: Mapped[date | None] = mapped_column(Date)
    verification_status: Mapped[VerificationStatus] = mapped_column(
        text_enum(VerificationStatus), server_default=VerificationStatus.UNVERIFIED.value
    )
    source: Mapped[str | None] = source_fk(nullable=True)


class InstrumentRelation(AuditMixin, Base):
    """Directed, time-bounded link, e.g. SPY -TRACKS-> SPX, option -UNDERLYING-> stock."""

    __tablename__ = "instrument_relations"
    __table_args__ = (
        ExcludeConstraint(
            ("instrument_id", "="), ("related_instrument_id", "="), ("relation_type", "="),
            (VALIDITY, "&&"),
            name="ex_instrument_relations_period", using="gist",
        ),
        Index(None, "related_instrument_id", "relation_type"),
        CheckConstraint("instrument_id <> related_instrument_id", name="not_self"),
        CheckConstraint("valid_to IS NULL OR valid_to > valid_from", name="validity"),
        {"schema": SCHEMA},
    )  # fmt: skip

    relation_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instrument_id: Mapped[int] = instrument_fk()
    related_instrument_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("ref.instruments.instrument_id")
    )
    relation_type: Mapped[RelationType] = mapped_column(text_enum(RelationType))
    valid_from: Mapped[date] = mapped_column(Date, server_default=text("'1900-01-01'"))
    valid_to: Mapped[date | None] = mapped_column(Date)
    attributes: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class SymbolHistory(Base):
    """Canonical symbols an instrument has carried (ticker changes keep instrument_id)."""

    __tablename__ = "symbol_history"
    __table_args__ = (
        ExcludeConstraint(
            ("instrument_id", "="), (VALIDITY, "&&"),
            name="ex_symbol_history_period", using="gist",
        ),
        Index(None, "canonical_symbol"),
        CheckConstraint("valid_to IS NULL OR valid_to > valid_from", name="validity"),
        {"schema": SCHEMA},
    )  # fmt: skip

    history_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instrument_id: Mapped[int] = instrument_fk()
    canonical_symbol: Mapped[str] = mapped_column(String(32))
    valid_from: Mapped[date] = mapped_column(Date, server_default=text("'1900-01-01'"))
    valid_to: Mapped[date | None] = mapped_column(Date)
    recorded_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ListingPeriod(Base):
    """Listing / delisting history; a relisted instrument gets a new period, same id."""

    __tablename__ = "listing_periods"
    __table_args__ = (
        Index(
            "uq_listing_periods_open",
            "instrument_id",
            unique=True,
            postgresql_where=text("delisted_on IS NULL"),
        ),
        CheckConstraint(
            "delisted_on IS NULL OR listed_on IS NULL OR delisted_on >= listed_on",
            name="listing_dates",
        ),
        {"schema": SCHEMA},
    )

    period_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instrument_id: Mapped[int] = instrument_fk()
    primary_exchange_mic: Mapped[str | None] = mapped_column(
        String(10), ForeignKey("ref.exchanges.mic")
    )
    listed_on: Mapped[date | None] = mapped_column(Date)
    delisted_on: Mapped[date | None] = mapped_column(Date)
    delisting_reason: Mapped[str | None] = mapped_column(Text)
    recorded_at: Mapped[datetime] = mapped_column(server_default=func.now())


class DerivativeContract(AuditMixin, Base):
    """Contract terms for OPTION / FUTURE instruments (reserved; unused in Phase 2)."""

    __tablename__ = "derivative_contracts"
    __table_args__ = (
        CheckConstraint("multiplier IS NULL OR multiplier > 0", name="multiplier_positive"),
        {"schema": SCHEMA},
    )

    instrument_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("ref.instruments.instrument_id"), primary_key=True
    )
    underlying_instrument_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("ref.instruments.instrument_id")
    )
    expiry_date: Mapped[date | None] = mapped_column(Date)
    strike: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    option_right: Mapped[OptionRight | None] = mapped_column(text_enum(OptionRight))
    multiplier: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    settlement: Mapped[str | None] = mapped_column(String(16))
    terms: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class RegistryEvent(Base):
    """Append-only audit trail of every registry change (who / what / before / after).

    instrument_id is deliberately not a foreign key so the trail survives deletions.
    """

    __tablename__ = "registry_events"
    __table_args__ = (
        Index(None, "instrument_id", "occurred_at"),
        {"schema": SCHEMA},
    )

    event_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(server_default=func.now())
    action: Mapped[RegistryAction] = mapped_column(text_enum(RegistryAction))
    entity: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[int | None] = mapped_column(BigInteger)
    instrument_id: Mapped[int | None] = mapped_column(BigInteger)
    actor: Mapped[str] = mapped_column(String(64), server_default=text("'system'"))
    reason: Mapped[str | None] = mapped_column(Text)
    before: Mapped[dict[str, Any] | None]
    after: Mapped[dict[str, Any] | None]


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
    removal_reason: Mapped[str | None] = mapped_column(Text)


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
