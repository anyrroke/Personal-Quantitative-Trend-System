"""Instrument registry DTOs. The registry returns these, never ORM objects, so API and
engine layers stay independent of the storage implementation."""

from datetime import date
from typing import Any

from pydantic import Field, field_validator

from pqp.core.asset_profiles import profile_for
from pqp.core.enums import (
    AssetType,
    IdentifierType,
    InstrumentStatus,
    RelationType,
    ValueUnit,
    VerificationStatus,
)
from pqp.core.models.base import DomainModel, SourceCode, UtcDatetime

SYMBOL_PATTERN = r"^[A-Z0-9][A-Z0-9.\-]{0,31}$"


class InstrumentSpec(DomainModel):
    """Input for registering an instrument. Unset capability flags default to the asset
    type's profile (pqp.core.asset_profiles)."""

    canonical_symbol: str = Field(pattern=SYMBOL_PATTERN)
    asset_type: AssetType
    market: str = Field(default="US", pattern=r"^[A-Z]{2,8}$")
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    name: str | None = Field(default=None, max_length=256)
    primary_exchange_mic: str | None = Field(default=None, pattern=r"^[A-Z0-9]{4}$")
    listed_on: date | None = None
    value_unit: ValueUnit | None = None
    is_tradable: bool | None = None
    has_financial_statements: bool | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)

    @field_validator("canonical_symbol", "currency", "market", mode="before")
    @classmethod
    def _upper(cls, v: Any) -> Any:
        return v.strip().upper() if isinstance(v, str) else v

    def with_profile_defaults(self) -> "InstrumentSpec":
        profile = profile_for(self.asset_type)
        return self.model_copy(
            update={
                "value_unit": self.value_unit or profile.value_unit,
                "is_tradable": profile.tradable if self.is_tradable is None else self.is_tradable,
                "has_financial_statements": profile.has_financial_statements
                if self.has_financial_statements is None
                else self.has_financial_statements,
            }
        )


class Instrument(DomainModel):
    instrument_id: int
    canonical_symbol: str
    asset_type: AssetType
    market: str
    currency: str
    name: str | None
    primary_exchange_mic: str | None
    status: InstrumentStatus
    listed_on: date | None
    delisted_on: date | None
    value_unit: ValueUnit
    is_tradable: bool
    has_financial_statements: bool
    attributes: dict[str, Any]
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @property
    def is_live(self) -> bool:
        return self.delisted_on is None


class MappingSpec(DomainModel):
    source: SourceCode
    vendor_symbol: str | None = Field(default=None, min_length=1, max_length=64)
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    verification_note: str | None = None
    verified_at: UtcDatetime | None = None  # defaults to now() when status is VERIFIED
    valid_from: date | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


class SymbolMapping(DomainModel):
    mapping_id: int
    instrument_id: int
    source: str
    vendor_symbol: str | None
    valid_from: date
    valid_to: date | None
    verification_status: VerificationStatus
    verified_at: UtcDatetime | None
    verification_note: str | None
    attributes: dict[str, Any]

    def is_active(self, on: date) -> bool:
        return self.valid_from <= on and (self.valid_to is None or on < self.valid_to)


class InstrumentIdentifier(DomainModel):
    identifier_id: int
    instrument_id: int
    id_type: IdentifierType
    value: str
    valid_from: date
    valid_to: date | None
    verification_status: VerificationStatus


class InstrumentRelation(DomainModel):
    relation_id: int
    instrument_id: int
    related_instrument_id: int
    relation_type: RelationType
    valid_from: date
    valid_to: date | None
    attributes: dict[str, Any]


class SymbolChange(DomainModel):
    instrument_id: int
    canonical_symbol: str
    valid_from: date
    valid_to: date | None


class ListingPeriod(DomainModel):
    instrument_id: int
    primary_exchange_mic: str | None
    listed_on: date | None
    delisted_on: date | None
    delisting_reason: str | None


class WatchlistEntry(DomainModel):
    watchlist: str
    instrument_id: int
    canonical_symbol: str
    asset_type: AssetType
    added_at: UtcDatetime
    removed_at: UtcDatetime | None
    note: str | None
    removal_reason: str | None
