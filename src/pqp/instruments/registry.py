"""Instrument Registry: the single place that creates and changes instrument master data.

Identity rules
* `instrument_id` is the identity. It is never reused and never changes.
* A canonical symbol is a label, unique only among *live* instruments of the same market
  and asset type. Two rows with the same symbol are never assumed to be the same
  instrument; the registry never merges by symbol.
* Vendor symbols live only in symbol_mappings, one active mapping per (instrument, source)
  and one instrument per (source, vendor symbol) at any date (DB exclusion constraints).

Every mutation writes an append-only ref.registry_events row. The caller owns the
transaction (commit / rollback); the registry only flushes.
"""

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import Row, Select, delete, exists, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pqp.core.enums import (
    AssetType,
    IdentifierType,
    InstrumentStatus,
    RegistryAction,
    RelationType,
    VerificationStatus,
)
from pqp.core.errors import PQPError
from pqp.core.models import (
    Instrument,
    InstrumentIdentifier,
    InstrumentRelation,
    InstrumentSpec,
    ListingPeriod,
    MappingSpec,
    SymbolChange,
    SymbolMapping,
    WatchlistEntry,
)
from pqp.storage.models import ref

# Mappings / identifiers without a known start are valid "since forever".
OPEN_START = date(1900, 1, 1)

# Relation type -> (allowed source asset types, allowed target asset types)
RELATION_RULES: dict[RelationType, tuple[frozenset[AssetType], frozenset[AssetType]]] = {
    RelationType.TRACKS: (frozenset({AssetType.ETF}), frozenset({AssetType.INDEX})),
    RelationType.UNDERLYING: (
        frozenset({AssetType.OPTION, AssetType.FUTURE}),
        frozenset(AssetType) - {AssetType.OPTION},
    ),
    RelationType.CONSTITUENT_OF: (
        frozenset({AssetType.STOCK, AssetType.ETF}),
        frozenset({AssetType.INDEX}),
    ),
    RelationType.SHARE_CLASS_OF: (frozenset({AssetType.STOCK}), frozenset({AssetType.STOCK})),
    RelationType.SUCCESSOR_OF: (frozenset(AssetType), frozenset(AssetType)),
}

UPDATABLE_FIELDS = frozenset(
    {
        "name",
        "currency",
        "primary_exchange_mic",
        "value_unit",
        "is_tradable",
        "has_financial_statements",
        "attributes",
    }
)


class RegistryError(PQPError):
    """Base class for registry errors."""


class InstrumentNotFoundError(RegistryError):
    pass


class RegistryConflictError(RegistryError):
    """The requested change contradicts existing registry state."""


def utc_today() -> date:
    return datetime.now(UTC).date()


