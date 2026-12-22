"""`mdata providers | history | quality` - thin wrappers over the market data services."""

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table
from sqlalchemy import func, select

from pqp.core.config import get_settings
from pqp.core.enums import AssetType, Interval
from pqp.core.errors import PQPError
from pqp.instruments import InstrumentRegistry
from pqp.market_data.history import store
from pqp.market_data.history.query import unified_bars
from pqp.market_data.history.service import HistoryService, Mode, RunReport, parse_day
from pqp.market_data.providers.config import load_providers_config
from pqp.market_data.providers.registry import ProviderRegistry
from pqp.storage import app_engine, owner_engine, session_factory, session_scope
from pqp.storage.models import dq, md, ref

console = Console() if sys.stdout.isatty() else Console(width=200)
providers_app = typer.Typer(help="Data providers", no_args_is_help=True)
history_app = typer.Typer(help="Historical bars", no_args_is_help=True)
quality_app = typer.Typer(help="Data quality", no_args_is_help=True)

DEFAULT_CONFIG = Path("config/providers.yaml")
ConfigOpt = Annotated[Path, typer.Option("--config", help="Provider config YAML")]
RUN_DIR = Path("data/runs")  # git-ignored; run reports until ops.ingestion_runs exists


def _registry(config: Path) -> ProviderRegistry:
    return ProviderRegistry(load_providers_config(config), get_settings())


def _fail(exc: Exception) -> None:
    console.print(f"[red]error:[/red] {exc}")
    raise typer.Exit(1) from exc


# ---- providers -----------------------------------------------------------------------------


@providers_app.command("status")
def providers_status(config: ConfigOpt = DEFAULT_CONFIG) -> None:
    """Availability of each configured provider (no network calls)."""
    table = Table("provider", "availability", "capabilities", "detail")
    for s in _registry(config).statuses():
        caps = (
            ", ".join(c.capability.value for c in s.descriptor.capabilities) if s.descriptor else ""
        )
        table.add_row(s.code, s.availability.value, caps, s.detail)
    console.print(table)


@providers_app.command("verify")
def providers_verify(code: str, config: ConfigOpt = DEFAULT_CONFIG) -> None:
    """Real API check of one provider; result stored in dq.provider_status."""
    try:
        provider = _registry(config).create(code)
        health = asyncio.run(provider.verify())
    except PQPError as exc:
        _fail(exc)
        return
    engine = app_engine()
    with session_scope(session_factory(engine)) as session:
        store.insert_provider_health(session, health)
    engine.dispose()
    console.print(f"{code}: {health.state} latency={health.latency_ms}ms")
    for cap, state in health.capabilities.items():
        console.print(f"  {cap}: {state} {health.details.get(cap.value, '')}")
    if health.state != "OK":
        raise typer.Exit(1)


# ---- history ---------------------------------------------------------------------------------


@history_app.command("fetch")
def history_fetch(
    interval: Annotated[list[Interval], typer.Option("--interval", "-i")] = [Interval.D1],  # noqa: B006
    watchlist: Annotated[str | None, typer.Option(help="Watchlist name")] = "core",
    symbol: Annotated[
        list[str] | None, typer.Option("--symbol", "-s", help="Overrides --watchlist")
    ] = None,
    asset_type: Annotated[AssetType | None, typer.Option("--type", "-t")] = None,
    start: Annotated[str | None, typer.Option(help="YYYY-MM-DD (UTC)")] = None,
    end: Annotated[str | None, typer.Option(help="YYYY-MM-DD (UTC), exclusive")] = None,
    full: Annotated[
        bool, typer.Option("--full", help="Full backfill instead of incremental")
    ] = False,
    source: Annotated[str | None, typer.Option(help="Force one source")] = None,
    config: ConfigOpt = DEFAULT_CONFIG,
) -> None:
    """Fetch historical bars (incremental by default; idempotent)."""
    engine = app_engine()
    factory = session_factory(engine)
    try:
        with session_scope(factory) as session:
            reg = InstrumentRegistry(session)
            if symbol:
                ids = []
                for s in symbol:
                    found = reg.find(s, asset_type=asset_type)
                    if len(found) != 1:
                        raise PQPError(f"{s!r}: {len(found)} live matches; use --type")
                    ids.append(found[0].instrument_id)
            else:
                assert watchlist is not None
                ids = [e.instrument_id for e in reg.watchlist(watchlist)]
        service = HistoryService(factory, _registry(config))
        reports = []
        for iv in interval:
            report = asyncio.run(
                service.run(
                    ids,
                    iv,
                    mode=Mode.FULL if full else Mode.INCREMENTAL,
                    start=parse_day(start),
                    end=parse_day(end),
                    source=source,
                )
            )
            reports.append(report)
            _print_report(report)
        RUN_DIR.mkdir(parents=True, exist_ok=True)
        path = RUN_DIR / f"history-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
        path.write_text(json.dumps([r.to_dict() for r in reports], indent=2, default=str))
        console.print(f"run report: {path}")
        if any(r.outcome.value == "FAILED" for rep in reports for r in rep.results):
            raise typer.Exit(2)
    except PQPError as exc:
        _fail(exc)
    finally:
        engine.dispose()


