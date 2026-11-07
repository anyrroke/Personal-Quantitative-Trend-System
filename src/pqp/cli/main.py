"""`mdata` command-line entry point."""

import typer
from rich.console import Console
from rich.table import Table

from pqp import __version__
from pqp.core.config import Settings, get_settings

app = typer.Typer(help="PersonalQuantPlatform market data CLI", no_args_is_help=True)
console = Console()

CREDENTIAL_GROUPS: dict[str, tuple[str, ...]] = {
    "PostgreSQL": ("database_url",),
    "Longbridge": ("longport_app_key", "longport_app_secret", "longport_access_token"),
    "Financial Modeling Prep": ("fmp_api_key",),
    "Alpha Vantage": ("alphavantage_api_key",),
    "FRED": ("fred_api_key",),
    "SEC EDGAR": ("sec_user_agent",),
}


@app.command()
def version() -> None:
    """Print the package version."""
    console.print(__version__)


@app.command()
def config() -> None:
    """Show which settings are configured (values are never printed)."""
    settings: Settings = get_settings()
    table = Table("Component", "Status", "Missing env vars")
    for component, fields in CREDENTIAL_GROUPS.items():
        missing = settings.missing(*fields)
        status = "[red]missing[/red]" if missing else "[green]configured[/green]"
        table.add_row(component, status, ", ".join(missing) or "-")
    console.print(table)
    console.print("Configured only means non-empty; access is verified later by each provider.")
