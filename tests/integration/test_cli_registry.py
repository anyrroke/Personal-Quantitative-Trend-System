"""`mdata` registry commands end-to-end against the test database.

These commands commit, so the module points DATABASE_URL at TEST_DATABASE_URL and rebuilds
the test database afterwards.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from typer.testing import CliRunner

from pqp.cli.main import app
from pqp.core.config import get_settings
from pqp.storage import create_db_engine
from tests.integration.conftest import alembic_config, reset_database

pytestmark = pytest.mark.integration

SEED = str(Path(__file__).resolve().parents[2] / "config" / "watchlist.seed.yaml")
runner = CliRunner()


@pytest.fixture(scope="module", autouse=True)
def cli_on_test_db(test_db_url: str) -> Iterator[None]:
    def rebuild() -> None:
        engine = create_db_engine(test_db_url)
        reset_database(engine)
        engine.dispose()
        command.upgrade(alembic_config(test_db_url), "head")

    rebuild()
    mp = pytest.MonkeyPatch()
    mp.setenv("DATABASE_URL", test_db_url)
    # the CLI runs as the *_test owner: only allowed with APP_ENV=test on a *_test database
    mp.setenv("APP_ENV", "test")
    mp.setenv("MIGRATION_DATABASE_URL", test_db_url)
    get_settings.cache_clear()
    yield
    mp.undo()
    get_settings.cache_clear()
    rebuild()


def run(*args: str) -> str:
    result = runner.invoke(app, list(args), terminal_width=200)
    assert result.exit_code == 0, result.output
    return result.output


def test_seed_dry_run_then_commit() -> None:
    out = run("seed", SEED, "--dry-run")
    assert "'created': 24" in out and "rolled back (dry run)" in out
    assert "0 instrument(s)" in run("instruments", "list")
    out = run("seed", SEED)
    assert "'created': 24" in out and "committed" in out
    assert "'unchanged': 24" in run("seed", SEED)  # idempotent


def test_list_by_type() -> None:
    out = run("instruments", "list", "--type", "INDEX")
    assert "6 instrument(s)" in out
    for symbol in ("SPX", "NDX", "COMP", "DJI", "RUT", "SOX"):
        assert symbol in out
    assert "INDEX_POINTS" in out


def test_show_etf_with_relation() -> None:
    out = run("instruments", "show", "SPY")
    assert "ARCX" in out and "yfinance" in out and "VERIFIED" in out
    assert "relation SPY -TRACKS-> SPX" in out
    out = run("instruments", "show", "SPX")
    assert "relation SPY -TRACKS-> SPX" in out and "(unknown)" in out


def test_watchlist_cycle() -> None:
    assert "24 row(s)" in run("watchlist", "show")
    run("watchlist", "remove", "core", "MRNA", "--reason", "cli test")
    assert "23 row(s)" in run("watchlist", "show")
    run("watchlist", "add", "core", "MRNA")
    assert "24 row(s)" in run("watchlist", "show")
    history = run("watchlist", "show", "--history")
    assert "25 row(s)" in history and "cli test" in history


def test_add_ambiguous_symbol_needs_type() -> None:
    run("instruments", "add", "ZZCLI", "--type", "STOCK", "--currency", "USD")
    run("instruments", "add", "ZZCLI", "--type", "INDEX", "--currency", "USD")
    result = runner.invoke(app, ["instruments", "show", "ZZCLI"], terminal_width=200)
    assert result.exit_code == 1 and "ambiguous" in result.output
    assert "INDEX_POINTS" in run("instruments", "show", "ZZCLI", "--type", "INDEX")


def test_mapping_verify_and_errors() -> None:
    out = run("mappings", "add", "ZZCLI", "fmp", "ZZCLI", "--type", "STOCK")
    mapping_id = out.split()[1].rstrip(":")
    assert "VERIFIED" in run("mappings", "verify", mapping_id, "VERIFIED", "--note", "test")
    dup = runner.invoke(app, ["mappings", "add", "ZZCLI", "fmp", "ZZ2", "--type", "STOCK"])
    assert dup.exit_code == 1 and "ex_symbol_mappings_instrument_period" in dup.output


def test_delist_and_relist() -> None:
    out = run("instruments", "delist", "ZZCLI", "2026-11-01", "--type", "STOCK", "--reason", "test")
    instrument_id = out.split("(")[1].split(")")[0]
    assert "ZZCLI" not in run("instruments", "list", "--type", "STOCK")
    assert "DELISTED" in run("instruments", "list", "--type", "STOCK", "--all")
    run("instruments", "relist", instrument_id, "2026-11-05")
    assert "ZZCLI" in run("instruments", "list", "--type", "STOCK")
