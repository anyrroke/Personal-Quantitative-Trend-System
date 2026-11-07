"""`mdata instruments | mappings | watchlist | seed` - thin wrappers over InstrumentRegistry."""

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table
from sqlalchemy.orm import Session

from pqp.core.enums import AssetType, VerificationStatus
from pqp.core.errors import PQPError
from pqp.core.models import Instrument, InstrumentSpec, MappingSpec
from pqp.instruments import InstrumentRegistry, import_seed, load_seed
from pqp.instruments.seed import summarize
from pqp.storage import create_db_engine, session_factory, session_scope

# Full-width tables when piped / logged so nothing is truncated.
console = Console() if sys.stdout.isatty() else Console(width=200)
instruments_app = typer.Typer(help="Instrument registry", no_args_is_help=True)
mappings_app = typer.Typer(help="Vendor symbol mappings", no_args_is_help=True)
watchlist_app = typer.Typer(help="Watchlists", no_args_is_help=True)

TypeOpt = Annotated[AssetType | None, typer.Option("--type", "-t", help="Asset type")]
ActorOpt = Annotated[str, typer.Option(help="Recorded in ref.registry_events")]


@contextmanager
def _registry(actor: str = "cli") -> Iterator[InstrumentRegistry]:
    engine = create_db_engine()
    try:
        with session_scope(session_factory(engine)) as session:
            yield InstrumentRegistry(session, actor=actor)
    except PQPError as exc:
        console.print(f"[red]error:[/red] {exc}")
        raise typer.Exit(1) from exc
    finally:
        engine.dispose()


def _resolve(reg: InstrumentRegistry, ref: str, asset_type: AssetType | None) -> Instrument:
    """Accept an instrument_id or a live symbol; symbols must be unambiguous."""
    if ref.isdigit():
        return reg.get(int(ref))
    found = reg.find(ref, asset_type=asset_type)
    if not found:
        raise PQPError(
            f"no live instrument {ref!r}" + (f" of type {asset_type}" if asset_type else "")
        )
    if len(found) > 1:
        types = ", ".join(i.asset_type for i in found)
        raise PQPError(f"{ref!r} is ambiguous ({types}); pass --type or an instrument_id")
    return found[0]


def _instrument_table(rows: list[Instrument]) -> Table:
    table = Table("id", "symbol", "type", "name", "exchange", "ccy", "unit", "tradable", "status")
    for i in rows:
        table.add_row(
            str(i.instrument_id), i.canonical_symbol, i.asset_type, i.name or "",
            i.primary_exchange_mic or "-", i.currency, i.value_unit,
            "yes" if i.is_tradable else "no", i.status,
        )  # fmt: skip
    return table


# ---- instruments ---------------------------------------------------------------------------


@instruments_app.command("list")
def list_instruments(
    asset_type: TypeOpt = None,
    include_delisted: Annotated[bool, typer.Option("--all", help="Include delisted")] = False,
) -> None:
    """List instruments."""
    with _registry() as reg:
        rows = reg.list_instruments(asset_type=asset_type, include_delisted=include_delisted)
    console.print(_instrument_table(rows))
    console.print(f"{len(rows)} instrument(s)")


@instruments_app.command("show")
def show(ref: str, asset_type: TypeOpt = None) -> None:
    """Show an instrument with mappings, identifiers, relations and history."""
    with _registry() as reg:
        i = _resolve(reg, ref, asset_type)
        mappings = reg.mappings(i.instrument_id)
        identifiers = reg.identifiers(i.instrument_id)
        outgoing = reg.relations(i.instrument_id)
        incoming = reg.relations(i.instrument_id, incoming=True)
        related = {
            r.related_instrument_id if r in outgoing else r.instrument_id
            for r in outgoing + incoming
        }
        names = {rid: reg.get(rid).canonical_symbol for rid in related}
        listings = reg.listing_history(i.instrument_id)
        symbols = reg.symbol_history(i.instrument_id)
    console.print(_instrument_table([i]))
    if i.attributes:
        console.print(f"attributes: {i.attributes}")
    table = Table("mapping_id", "source", "vendor_symbol", "valid_from", "valid_to", "verification")
    for m in mappings:
        table.add_row(
            str(m.mapping_id), m.source, m.vendor_symbol or "(unknown)", str(m.valid_from),
            str(m.valid_to or ""), m.verification_status,
        )  # fmt: skip
    console.print(table)
    for ident in identifiers:
        console.print(f"identifier {ident.id_type} {ident.value} ({ident.verification_status})")
    for r in outgoing:
        console.print(
            f"relation {i.canonical_symbol} -{r.relation_type}-> {names[r.related_instrument_id]}"
        )
    for r in incoming:
        console.print(
            f"relation {names[r.instrument_id]} -{r.relation_type}-> {i.canonical_symbol}"
        )
    for s in symbols:
        console.print(f"symbol {s.canonical_symbol} from {s.valid_from} to {s.valid_to or 'now'}")
    for p in listings:
        console.print(
            f"listing {p.primary_exchange_mic or '-'} {p.listed_on or '?'} - "
            f"{p.delisted_on or 'now'} {p.delisting_reason or ''}".rstrip()
        )


