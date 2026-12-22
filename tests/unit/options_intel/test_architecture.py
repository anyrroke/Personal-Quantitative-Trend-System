"""options_intel is pure computation: standard library + pqp.core + itself only (no database,
network, provider, storage or file access)."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

PKG = Path(__file__).resolve().parents[3] / "src" / "pqp" / "options_intel"
ALLOWED_PQP = ("pqp.core", "pqp.options_intel")
FORBIDDEN_STDLIB = {"socket", "urllib", "http", "sqlite3", "subprocess", "requests", "httpx"}


def imports(path: Path) -> set[str]:
    out = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            out.add(node.module)
    return out


def test_options_intel_depends_only_on_stdlib_and_core() -> None:
    for f in PKG.glob("*.py"):
        for mod in imports(f):
            top = mod.split(".")[0]
            if top == "pqp":
                assert mod.startswith(ALLOWED_PQP), f"{f.name} imports {mod}"
            else:
                assert top in sys.stdlib_module_names or top == "__future__", f"{f.name}: {mod}"
                assert top not in FORBIDDEN_STDLIB, f"{f.name}: {mod}"
    assert not any("open(" in f.read_text(encoding="utf-8") for f in PKG.glob("*.py"))