def _print_report(report: RunReport) -> None:
    table = Table(
        "symbol",
        "type",
        "interval",
        "source",
        "outcome",
        "received",
        "new",
        "upd",
        "same",
        "missing",
        "score",
        "issues",
        "notes",
    )
    for r in report.results:
        table.add_row(
            r.symbol,
            r.asset_type,
            r.interval,
            r.source or "-",
            r.outcome.value,
            str(r.received),
            str(r.inserted),
            str(r.updated),
            str(r.unchanged),
            str(r.missing_bars),
            str(r.quality_score if r.quality_score is not None else "-"),
            ", ".join(f"{k}:{v}" for k, v in sorted(r.issues.items())),
            "; ".join(r.errors + r.unavailable)[:120],
        )
    console.print(table)
    console.print(report.summary())


@history_app.command("show")
def history_show(
    symbol: str,
    interval: Annotated[Interval, typer.Option("--interval", "-i")] = Interval.D1,
    asset_type: Annotated[AssetType | None, typer.Option("--type", "-t")] = None,
    source: Annotated[str, typer.Option()] = "yfinance",
    last: Annotated[int, typer.Option(help="Most recent N bars")] = 10,
) -> None:
    """Unified view: OHLCV + adjusted_close with explicit price basis."""
    engine = app_engine()
    try:
        with session_scope(session_factory(engine)) as session:
            found = InstrumentRegistry(session).find(symbol, asset_type=asset_type)
            if len(found) != 1:
                raise PQPError(f"{symbol!r}: {len(found)} live matches; use --type")
            rows = unified_bars(session, found[0].instrument_id, interval, source, limit=last)
    except PQPError as exc:
        _fail(exc)
        return
    finally:
        engine.dispose()
    table = Table(
        "timestamp (UTC)",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "adj_close",
        "basis",
        "source",
        "collected_at",
        "quality",
        "final",
    )
    for r in rows:
        table.add_row(
            r.timestamp.strftime("%Y-%m-%d %H:%M"),
            str(r.open),
            str(r.high),
            str(r.low),
            str(r.close),
            str(r.volume),
            str(r.adjusted_close),
            r.price_basis.value,
            r.source,
            r.collected_at.strftime("%Y-%m-%d %H:%M:%S"),
            r.quality_status.value,
            "yes" if r.is_final else "no",
        )
    console.print(table)


# ---- quality -----------------------------------------------------------------------------------


@quality_app.command("report")
def quality_report(source: Annotated[str, typer.Option()] = "yfinance") -> None:
    """Stored bars per instrument/interval with quality status counts and dq events."""
    engine = app_engine()
    with session_scope(session_factory(engine)) as session:
        keys = (
            ref.Instrument.canonical_symbol,
            ref.Instrument.asset_type,
            md.Bar.interval,
            md.Bar.adjustment,
            md.Bar.quality_status,
        )
        rows = session.execute(
            select(
                *keys, func.count(), func.min(md.Bar.bar_start_ts), func.max(md.Bar.bar_start_ts)
            )
            .join(ref.Instrument, ref.Instrument.instrument_id == md.Bar.instrument_id)
            .where(md.Bar.source == source)
            .group_by(*keys)
            .order_by(*keys)
        ).all()
        event_keys = (dq.QualityEvent.check_type, dq.QualityEvent.severity)
        events = session.execute(
            select(*event_keys, func.count())
            .where(dq.QualityEvent.source == source)
            .group_by(*event_keys)
            .order_by(*event_keys)
        ).all()
    engine.dispose()
    table = Table("symbol", "type", "interval", "basis", "status", "bars", "first", "last")
    for sym, at, iv, adj, status, n, first, last in rows:
        table.add_row(
            sym, at, iv, adj, status, str(n), f"{first:%Y-%m-%d}", f"{last:%Y-%m-%d %H:%M}"
        )
    console.print(table)
    ev = Table("check", "severity", "events")
    for check, severity, n in events:
        ev.add_row(check, severity, str(n))
    console.print(ev)


@quality_app.command("rules")
def quality_rules() -> None:
    """Show the versioned bar rule sets (active one marked)."""
    from pqp.market_data.quality.rules import ACTIVE_BAR_RULES, RULESETS, rules_to_json

    for version, rules in RULESETS.items():
        marker = " (ACTIVE)" if rules is ACTIVE_BAR_RULES else ""
        console.print(f"[bold]{version}{marker}[/bold]: {rules.description}")
        console.print(json.dumps(rules_to_json(rules)["price_moves"], indent=1))