@instruments_app.command("add")
def add(
    symbol: str,
    asset_type: Annotated[AssetType, typer.Option("--type", "-t")],
    currency: Annotated[str, typer.Option()],
    name: Annotated[str | None, typer.Option()] = None,
    exchange: Annotated[str | None, typer.Option(help="Primary exchange MIC")] = None,
    market: Annotated[str, typer.Option()] = "US",
    listed_on: Annotated[str | None, typer.Option(help="YYYY-MM-DD")] = None,
    actor: ActorOpt = "cli",
) -> None:
    """Register a new instrument (capabilities default from its asset type)."""
    spec = InstrumentSpec(
        canonical_symbol=symbol, asset_type=asset_type, market=market, currency=currency,
        name=name, primary_exchange_mic=exchange,
        listed_on=date.fromisoformat(listed_on) if listed_on else None,
    )  # fmt: skip
    with _registry(actor) as reg:
        created = reg.register(spec, reason="cli add")
    console.print(f"registered instrument_id {created.instrument_id}")


@instruments_app.command("rename")
def rename(
    ref: str, new_symbol: str, effective: str, asset_type: TypeOpt = None, actor: ActorOpt = "cli"
) -> None:
    """Ticker change (same instrument_id)."""
    with _registry(actor) as reg:
        i = _resolve(reg, ref, asset_type)
        reg.rename(i.instrument_id, new_symbol, date.fromisoformat(effective), reason="cli rename")
    console.print(f"{i.canonical_symbol} -> {new_symbol.upper()} from {effective}")


@instruments_app.command("delist")
def delist(
    ref: str,
    effective: str,
    reason: Annotated[str, typer.Option()],
    asset_type: TypeOpt = None,
    actor: ActorOpt = "cli",
) -> None:
    """Delist from EFFECTIVE (closes mappings, leaves watchlists, keeps history)."""
    with _registry(actor) as reg:
        i = _resolve(reg, ref, asset_type)
        reg.delist(i.instrument_id, date.fromisoformat(effective), reason)
    console.print(f"delisted {i.canonical_symbol} ({i.instrument_id}) from {effective}")


@instruments_app.command("relist")
def relist(
    instrument_id: int,
    effective: str,
    exchange: Annotated[str | None, typer.Option()] = None,
    actor: ActorOpt = "cli",
) -> None:
    """Relist the same instrument (by id)."""
    with _registry(actor) as reg:
        i = reg.relist(
            instrument_id,
            date.fromisoformat(effective),
            primary_exchange_mic=exchange,
            reason="cli relist",
        )
    console.print(f"relisted {i.canonical_symbol} ({i.instrument_id}) from {effective}")


@instruments_app.command("delete")
def delete(
    instrument_id: int, reason: Annotated[str, typer.Option()], actor: ActorOpt = "cli"
) -> None:
    """Delete an instrument created by mistake (refused if anything refers to it)."""
    with _registry(actor) as reg:
        reg.delete(instrument_id, reason)
    console.print(f"deleted instrument {instrument_id}")


# ---- mappings ------------------------------------------------------------------------------


