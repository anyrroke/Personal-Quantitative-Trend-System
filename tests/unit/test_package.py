import importlib
import pkgutil
import tomllib
from pathlib import Path

import pqp

ROOT = Path(__file__).resolve().parents[2]


def test_version_matches_pyproject() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert pqp.__version__ == pyproject["project"]["version"]


def test_all_modules_import() -> None:
    names = [m.name for m in pkgutil.walk_packages(pqp.__path__, prefix="pqp.")]
    assert "pqp.market_data.providers" in names
    for name in names:
        importlib.import_module(name)