def _jsonable(value: Any) -> Any:
    if isinstance(value, date | datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    return str(value) if not isinstance(value, bool | int | float | str | type(None)) else value


def _active_on(model: Any, on: date) -> Any:
    return (model.valid_from <= on) & ((model.valid_to.is_(None)) | (model.valid_to > on))


class InstrumentRegistry:
    def __init__(self, session: Session, actor: str = "system") -> None:
        self.session = session
        self.actor = actor

    # ---- conversions -------------------------------------------------------------------

    @staticmethod
    def _instrument(row: ref.Instrument) -> Instrument:
        return Instrument.model_validate(row, from_attributes=True)

    @staticmethod
    def _mapping(row: ref.SymbolMapping) -> SymbolMapping:
        return SymbolMapping.model_validate(row, from_attributes=True)

    def _event(
        self,
        action: RegistryAction,
        entity: str,
        entity_id: int | None,
        instrument_id: int | None,
        *,
        before: Mapping[str, Any] | None = None,
        after: Mapping[str, Any] | None = None,
        reason: str | None = None,
    ) -> None:
        self.session.add(
            ref.RegistryEvent(
                action=action,
                entity=entity,
                entity_id=entity_id,
                instrument_id=instrument_id,
                actor=self.actor,
                reason=reason,
                before=_jsonable(dict(before)) if before is not None else None,
                after=_jsonable(dict(after)) if after is not None else None,
            )
        )

    @contextmanager
    def _atomic(self, conflict_message: str) -> Iterator[None]:
        """Run a mutation in a savepoint; constraint violations become RegistryConflictError.

        The savepoint is opened *before* any change so the violation is raised inside it.
        """
        savepoint = self.session.begin_nested()
        try:
            yield
            self.session.flush()
        except IntegrityError as exc:
            savepoint.rollback()
            detail = str(exc.orig).splitlines()[0] if exc.orig else str(exc)
            raise RegistryConflictError(f"{conflict_message}: {detail}") from exc
        except BaseException:
            savepoint.rollback()
            raise
        savepoint.commit()

    def _row(self, instrument_id: int) -> ref.Instrument:
        row = self.session.get(ref.Instrument, instrument_id)
        if row is None:
            raise InstrumentNotFoundError(f"instrument_id {instrument_id} does not exist")
        return row

    def _live_query(self, symbol: str, market: str) -> Select[ref.Instrument]:
        return select(ref.Instrument).where(
            ref.Instrument.market == market.upper(),
            ref.Instrument.canonical_symbol == symbol.upper(),
            ref.Instrument.delisted_on.is_(None),
        )

    # ---- instruments: create / read --------------------------------------------------------

    def register(self, spec: InstrumentSpec, reason: str | None = None) -> Instrument:
        with self._atomic(f"cannot register {spec.canonical_symbol}"):
            spec = spec.with_profile_defaults()
            clash = self.session.scalar(
                self._live_query(spec.canonical_symbol, spec.market).where(
                    ref.Instrument.asset_type == spec.asset_type
                )
            )
            if clash is not None:
                raise RegistryConflictError(
                    f"a live {spec.asset_type} {spec.market}:{spec.canonical_symbol} "
                    f"already exists (instrument_id {clash.instrument_id})"
                )
            row = ref.Instrument(
                canonical_symbol=spec.canonical_symbol,
                asset_type=spec.asset_type,
                market=spec.market,
                currency=spec.currency,
                name=spec.name,
                primary_exchange_mic=spec.primary_exchange_mic,
                listed_on=spec.listed_on,
                status=InstrumentStatus.ACTIVE,
                value_unit=spec.value_unit,
                is_tradable=spec.is_tradable,
                has_financial_statements=spec.has_financial_statements,
                attributes=dict(spec.attributes),
            )
            self.session.add(row)
            self.session.flush()
            start = spec.listed_on or OPEN_START
            self.session.add_all(
                [
                    ref.SymbolHistory(
                        instrument_id=row.instrument_id,
                        canonical_symbol=row.canonical_symbol,
                        valid_from=start,
                    ),
                    ref.ListingPeriod(
                        instrument_id=row.instrument_id,
                        primary_exchange_mic=row.primary_exchange_mic,
                        listed_on=spec.listed_on,
                    ),
                ]
            )
            self.session.flush()
            self.session.refresh(row)
            instrument = self._instrument(row)
            self._event(
                RegistryAction.CREATE,
                "instrument",
                row.instrument_id,
                row.instrument_id,
                after=instrument.model_dump(exclude={"created_at", "updated_at"}),
                reason=reason,
            )
            self.session.flush()
            return instrument

    def get(self, instrument_id: int) -> Instrument:
        return self._instrument(self._row(instrument_id))

    def find(
        self,
        symbol: str,
        *,
        market: str = "US",
        asset_type: AssetType | None = None,
        include_delisted: bool = False,
    ) -> list[Instrument]:
        """All instruments currently carrying `symbol`. May return several (different asset
        types, or delisted namesakes) - callers must disambiguate, never assume identity."""
        stmt = select(ref.Instrument).where(
            ref.Instrument.market == market.upper(),
            ref.Instrument.canonical_symbol == symbol.upper(),
        )
        if asset_type is not None:
            stmt = stmt.where(ref.Instrument.asset_type == asset_type)
        if not include_delisted:
            stmt = stmt.where(ref.Instrument.delisted_on.is_(None))
        return [
            self._instrument(r)
            for r in self.session.scalars(stmt.order_by(ref.Instrument.instrument_id))
        ]

    def get_live(self, symbol: str, asset_type: AssetType, market: str = "US") -> Instrument:
        row = self.session.scalar(
            self._live_query(symbol, market).where(ref.Instrument.asset_type == asset_type)
        )
        if row is None:
            raise InstrumentNotFoundError(f"no live {asset_type} {market}:{symbol.upper()}")
        return self._instrument(row)

    def find_as_of(self, symbol: str, on: date, *, market: str = "US") -> list[Instrument]:
        """Instruments that carried `symbol` on date `on` (follows ticker changes)."""
        stmt = (
            select(ref.Instrument)
            .join(
                ref.SymbolHistory, ref.SymbolHistory.instrument_id == ref.Instrument.instrument_id
            )
            .where(
                ref.Instrument.market == market.upper(),
                ref.SymbolHistory.canonical_symbol == symbol.upper(),
                _active_on(ref.SymbolHistory, on),
            )
            .order_by(ref.Instrument.instrument_id)
        )
        return [self._instrument(r) for r in self.session.scalars(stmt)]

    def list_instruments(
        self,
        *,
        asset_type: AssetType | None = None,
        market: str | None = None,
        include_delisted: bool = False,
    ) -> list[Instrument]:
        stmt = select(ref.Instrument)
        if asset_type is not None:
            stmt = stmt.where(ref.Instrument.asset_type == asset_type)
        if market is not None:
            stmt = stmt.where(ref.Instrument.market == market.upper())
        if not include_delisted:
            stmt = stmt.where(ref.Instrument.delisted_on.is_(None))
        stmt = stmt.order_by(ref.Instrument.asset_type, ref.Instrument.canonical_symbol)
        return [self._instrument(r) for r in self.session.scalars(stmt)]

    # ---- instruments: update / delete -----------------------------------------------------

    def update(self, instrument_id: int, reason: str | None = None, **changes: Any) -> Instrument:
        """Change descriptive fields. Symbol, asset type and market are identity-defining:
        use rename(), or register a new instrument."""
        with self._atomic(f"cannot update instrument {instrument_id}"):
            unknown = set(changes) - UPDATABLE_FIELDS
            if unknown:
                raise RegistryError(f"fields not updatable via update(): {sorted(unknown)}")
            row = self._row(instrument_id)
            before = {k: getattr(row, k) for k in changes}
            for key, value in changes.items():
                setattr(row, key, value)
            self.session.flush()
            self.session.refresh(row)
            self._event(
                RegistryAction.UPDATE, "instrument", instrument_id, instrument_id,
                before=before, after={k: getattr(row, k) for k in changes}, reason=reason,
            )  # fmt: skip
            self.session.flush()
            return self._instrument(row)

    def delete(self, instrument_id: int, reason: str) -> None:
        """Hard-delete an instrument registered by mistake. Refused once anything else
        (market data, watchlists, relations, ...) refers to it - delist instead."""
        row = self._row(instrument_id)
        snapshot = self._instrument(row).model_dump(exclude={"created_at", "updated_at"})
        savepoint = self.session.begin_nested()
        try:
            for model in (
                ref.SymbolMapping,
                ref.InstrumentIdentifier,
                ref.SymbolHistory,
                ref.ListingPeriod,
            ):
                self.session.execute(delete(model).where(model.instrument_id == instrument_id))
            self.session.delete(row)
            self.session.flush()
        except IntegrityError as exc:
            savepoint.rollback()
            raise RegistryConflictError(
                f"instrument {instrument_id} is referenced by other data; delist it instead"
            ) from exc
        savepoint.commit()
        self._event(
            RegistryAction.DELETE, "instrument", instrument_id, instrument_id,
            before=snapshot, reason=reason,
        )  # fmt: skip
        self.session.flush()

    # ---- lifecycle: rename / delist / relist ----------------------------------------------

    def rename(
        self, instrument_id: int, new_symbol: str, effective: date, reason: str | None = None
    ) -> Instrument:
        """Ticker change: same instrument_id, new canonical symbol from `effective`.
        Vendor mappings are not touched; remap them per source explicitly."""
        with self._atomic(f"cannot rename instrument {instrument_id}"):
            row = self._row(instrument_id)
            new_symbol = new_symbol.strip().upper()
            current = self.session.scalar(
                select(ref.SymbolHistory).where(
                    ref.SymbolHistory.instrument_id == instrument_id,
                    ref.SymbolHistory.valid_to.is_(None),
                )
            )
            if current is not None and effective <= current.valid_from:
                raise RegistryConflictError(
                    f"rename effective {effective} must be after {current.valid_from}"
                )
            clash = self.session.scalar(
                self._live_query(new_symbol, row.market).where(
                    ref.Instrument.asset_type == row.asset_type,
                    ref.Instrument.instrument_id != instrument_id,
                )
            )
            if clash is not None:
                raise RegistryConflictError(
                    f"{new_symbol} is already used by live instrument {clash.instrument_id}"
                )
            old_symbol = row.canonical_symbol
            if current is not None:
                current.valid_to = effective
            row.canonical_symbol = new_symbol
            self.session.add(
                ref.SymbolHistory(
                    instrument_id=instrument_id, canonical_symbol=new_symbol, valid_from=effective
                )
            )
            self.session.flush()
            self._event(
                RegistryAction.RENAME, "instrument", instrument_id, instrument_id,
                before={"canonical_symbol": old_symbol},
                after={"canonical_symbol": new_symbol, "effective": effective}, reason=reason,
            )  # fmt: skip
            self.session.flush()
            self.session.refresh(row)
            return self._instrument(row)

    def delist(self, instrument_id: int, effective: date, reason: str) -> Instrument:
        """Mark delisted from `effective` (first day no longer listed). History is kept;
        active vendor mappings are closed and the instrument leaves all watchlists."""
        with self._atomic(f"cannot delist instrument {instrument_id}"):
            row = self._row(instrument_id)
            if row.delisted_on is not None:
                raise RegistryConflictError(f"instrument {instrument_id} is already delisted")
            row.status = InstrumentStatus.DELISTED
            row.delisted_on = effective
            period = self.session.scalar(
                select(ref.ListingPeriod).where(
                    ref.ListingPeriod.instrument_id == instrument_id,
                    ref.ListingPeriod.delisted_on.is_(None),
                )
            )
            if period is not None:
                period.delisted_on = effective
                period.delisting_reason = reason
            for mapping in self.session.scalars(
                select(ref.SymbolMapping).where(
                    ref.SymbolMapping.instrument_id == instrument_id,
                    ref.SymbolMapping.valid_to.is_(None),
                )
            ):
                if mapping.valid_from >= effective:
                    raise RegistryConflictError(
                        f"mapping {mapping.mapping_id} starts on/after delisting date {effective}"
                    )
                mapping.valid_to = effective
            for member in self.session.scalars(
                select(ref.WatchlistMember).where(
                    ref.WatchlistMember.instrument_id == instrument_id,
                    ref.WatchlistMember.removed_at.is_(None),
                )
            ):
                member.removed_at = func.now()
                member.removal_reason = f"delisted: {reason}"
            self.session.flush()
            self._event(
                RegistryAction.DELIST, "instrument", instrument_id, instrument_id,
                after={"delisted_on": effective}, reason=reason,
            )  # fmt: skip
            self.session.flush()
            self.session.refresh(row)
            return self._instrument(row)

    def relist(
        self,
        instrument_id: int,
        effective: date,
        *,
        primary_exchange_mic: str | None = None,
        reason: str | None = None,
    ) -> Instrument:
        """Relist the *same* instrument (same instrument_id). A different company reusing an
        old ticker must be registered as a new instrument instead."""
        with self._atomic(f"cannot relist instrument {instrument_id}"):
            row = self._row(instrument_id)
            if row.delisted_on is None:
                raise RegistryConflictError(f"instrument {instrument_id} is not delisted")
            if effective < row.delisted_on:
                raise RegistryConflictError(f"relist date {effective} is before delisting")
            clash = self.session.scalar(
                self._live_query(row.canonical_symbol, row.market).where(
                    ref.Instrument.asset_type == row.asset_type
                )
            )
            if clash is not None:
                raise RegistryConflictError(
                    f"{row.canonical_symbol} is now used by live instrument {clash.instrument_id}; "
                    "rename one of them first"
                )
            row.status = InstrumentStatus.ACTIVE
            row.delisted_on = None
            row.listed_on = effective
            if primary_exchange_mic is not None:
                row.primary_exchange_mic = primary_exchange_mic
            self.session.add(
                ref.ListingPeriod(
                    instrument_id=instrument_id,
                    primary_exchange_mic=row.primary_exchange_mic,
                    listed_on=effective,
                )
            )
            self.session.flush()
            self._event(
                RegistryAction.RELIST, "instrument", instrument_id, instrument_id,
                after={"listed_on": effective, "primary_exchange_mic": row.primary_exchange_mic},
                reason=reason,
            )  # fmt: skip
            self.session.flush()
            self.session.refresh(row)
            return self._instrument(row)

    def listing_history(self, instrument_id: int) -> list[ListingPeriod]:
        rows = self.session.scalars(
            select(ref.ListingPeriod)
            .where(ref.ListingPeriod.instrument_id == instrument_id)
            .order_by(ref.ListingPeriod.period_id)
        )
        return [ListingPeriod.model_validate(r, from_attributes=True) for r in rows]

    def symbol_history(self, instrument_id: int) -> list[SymbolChange]:
        rows = self.session.scalars(
            select(ref.SymbolHistory)
            .where(ref.SymbolHistory.instrument_id == instrument_id)
            .order_by(ref.SymbolHistory.valid_from)
        )
        return [SymbolChange.model_validate(r, from_attributes=True) for r in rows]

    # ---- vendor symbol mappings ------------------------------------------------------------

    def add_mapping(
        self, instrument_id: int, spec: MappingSpec, reason: str | None = None
    ) -> SymbolMapping:
        with self._atomic(
            f"cannot map {spec.source}:{spec.vendor_symbol} to instrument {instrument_id}"
        ):
            self._row(instrument_id)
            verified_at = spec.verified_at
            if spec.verification_status is VerificationStatus.VERIFIED and verified_at is None:
                verified_at = datetime.now(UTC)
            row = ref.SymbolMapping(
                instrument_id=instrument_id,
                source=spec.source,
                vendor_symbol=spec.vendor_symbol,
                valid_from=spec.valid_from or OPEN_START,
                verification_status=spec.verification_status,
                verified_at=verified_at,
                verification_note=spec.verification_note,
                attributes=dict(spec.attributes),
            )
            self.session.add(row)
            self.session.flush()
            self.session.refresh(row)
            mapping = self._mapping(row)
            self._event(
                RegistryAction.MAP, "symbol_mapping", row.mapping_id, instrument_id,
                after=mapping.model_dump(), reason=reason,
            )  # fmt: skip
            self.session.flush()
            return mapping

    def close_mapping(
        self, mapping_id: int, valid_to: date, reason: str | None = None
    ) -> SymbolMapping:
        with self._atomic(f"cannot close mapping {mapping_id}"):
            row = self.session.get(ref.SymbolMapping, mapping_id)
            if row is None:
                raise RegistryError(f"mapping {mapping_id} does not exist")
            if row.valid_to is not None:
                raise RegistryConflictError(f"mapping {mapping_id} is already closed")
            row.valid_to = valid_to
            self.session.flush()
            self._event(
                RegistryAction.UNMAP, "symbol_mapping", mapping_id, row.instrument_id,
                after={"valid_to": valid_to}, reason=reason,
            )  # fmt: skip
            self.session.flush()
            self.session.refresh(row)
            return self._mapping(row)

    def remap(
        self, instrument_id: int, spec: MappingSpec, effective: date, reason: str | None = None
    ) -> SymbolMapping:
        """Vendor symbol change: close the active mapping at `effective`, open a new one."""
        current = self.active_mapping(instrument_id, spec.source, effective)
        if current is not None:
            self.close_mapping(current.mapping_id, effective, reason)
        return self.add_mapping(
            instrument_id, spec.model_copy(update={"valid_from": effective}), reason
        )

    def set_verification(
        self,
        mapping_id: int,
        status: VerificationStatus,
        note: str | None = None,
        reason: str | None = None,
    ) -> SymbolMapping:
        with self._atomic(f"cannot set verification of mapping {mapping_id}"):
            row = self.session.get(ref.SymbolMapping, mapping_id)
            if row is None:
                raise RegistryError(f"mapping {mapping_id} does not exist")
            before = {
                "verification_status": row.verification_status,
                "verified_at": row.verified_at,
            }
            row.verification_status = status
            row.verification_note = note
            row.verified_at = datetime.now(UTC) if status is VerificationStatus.VERIFIED else None
            self.session.flush()
            self._event(
                RegistryAction.VERIFY, "symbol_mapping", mapping_id, row.instrument_id,
                before=before, after={"verification_status": status, "note": note}, reason=reason,
            )  # fmt: skip
            self.session.flush()
            self.session.refresh(row)
            return self._mapping(row)

    def mappings(
        self, instrument_id: int, *, source: str | None = None, as_of: date | None = None
    ) -> list[SymbolMapping]:
        """All mappings (full history), or only those active on `as_of`."""
        stmt = select(ref.SymbolMapping).where(ref.SymbolMapping.instrument_id == instrument_id)
        if source is not None:
            stmt = stmt.where(ref.SymbolMapping.source == source)
        if as_of is not None:
            stmt = stmt.where(_active_on(ref.SymbolMapping, as_of))
        stmt = stmt.order_by(ref.SymbolMapping.source, ref.SymbolMapping.valid_from)
        return [self._mapping(r) for r in self.session.scalars(stmt)]

    def active_mapping(
        self, instrument_id: int, source: str, on: date | None = None
    ) -> SymbolMapping | None:
        found = self.mappings(instrument_id, source=source, as_of=on or utc_today())
        return found[0] if found else None

    def resolve(self, source: str, vendor_symbol: str, on: date | None = None) -> Instrument | None:
        """Instrument a source's symbol referred to on date `on`."""
        row = self.session.scalar(
            select(ref.Instrument)
            .join(
                ref.SymbolMapping, ref.SymbolMapping.instrument_id == ref.Instrument.instrument_id
            )
            .where(
                ref.SymbolMapping.source == source,
                ref.SymbolMapping.vendor_symbol == vendor_symbol,
                _active_on(ref.SymbolMapping, on or utc_today()),
            )
        )
        return self._instrument(row) if row is not None else None

    # ---- identifiers ---------------------------------------------------------------------

    def add_identifier(
        self,
        instrument_id: int,
        id_type: IdentifierType,
        value: str,
        *,
        valid_from: date | None = None,
        verification_status: VerificationStatus = VerificationStatus.UNVERIFIED,
        source: str | None = None,
        reason: str | None = None,
    ) -> InstrumentIdentifier:
        with self._atomic(f"cannot add {id_type} {value} to instrument {instrument_id}"):
            self._row(instrument_id)
            row = ref.InstrumentIdentifier(
                instrument_id=instrument_id,
                id_type=id_type,
                value=value.strip(),
                valid_from=valid_from or OPEN_START,
                verification_status=verification_status,
                source=source,
            )
            self.session.add(row)
            self.session.flush()
            self.session.refresh(row)
            identifier = InstrumentIdentifier.model_validate(row, from_attributes=True)
            self._event(
                RegistryAction.MAP, "identifier", row.identifier_id, instrument_id,
                after=identifier.model_dump(), reason=reason,
            )  # fmt: skip
            self.session.flush()
            return identifier

    def identifiers(self, instrument_id: int) -> list[InstrumentIdentifier]:
        rows = self.session.scalars(
            select(ref.InstrumentIdentifier)
            .where(ref.InstrumentIdentifier.instrument_id == instrument_id)
            .order_by(ref.InstrumentIdentifier.id_type, ref.InstrumentIdentifier.valid_from)
        )
        return [InstrumentIdentifier.model_validate(r, from_attributes=True) for r in rows]

    def find_by_identifier(
        self, id_type: IdentifierType, value: str, on: date | None = None
    ) -> list[Instrument]:
        """Issuer-level ids (CIK, LEI) can return several instruments (share classes)."""
        rows = self.session.scalars(
            select(ref.Instrument)
            .join(
                ref.InstrumentIdentifier,
                ref.InstrumentIdentifier.instrument_id == ref.Instrument.instrument_id,
            )
            .where(
                ref.InstrumentIdentifier.id_type == id_type,
                ref.InstrumentIdentifier.value == value.strip(),
                _active_on(ref.InstrumentIdentifier, on or utc_today()),
            )
            .order_by(ref.Instrument.instrument_id)
        )
        return [self._instrument(r) for r in rows]

    # ---- relations -----------------------------------------------------------------------

    def link(
        self,
        instrument_id: int,
        related_instrument_id: int,
        relation_type: RelationType,
        *,
        valid_from: date | None = None,
        attributes: Mapping[str, Any] | None = None,
        reason: str | None = None,
    ) -> InstrumentRelation:
        with self._atomic(
            f"cannot link {instrument_id} -{relation_type}-> {related_instrument_id}"
        ):
            source, target = self._row(instrument_id), self._row(related_instrument_id)
            allowed_from, allowed_to = RELATION_RULES[relation_type]
            if source.asset_type not in allowed_from or target.asset_type not in allowed_to:
                raise RegistryConflictError(
                    f"{relation_type} is not allowed from {source.asset_type} "
                    f"to {target.asset_type}"
                )
            row = ref.InstrumentRelation(
                instrument_id=instrument_id,
                related_instrument_id=related_instrument_id,
                relation_type=relation_type,
                valid_from=valid_from or OPEN_START,
                attributes=dict(attributes or {}),
            )
            self.session.add(row)
            self.session.flush()
            self.session.refresh(row)
            relation = InstrumentRelation.model_validate(row, from_attributes=True)
            self._event(
                RegistryAction.LINK, "relation", row.relation_id, instrument_id,
                after=relation.model_dump(), reason=reason,
            )  # fmt: skip
            self.session.flush()
            return relation

    def unlink(self, relation_id: int, valid_to: date, reason: str | None = None) -> None:
        with self._atomic(f"cannot unlink relation {relation_id}"):
            row = self.session.get(ref.InstrumentRelation, relation_id)
            if row is None or row.valid_to is not None:
                raise RegistryConflictError(f"relation {relation_id} is not active")
            row.valid_to = valid_to
            self.session.flush()
            self._event(
                RegistryAction.UNLINK, "relation", relation_id, row.instrument_id,
                after={"valid_to": valid_to}, reason=reason,
            )  # fmt: skip
            self.session.flush()

    def relations(
        self,
        instrument_id: int,
        relation_type: RelationType | None = None,
        *,
        incoming: bool = False,
        on: date | None = None,
    ) -> list[InstrumentRelation]:
        """Outgoing relations (e.g. what an ETF tracks) or incoming (e.g. ETFs tracking an
        index) active on `on`."""
        column = (
            ref.InstrumentRelation.related_instrument_id
            if incoming
            else ref.InstrumentRelation.instrument_id
        )
        stmt = select(ref.InstrumentRelation).where(
            column == instrument_id, _active_on(ref.InstrumentRelation, on or utc_today())
        )
        if relation_type is not None:
            stmt = stmt.where(ref.InstrumentRelation.relation_type == relation_type)
        rows = self.session.scalars(stmt.order_by(ref.InstrumentRelation.relation_id))
        return [InstrumentRelation.model_validate(r, from_attributes=True) for r in rows]

    # ---- watchlists ------------------------------------------------------------------------

    def ensure_watchlist(self, name: str, description: str | None = None) -> int:
        with self._atomic(f"cannot create watchlist {name}"):
            row = self.session.scalar(select(ref.Watchlist).where(ref.Watchlist.name == name))
            if row is None:
                row = ref.Watchlist(name=name, description=description)
                self.session.add(row)
                self.session.flush()
                self._event(
                    RegistryAction.CREATE, "watchlist", row.watchlist_id, None,
                    after={"name": name, "description": description},
                )  # fmt: skip
                self.session.flush()
            return row.watchlist_id

    def _watchlist_id(self, name: str) -> int:
        wid = self.session.scalar(
            select(ref.Watchlist.watchlist_id).where(ref.Watchlist.name == name)
        )
        if wid is None:
            raise RegistryError(f"watchlist {name!r} does not exist")
        return wid

    def watch(self, watchlist: str, instrument_id: int, note: str | None = None) -> bool:
        """Add to a watchlist. Returns False if already an active member (idempotent)."""
        with self._atomic(f"cannot add {instrument_id} to {watchlist}"):
            row = self._row(instrument_id)
            if row.delisted_on is not None:
                raise RegistryConflictError(f"instrument {instrument_id} is delisted")
            wid = self._watchlist_id(watchlist)
            already = self.session.scalar(
                select(
                    exists().where(
                        ref.WatchlistMember.watchlist_id == wid,
                        ref.WatchlistMember.instrument_id == instrument_id,
                        ref.WatchlistMember.removed_at.is_(None),
                    )
                )
            )
            if already:
                return False
            member = ref.WatchlistMember(watchlist_id=wid, instrument_id=instrument_id, note=note)
            self.session.add(member)
            self.session.flush()
            self._event(
                RegistryAction.WATCH, "watchlist_member", member.member_id, instrument_id,
                after={"watchlist": watchlist, "note": note},
            )  # fmt: skip
            self.session.flush()
            return True

    def unwatch(self, watchlist: str, instrument_id: int, reason: str) -> None:
        with self._atomic(f"cannot remove {instrument_id} from {watchlist}"):
            wid = self._watchlist_id(watchlist)
            member = self.session.scalar(
                select(ref.WatchlistMember).where(
                    ref.WatchlistMember.watchlist_id == wid,
                    ref.WatchlistMember.instrument_id == instrument_id,
                    ref.WatchlistMember.removed_at.is_(None),
                )
            )
            if member is None:
                raise RegistryConflictError(f"instrument {instrument_id} is not in {watchlist}")
            member.removed_at = func.now()
            member.removal_reason = reason
            self.session.flush()
            self._event(
                RegistryAction.UNWATCH, "watchlist_member", member.member_id, instrument_id,
                after={"watchlist": watchlist}, reason=reason,
            )  # fmt: skip
            self.session.flush()

    def _watchlist_rows(self, watchlist: str) -> Select[ref.WatchlistMember, ref.Instrument]:
        wid = self._watchlist_id(watchlist)
        return (
            select(ref.WatchlistMember, ref.Instrument)
            .join(ref.Instrument, ref.Instrument.instrument_id == ref.WatchlistMember.instrument_id)
            .where(ref.WatchlistMember.watchlist_id == wid)
        )

    @staticmethod
    def _entries(
        watchlist: str, rows: Iterable[Row[ref.WatchlistMember, ref.Instrument]]
    ) -> list[WatchlistEntry]:
        return [
            WatchlistEntry(
                watchlist=watchlist,
                instrument_id=i.instrument_id,
                canonical_symbol=i.canonical_symbol,
                asset_type=i.asset_type,
                added_at=m.added_at,
                removed_at=m.removed_at,
                note=m.note,
                removal_reason=m.removal_reason,
            )
            for m, i in rows
        ]

    def watchlist(self, name: str, as_of: datetime | None = None) -> list[WatchlistEntry]:
        """Members now, or at a past instant `as_of`."""
        stmt = self._watchlist_rows(name)
        if as_of is None:
            stmt = stmt.where(ref.WatchlistMember.removed_at.is_(None))
        else:
            stmt = stmt.where(
                ref.WatchlistMember.added_at <= as_of,
                (ref.WatchlistMember.removed_at.is_(None))
                | (ref.WatchlistMember.removed_at > as_of),
            )
        stmt = stmt.order_by(ref.Instrument.asset_type, ref.Instrument.canonical_symbol)
        return self._entries(name, self.session.execute(stmt).all())

    def watchlist_history(self, name: str) -> list[WatchlistEntry]:
        stmt = self._watchlist_rows(name).order_by(
            ref.WatchlistMember.added_at, ref.WatchlistMember.member_id
        )
        return self._entries(name, self.session.execute(stmt).all())
