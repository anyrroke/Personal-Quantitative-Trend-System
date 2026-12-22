from collections.abc import Iterator
from pathlib import Path

import pytest

from pqp.core.config import Settings, get_settings


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Isolate a test from the developer's real environment and .env file."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.chdir(tmp_path)  # no .env in cwd
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--live", action="store_true", help="run tests that call real external APIs")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Live tests are deselected (not skipped) unless --live is given; they are a separate,
    explicitly-run verification step."""
    if config.getoption("--live"):
        return
    keep = [i for i in items if "live" not in i.keywords]
    deselected = [i for i in items if "live" in i.keywords]
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = keep