@mappings_app.command("add")
def add_mapping(
    ref: str,
    source: str,
    vendor_symbol: str,
    status: Annotated[VerificationStatus, typer.Option()] = VerificationStatus.UNVERIFIED,
    valid_from: Annotated[str | None, typer.Option(help="YYYY-MM-DD")] = None,
    asset_type: TypeOpt = None,
    actor: ActorOpt = "cli",
) -> None:
    """Map a vendor symbol to an instrument."""
    with _registry(actor) as reg:
        i = _resolve(reg, ref, asset_type)
        m = reg.add_mapping(
            i.instrument_id,
            MappingSpec(
                source=source, vendor_symbol=vendor_symbol, verification_status=status,
                valid_from=date.fromisoformat(valid_from) if valid_from else None,
            ),
            reason="cli",
        )  # fmt: skip
    console.print(f"mapping {m.mapping_id}: {source}:{vendor_symbol} -> {i.canonical_symbol}")


@mappings_app.command("close")
def close_mapping(mapping_id: int, valid_to: str, actor: ActorOpt = "cli") -> None:
    with _registry(actor) as reg:
        reg.close_mapping(mapping_id, date.fromisoformat(valid_to), reason="cli")
    console.print(f"mapping {mapping_id} valid until {valid_to}")


@mappings_app.command("verify")
def verify(
    mapping_id: int,
    status: VerificationStatus,
    note: Annotated[str | None, typer.Option()] = None,
    actor: ActorOpt = "cli",
) -> None:
    """Record the result of checking a mapping against the real API."""
    with _registry(actor) as reg:
        m = reg.set_verification(mapping_id, status, note)
    console.print(f"mapping {mapping_id} {m.source}:{m.vendor_symbol} -> {m.verification_status}")


# ---- watchlists ----------------------------------------------------------------------------


@watchlist_app.command("show")
def show_watchlist(
    name: str = "core",
    history: Annotated[bool, typer.Option("--history", help="Include removed members")] = False,
) -> None:
    with _registry() as reg:
        rows = reg.watchlist_history(name) if history else reg.watchlist(name)
    table = Table("id", "symbol", "type", "added_at", "removed_at", "reason")
    for e in rows:
        table.add_row(
            str(e.instrument_id), e.canonical_symbol, e.asset_type,
            e.added_at.strftime("%Y-%m-%d %H:%M"),
            e.removed_at.strftime("%Y-%m-%d %H:%M") if e.removed_at else "",
            e.removal_reason or "",
        )  # fmt: skip
    console.print(table)
    console.print(f"{len(rows)} row(s)")


@watchlist_app.command("add")
def watch(name: str, ref: str, asset_type: TypeOpt = None, actor: ActorOpt = "cli") -> None:
    with _registry(actor) as reg:
        reg.ensure_watchlist(name)
        i = _resolve(reg, ref, asset_type)
        added = reg.watch(name, i.instrument_id)
    console.print(f"{i.canonical_symbol} {'added to' if added else 'already in'} {name}")


@watchlist_app.command("remove")
def unwatch(
    name: str,
    ref: str,
    reason: Annotated[str, typer.Option()],
    asset_type: TypeOpt = None,
    actor: ActorOpt = "cli",
) -> None:
    with _registry(actor) as reg:
        i = _resolve(reg, ref, asset_type)
        reg.unwatch(name, i.instrument_id, reason)
    console.print(f"{i.canonical_symbol} removed from {name}")


# ---- seed ------------------------------------------------------------------------------------


def seed(
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Validate and roll back")] = False,
    actor: ActorOpt = "seed",
) -> None:
    """Import a watchlist seed YAML (idempotent; rolls back on any conflict)."""
    engine = create_db_engine()
    session: Session = session_factory(engine)()
    try:
        report = import_seed(InstrumentRegistry(session, actor=actor), load_seed(path))
        for conflict in report.conflicts:
            console.print(f"[red]conflict:[/red] {conflict}")
        console.print(summarize(report))
        if dry_run or not report.ok:
            session.rollback()
            console.print("rolled back" + (" (dry run)" if dry_run else " (conflicts)"))
            if not report.ok:
                raise typer.Exit(1)
        else:
            session.commit()
            console.print("committed")
    except PQPError as exc:
        session.rollback()
        console.print(f"[red]error:[/red] {exc}")
        raise typer.Exit(1) from exc
    finally:
        session.close()
        engine.dispose()
