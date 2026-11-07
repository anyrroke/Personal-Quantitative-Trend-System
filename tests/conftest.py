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
