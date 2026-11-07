"""Import a watchlist seed YAML into the Instrument Registry (idempotent).

An existing live instrument is reused only if market, asset type, symbol, name, exchange
and currency all match; any difference is reported as a conflict and nothing is merged
(the registry never decides identity from a ticker alone).
"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import BeforeValidator, ConfigDict, Field, ValidationError

from pqp.core.enums import AssetType, IdentifierType, RelationType, ValueUnit, VerificationStatus
from pqp.core.errors import PQPError
from pqp.core.models import DomainModel, InstrumentSpec, MappingSpec
from pqp.instruments.registry import InstrumentRegistry, RegistryConflictError


class SeedError(PQPError):
    pass


def _upper(value: Any) -> Any:
    return value.upper() if isinstance(value, str) else value


# Seed files are hand-edited; accept "verified" as well as "VERIFIED".
Verification = Annotated[VerificationStatus, BeforeValidator(_upper)]


class _Lenient(DomainModel):
    model_config = ConfigDict(frozen=True, extra="allow")


class SeedMapping(_Lenient):
    """Vendor mapping. Extra keys (e.g. IBKR sec_type / exchange) go to attributes."""

    symbol: str | None = None
    verification: Verification
    verified_on: date | None = None


class SeedIdentifier(DomainModel):
    type: IdentifierType
    value: str
    verification: Verification = VerificationStatus.UNVERIFIED


class SeedRelation(DomainModel):
    type: RelationType
    target: str
    target_asset_type: AssetType


class SeedAttributes(_Lenient):
    tradable: bool | None = None
    has_financial_statements: bool | None = None
    value_unit: ValueUnit | None = None


class SeedInstrument(DomainModel):
    symbol: str
    name: str
    asset_type: AssetType
    market: str = "US"
    exchange: str | None
    currency: str
    attributes: SeedAttributes = Field(default_factory=SeedAttributes)
    note: str | None = None
    mappings: dict[str, SeedMapping] = Field(default_factory=dict)
    identifiers: list[SeedIdentifier] = Field(default_factory=list)
    relations: list[SeedRelation] = Field(default_factory=list)

    def spec(self) -> InstrumentSpec:
        extra = dict(self.attributes.model_extra or {})
        if self.note:
            extra["note"] = self.note
        return InstrumentSpec(
            canonical_symbol=self.symbol,
            asset_type=self.asset_type,
            market=self.market,
            currency=self.currency,
            name=self.name,
            primary_exchange_mic=self.exchange,
            value_unit=self.attributes.value_unit,
            is_tradable=self.attributes.tradable,
            has_financial_statements=self.attributes.has_financial_statements,
            attributes=extra,
        )


class SeedWatchlist(DomainModel):
    name: str
    description: str | None = None


class SeedFile(DomainModel):
    watchlist: SeedWatchlist
    instruments: list[SeedInstrument]


def load_seed(path: Path) -> SeedFile:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        seed = SeedFile.model_validate(data)
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        raise SeedError(f"invalid seed file {path}: {exc}") from exc
    keys = [(i.market, i.asset_type, i.symbol) for i in seed.instruments]
    duplicates = {k for k in keys if keys.count(k) > 1}
    if duplicates:
        raise SeedError(f"duplicate instruments in seed: {sorted(duplicates)}")
    return seed


@dataclass
class ImportReport:
    created: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    mappings_added: int = 0
    identifiers_added: int = 0
    relations_added: int = 0
    watch_added: int = 0
    conflicts: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.conflicts


def _label(item: SeedInstrument) -> str:
    return f"{item.asset_type}:{item.symbol}"


def import_seed(registry: InstrumentRegistry, seed: SeedFile) -> ImportReport:
    """Apply the seed. On conflicts the report lists them; the caller should roll back."""
    report = ImportReport()
    ids: dict[tuple[str, AssetType, str], int] = {}

    for item in seed.instruments:
        spec = item.spec().with_profile_defaults()
        existing = registry.find(
            spec.canonical_symbol, market=spec.market, asset_type=spec.asset_type
        )
        if existing:
            current = existing[0]
            mismatched = [
                f"{k}: registry={getattr(current, k)!r} seed={getattr(spec, k)!r}"
                for k in ("name", "primary_exchange_mic", "currency")
                if getattr(current, k) != getattr(spec, k)
            ]
            if mismatched:
                report.conflicts.append(
                    f"{_label(item)} exists as instrument {current.instrument_id} with different "
                    f"attributes ({'; '.join(mismatched)}); not merged"
                )
                continue
            instrument_id = current.instrument_id
            report.unchanged.append(_label(item))
        else:
            instrument_id = registry.register(spec, reason="seed import").instrument_id
            report.created.append(_label(item))
        ids[(spec.market, spec.asset_type, spec.canonical_symbol)] = instrument_id

        for source, m in item.mappings.items():
            active = registry.active_mapping(instrument_id, source)
            if active is not None:
                if active.vendor_symbol != m.symbol:
                    report.conflicts.append(
                        f"{_label(item)} {source}: registry has {active.vendor_symbol!r}, "
                        f"seed has {m.symbol!r}"
                    )
                continue
            verified_at = (
                datetime.combine(m.verified_on, time(), tzinfo=UTC) if m.verified_on else None
            )
            try:
                registry.add_mapping(
                    instrument_id,
                    MappingSpec(
                        source=source,
                        vendor_symbol=m.symbol,
                        verification_status=m.verification,
                        verified_at=verified_at,
                        attributes=dict(m.model_extra or {}),
                    ),
                    reason="seed import",
                )
                report.mappings_added += 1
            except RegistryConflictError as exc:
                report.conflicts.append(f"{_label(item)} {source}: {exc}")

        known = {(i.id_type, i.value) for i in registry.identifiers(instrument_id)}
        for ident in item.identifiers:
            if (ident.type, ident.value) in known:
                continue
            try:
                registry.add_identifier(
                    instrument_id, ident.type, ident.value,
                    verification_status=ident.verification, reason="seed import",
                )  # fmt: skip
                report.identifiers_added += 1
            except RegistryConflictError as exc:
                report.conflicts.append(f"{_label(item)} {ident.type}: {exc}")

    # Relations after all instruments exist.
    for item in seed.instruments:
        source_id = ids.get((item.market, item.asset_type, item.symbol))
        if source_id is None:
            continue
        for rel in item.relations:
            target_key = (item.market, rel.target_asset_type, rel.target)
            target_id = ids.get(target_key)
            if target_id is None:
                found = registry.find(
                    rel.target, market=item.market, asset_type=rel.target_asset_type
                )
                if not found:
                    report.conflicts.append(
                        f"{_label(item)} {rel.type} target {rel.target_asset_type}:{rel.target} "
                        "is not registered"
                    )
                    continue
                target_id = found[0].instrument_id
            existing_rel = registry.relations(source_id, rel.type)
            if any(r.related_instrument_id == target_id for r in existing_rel):
                continue
            try:
                registry.link(source_id, target_id, rel.type, reason="seed import")
                report.relations_added += 1
            except RegistryConflictError as exc:
                report.conflicts.append(f"{_label(item)} {rel.type}: {exc}")

    registry.ensure_watchlist(seed.watchlist.name, seed.watchlist.description)
    for instrument_id in ids.values():
        if registry.watch(seed.watchlist.name, instrument_id, note="seed import"):
            report.watch_added += 1
    return report


def summarize(report: ImportReport) -> dict[str, Any]:
    return {
        "created": len(report.created),
        "unchanged": len(report.unchanged),
        "mappings_added": report.mappings_added,
        "identifiers_added": report.identifiers_added,
        "relations_added": report.relations_added,
        "watchlist_added": report.watch_added,
        "conflicts": len(report.conflicts),
    }
