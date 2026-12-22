"""`mdata providers|history|quality` end-to-end on the test DB with a scripted Yahoo."""

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from alembic import command
from typer.testing import CliRunner

from pqp.cli.main import app
from pqp.core.config import get_settings
from pqp.core.enums import AssetType, VerificationStatus
from pqp.core.models import InstrumentSpec, MappingSpec
from pqp.instruments import InstrumentRegistry
from pqp.storage import create_db_engine, session_factory
from tests.fakes.yahoo import daily_frame
from tests.integration import history_fakes
from tests.integration.conftest import alembic_config, reset_database

pytestmark = pytest.mark.integration
runner = CliRunner()


@pytest.fixture(scope="module")
def env(test_db_url: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    engine = create_db_engine(test_db_url)
    reset_database(engine)
    command.upgrade(alembic_config(test_db_url), "head")
    with session_factory(engine)() as s:
        reg = InstrumentRegistry(s)
        i = reg.register(
            InstrumentSpec(canonical_symbol="ZZCLI", asset_type=AssetType.STOCK, currency="USD")
        )
        reg.add_mapping(
            i.instrument_id,
            MappingSpec(
                source="yfinance",
                vendor_symbol="ZZCLI",
                verification_status=VerificationStatus.VERIFIED,
            ),
        )
        reg.ensure_watchlist("zzlist")
        reg.watch("zzlist", i.instrument_id)
        s.commit()
    work = tmp_path_factory.mktemp("cli")
    config = work / "providers.yaml"
    config.write_text(
        "providers:\n"
        "  yfinance:\n    enabled: true\n"
        "    adapter: tests.integration.history_fakes:ScriptedYahoo\n"
        "    retry: {max_attempts: 1}\n"
        "  internal:\n    enabled: true\n"
    )
    history_fakes.SCRIPT.set("ZZCLI", daily_frame(date(2026, 10, 1), date(2026, 11, 6)))
    mp = pytest.MonkeyPatch()
    mp.setenv("DATABASE_URL", test_db_url)
    # the CLI runs as the *_test owner: only allowed with APP_ENV=test on a *_test database
    mp.setenv("APP_ENV", "test")
    mp.setenv("MIGRATION_DATABASE_URL", test_db_url)
    mp.chdir(work)
    get_settings.cache_clear()
    yield config
    mp.undo()
    get_settings.cache_clear()
    reset_database(engine)
    engine.dispose()
    command.upgrade(alembic_config(test_db_url), "head")


def run(*args: str) -> str:
    result = runner.invoke(app, list(args), terminal_width=220)
    assert result.exit_code == 0, result.output
    return result.output


def test_providers_status(env: Path) -> None:
    out = run("providers", "status", "--config", str(env))
    assert "yfinance" in out and "AVAILABLE" in out and "HISTORICAL_BARS" in out


def test_history_fetch_show_and_quality(env: Path) -> None:
    out = run(
        "history",
        "fetch",
        "--watchlist",
        "zzlist",
        "--full",
        "--start",
        "2026-10-01",
        "--end",
        "2026-11-07",
        "--config",
        str(env),
    )
    assert "'OK': 1" in out and "'bars_inserted': 54" in out
    reports = list(Path("data/runs").glob("history-*.json"))
    assert len(reports) == 1
    again = run(
        "history",
        "fetch",
        "--symbol",
        "ZZCLI",
        "--start",
        "2026-10-01",
        "--end",
        "2026-11-07",
        "--config",
        str(env),
    )
    assert "'bars_inserted': 0" in again
    shown = run("history", "show", "ZZCLI", "--last", "3")
    assert "SPLIT" in shown and "VALID" in shown and "2026-11-06" in shown
    quality = run("quality", "report")
    assert "ZZCLI" in quality and "SPLIT_DIVIDEND" in quality


def test_history_fetch_failure_exit_code(env: Path) -> None:
    from tests.fakes.yahoo import HTTPError

    history_fakes.SCRIPT.set("ZZCLI", HTTPError("HTTP Error 404: "))
    result = runner.invoke(
        app,
        [
            "history",
            "fetch",
            "--symbol",
            "ZZCLI",
            "--full",
            "--start",
            "2026-10-01",
            "--config",
            str(env),
        ],
        terminal_width=220,
    )
    assert result.exit_code == 2 and "FAILED" in result.output


def test_quality_read_only_commands(env: Path) -> None:
    history_fakes.SCRIPT.set("ZZCLI", daily_frame(date(2026, 10, 1), date(2026, 11, 6)))
    run(
        "history",
        "fetch",
        "--symbol",
        "ZZCLI",
        "--full",
        "--start",
        "2026-10-01",
        "--config",
        str(env),
    )
    rules = run("quality", "rules")
    assert "bars-v2 (ACTIVE)" in rules and "bars-v1" in rules
    plan = run("quality", "adjusted-plan", "--output", "data/plan.json")
    assert "rows=27" in plan and "planned" in plan
    assert Path("data/plan.json").exists()
    replay = run("quality", "replay", "--interval", "1d")
    assert "STOCK" in replay and "v2 ppm" in replay
