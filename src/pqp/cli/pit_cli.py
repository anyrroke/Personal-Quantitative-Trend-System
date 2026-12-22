"""`mdata pit ingest-sec | ingest-fred` - thin wrapper over PitIngestionService (P2 R2).

Sources are built only through ProviderRegistry (wiring), so a disabled provider or missing
credentials stop the command before any request is sent. The point-in-time store is in
memory until migration 0005 is approved and applied; the command reports what one run
fetched and would write (optionally as JSON), it does not persist facts yet.
"""

import asyncio
import json
import sys
from datetime import date
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from pqp.core.config import get_settings
from pqp.core.errors import PQPError
from pqp.market_data.ingestion.pit_service import BatchReport, PitIngestionService
from pqp.market_data.ingestion.wiring import create_fred_source, create_sec_source
from pqp.market_data.pit.store import PointInTimeStore
from pqp.market_data.providers.config import load_providers_config
from pqp.market_data.providers.registry import ProviderRegistry
from pqp.market_data.resilience import RateLimiterRegistry

console = Console() if sys.stdout.isatty() else Console(width=200)
pit_app = typer.Typer(help="Point-in-time fundamentals / macro (SEC EDGAR, FRED)",
                      no_args_is_help=True)  # fmt: skip

DEFAULT_CONFIG = Path("config/providers.yaml")
ConfigOpt = Annotated[Path, typer.Option("--config", help="Provider config YAML")]
ReportOpt = Annotated[Path | None, typer.Option("--report", help="Write the report as JSON")]
ConcurrencyOpt = Annotated[int, typer.Option(min=1, max=16, help="Units fetched in parallel")]


def _registry(config: Path) -> ProviderRegistry:
    return ProviderRegistry(load_providers_config(config), get_settings())


def _finish(batch: BatchReport, report: Path | None) -> None:
    table = Table("Unit", "Source", "Status", "Added", "Dup", "Events", "Conflicts", "Error")
    for r in batch.reports:
        s = r.stats
        table.add_row(r.unit, r.source, r.status.value,
                      *(str(x) for x in ((s.added, s.duplicates, s.publication_events,
                                          s.conflicts) if s else ("-",) * 4)),
                      r.error or "")  # fmt: skip
    console.print(table)
    console.print(batch.summary())
    console.print("[yellow]facts are held in memory only (persistence pending migration 0005)")
    if report is not None:
        payload = {"summary": batch.summary(), "units": [r.to_dict() for r in batch.reports]}
        report.write_text(json.dumps(payload, indent=2, default=str))
    if not batch.complete:
        raise typer.Exit(2)


@pit_app.command("ingest-sec")
def ingest_sec(
    ciks: Annotated[list[str], typer.Argument(help="CIKs (any width; normalized to 10 digits)")],
    config: ConfigOpt = DEFAULT_CONFIG,
    report: ReportOpt = None,
    concurrency: ConcurrencyOpt = 4,
) -> None:
    """Fetch submissions + XBRL facts per company; each company is all-or-nothing."""
    try:
        registry = _registry(config)
        source = create_sec_source(registry, RateLimiterRegistry())
    except PQPError as exc:  # disabled / no adapter / missing credentials: nothing was sent
        console.print(f"[red]error:[/red] {exc}")
        raise typer.Exit(1) from exc

    async def run() -> BatchReport:
        service = PitIngestionService(PointInTimeStore(), sec=source, concurrency=concurrency)
        return await service.ingest_companies(ciks)

    _finish(asyncio.run(run()), report)


@pit_app.command("ingest-fred")
def ingest_fred(
    series: Annotated[list[str], typer.Argument(help="FRED series ids")],
    start: Annotated[str | None, typer.Option(help="Observation start YYYY-MM-DD")] = None,
    end: Annotated[str | None, typer.Option(help="Observation end YYYY-MM-DD")] = None,
    config: ConfigOpt = DEFAULT_CONFIG,
    report: ReportOpt = None,
    concurrency: ConcurrencyOpt = 4,
) -> None:
    """Fetch every vintage of each series; each series is all-or-nothing."""
    try:
        first = date.fromisoformat(start) if start else None
        last = date.fromisoformat(end) if end else None
        registry = _registry(config)
        source = create_fred_source(registry, RateLimiterRegistry())
    except (PQPError, ValueError) as exc:
        console.print(f"[red]error:[/red] {exc}")
        raise typer.Exit(1) from exc

    async def run() -> BatchReport:
        service = PitIngestionService(PointInTimeStore(), fred=source, concurrency=concurrency)
        return await service.ingest_series_many(series, first, last)

    _finish(asyncio.run(run()), report)
