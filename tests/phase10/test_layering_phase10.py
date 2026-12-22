"""Phase 10-L layering: persistence is an adapter (auth / services / storage -> persistence),
runtime is the composition root, ops never imports the web layer, and nothing below imports
them. Importing the runtime entry point opens no database driver."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "pqp"


def imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def files(pkg: str) -> list[Path]:
    return sorted((SRC / pkg).rglob("*.py"))


def test_persistence_imports_only_its_allowed_layers() -> None:
    allowed = ("pqp.persistence", "pqp.auth", "pqp.services", "pqp.storage.app_models")
    for path in files("persistence"):
        for mod in imports(path):
            if mod.startswith("pqp"):
                assert mod.startswith(allowed), (path.name, mod)
            else:
                assert mod.split(".")[0] in {*sys.stdlib_module_names, "sqlalchemy"}, mod


def test_ops_never_imports_the_web_layer_or_engines() -> None:
    banned = ("pqp.api", "pqp.services", "pqp.runtime", "pqp.intelligence", "pqp.valuation",
              "pqp.backtest", "pqp.portfolio", "pqp.factors", "pqp.market_data")  # fmt: skip
    for path in files("ops"):
        bad = {m for m in imports(path) if m.startswith(banned) or m.split(".")[0] == "fastapi"}
        assert not bad, (path.name, bad)


def test_nothing_below_imports_persistence_runtime_or_ops() -> None:
    lower = ("core", "calendar", "market_data", "storage", "instruments", "factors",
             "intelligence", "valuation", "backtest", "portfolio", "services", "auth",
             "api")  # fmt: skip
    for pkg in lower:
        for path in files(pkg):
            bad = {m for m in imports(path) if m.startswith(("pqp.persistence", "pqp.runtime",
                                                              "pqp.ops"))}  # fmt: skip
            assert not bad, (path.relative_to(SRC), bad)


def test_app_tables_are_not_on_the_market_data_metadata() -> None:
    from pqp.storage.app_models import APP_SCHEMAS, app_metadata
    from pqp.storage.models import Base

    assert not {t.schema for t in Base.metadata.tables.values()} & set(APP_SCHEMAS)
    assert {t.schema for t in app_metadata.tables.values()} == set(APP_SCHEMAS)
    assert all(t.info.get("pending_revision") == "app_0001" for t in app_metadata.tables.values())


def test_importing_the_runtime_entry_point_loads_no_db_driver() -> None:
    code = (
        "import sys, pqp.runtime.server\n"
        "print([m for m in sys.modules\n"
        "       if m.startswith(('sqlalchemy', 'psycopg', 'pqp.persistence'))])"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         check=True, cwd=ROOT)  # fmt: skip
    assert out.stdout.strip() == "[]"