@quality_app.command("adjusted-plan")
def quality_adjusted_plan(
    source: Annotated[str, typer.Option()] = "yfinance",
    output: Annotated[Path | None, typer.Option(help="Write the plan as JSON")] = None,
) -> None:
    """DRY RUN (read-only connection): statuses SPLIT_DIVIDEND rows would inherit."""
    from pqp.market_data.history.maintenance import adjusted_status_plan

    engine = app_engine(read_only=True)
    try:
        with session_factory(engine)() as session:
            plan = adjusted_status_plan(session, source=source)
            session.rollback()
    finally:
        engine.dispose()
    console.print(f"rows={plan.rows} series={plan.series}")
    for title, counter in (
        ("current", plan.current),
        ("planned", plan.planned),
        ("transitions", plan.transitions),
        ("reasons", plan.reasons),
    ):
        console.print(f"{title}: {dict(counter.most_common())}")
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(
                {
                    "rows": plan.rows,
                    "series": plan.series,
                    "current": plan.current,
                    "planned": plan.planned,
                    "transitions": plan.transitions,
                    "reasons": plan.reasons,
                    "samples": plan.samples,
                },
                indent=2,
            )
        )
        console.print(f"plan written: {output}")


@quality_app.command("replay")
def quality_replay(
    interval: Annotated[list[Interval] | None, typer.Option("--interval", "-i")] = None,
    source: Annotated[str, typer.Option()] = "yfinance",
) -> None:
    """Read-only replay of bars-v1 vs bars-v2 over stored history (price-move findings)."""
    from pqp.market_data.history.maintenance import replay_price_rules

    engine = app_engine(read_only=True)
    try:
        with session_factory(engine)() as session:
            cells = replay_price_rules(
                session, source=source, intervals=tuple(interval) if interval else None
            )
            session.rollback()
    finally:
        engine.dispose()
    table = Table("interval", "asset type", "bars", "v1 flagged", "v1 ppm", "v2 flagged", "v2 ppm")
    keys = sorted(
        {(iv, at) for _, iv, at in cells},
        key=lambda k: (["1m", "5m", "15m", "1h", "1d", "1w", "1mo"].index(k[0]), k[1]),
    )
    for iv, at in keys:
        v1, v2 = cells.get(("bars-v1", iv, at)), cells.get(("bars-v2", iv, at))
        if v1 and v2:
            table.add_row(
                iv, at, str(v1.bars), str(v1.flagged), str(v1.ppm), str(v2.flagged), str(v2.ppm)
            )
    console.print(table)


@quality_app.command("adjusted-apply")
def quality_adjusted_apply(
    expect_total: Annotated[int, typer.Option(help="Approved total rows (dry run)")],
    expect_valid: Annotated[int, typer.Option()],
    expect_suspect: Annotated[int, typer.Option()],
    expect_invalid: Annotated[int, typer.Option()],
    expect_unchecked: Annotated[int, typer.Option()],
    operator: Annotated[str, typer.Option(help="Person executing the approved change")],
    reason: Annotated[str, typer.Option(help="Approval reference")],
    approved: Annotated[bool, typer.Option("--i-have-approval", help="Required")] = False,
    source: Annotated[str, typer.Option()] = "yfinance",
) -> None:
    """WRITES: guarded adjusted-status apply (single transaction, snapshot, exact counts)."""
    from pqp.market_data.history.maintenance import (
        ExpectedCounts,
        MaintenanceError,
        apply_adjusted_statuses,
    )

    if not approved:
        _fail(PQPError("refusing to write without --i-have-approval"))
    expected = ExpectedCounts(
        expect_total, expect_valid, expect_suspect, expect_invalid, expect_unchecked
    )
    engine = owner_engine()  # MIGRATION_DATABASE_URL (owner)
    try:
        result = apply_adjusted_statuses(
            engine, expected, operator=operator, reason=reason, source=source
        )
    except (MaintenanceError, PQPError) as exc:
        _fail(exc)
        return
    finally:
        engine.dispose()
    console.print(
        f"applied run_id={result.run_id} rows={result.updated_rows} sha256={result.snapshot_sha256}"
    )
    console.print(f"transitions: {result.transitions}")


@quality_app.command("adjusted-rollback")
def quality_adjusted_rollback(
    run_id: Annotated[str, typer.Argument(help="APPLY run to revert")],
    operator: Annotated[str, typer.Option()],
    reason: Annotated[str, typer.Option()],
    approved: Annotated[bool, typer.Option("--i-have-approval", help="Required")] = False,
) -> None:
    """WRITES: restore adjusted statuses (and updated_at) from an APPLY run's snapshot."""
    import uuid

    from pqp.market_data.history.maintenance import (
        MaintenanceError,
        rollback_adjusted_statuses,
    )

    if not approved:
        _fail(PQPError("refusing to write without --i-have-approval"))
    engine = owner_engine()  # MIGRATION_DATABASE_URL (owner)
    try:
        result = rollback_adjusted_statuses(
            engine, uuid.UUID(run_id), operator=operator, reason=reason
        )
    except (MaintenanceError, PQPError) as exc:
        _fail(exc)
        return
    finally:
        engine.dispose()
    console.print(
        f"rolled back {run_id}: rollback_run_id={result.run_id} rows={result.updated_rows}"
    )
