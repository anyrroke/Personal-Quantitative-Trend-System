"""R-1 architecture rules: the scanner never bypasses the admission layer, never re-implements
scores (only the public pqp.factors API) and has no network / vendor dependency."""

import ast
from pathlib import Path

SCANNER = Path(__file__).resolve().parents[3] / "src" / "pqp" / "scanner"
FORBIDDEN = {"pqp.storage.models.md", "pqp.storage.models.raw", "pqp.market_data.providers",
             "pqp.factors.momentum", "pqp.factors.entry_safety", "pqp.factors.indicators",
             "httpx", "requests", "socket", "yfinance", "longport", "ib_async",
             "subprocess"}  # fmt: skip


def imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def test_scanner_imports_stay_inside_the_allowed_layers() -> None:
    for path in SCANNER.glob("*.py"):
        mods = imports(path)
        bad = {m for m in mods if any(m == f or m.startswith(f + ".") for f in FORBIDDEN)}
        assert not bad, (path.name, bad)
        factor_modules = {m for m in mods if m.startswith("pqp.factors.")}
        assert factor_modules <= {"pqp.factors.params"}, (path.name, factor_modules)


def test_only_the_source_module_touches_the_database_and_never_with_raw_sql() -> None:
    for path in SCANNER.glob("*.py"):
        mods = imports(path)
        db = {m for m in mods if m.startswith(("sqlalchemy", "pqp.storage", "pqp.market_data"))}
        if path.name == "sources.py":
            assert db <= {"sqlalchemy.orm", "pqp.market_data.access"}, db
        else:
            assert not db, (path.name, db)
        src = path.read_text()
        assert "text(" not in src and "execute(" not in src, path.name
