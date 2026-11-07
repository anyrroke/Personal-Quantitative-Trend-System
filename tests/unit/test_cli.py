import pytest
from typer.testing import CliRunner

from pqp import __version__
from pqp.cli.main import app

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.stdout


@pytest.mark.usefixtures("clean_env")
def test_config_reports_missing_without_leaking(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "test-placeholder-not-a-real-key"
    monkeypatch.setenv("FRED_API_KEY", secret)
    result = runner.invoke(app, ["config"], terminal_width=200)
    assert result.exit_code == 0
    assert "LONGPORT_APP_KEY" in result.stdout
    assert secret not in result.stdout
