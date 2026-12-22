"""pqp.riskmodel is pure computation: standard library and pqp.core only; no network, file,
process, database or randomness modules; no trading calls; lower layers do not import it."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "src" / "pqp" / "riskmodel"
FORBIDDEN_STDLIB = {"socket", "ssl", "http", "urllib", "ftplib", "smtplib", "subprocess",
                    "shutil", "sqlite3", "tempfile", "os", "pathlib", "asyncio", "threading",
                    "random", "zipfile", "io"}  # fmt: skip
TRADE_CALLS = {"place_order", "submit_order", "cancel_order", "modify_order", "send_order",
               "create_order", "execute_trade", "rebalance_account", "transfer_funds"}  # fmt: skip


def imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def test_imports_only_stdlib_core_and_itself() -> None:
    for path in PKG.glob("*.py"):
        for mod in imports(path):
            top = mod.split(".")[0]
            if top == "pqp":
                assert mod.startswith(("pqp.core", "pqp.riskmodel")), (path.name, mod)
            else:
                assert top in sys.stdlib_module_names, (path.name, mod)
                assert top not in FORBIDDEN_STDLIB, (path.name, mod)


def test_no_trading_calls() -> None:
    for path in PKG.glob("*.py"):
        names = {n.attr if isinstance(n, ast.Attribute) else n.id
                 for n in ast.walk(ast.parse(path.read_text()))
                 if isinstance(n, (ast.Attribute, ast.Name))}  # fmt: skip
        assert not names & TRADE_CALLS, path.name


def test_engines_and_core_do_not_import_riskmodel() -> None:
    for pkg in ("core", "factors", "intelligence", "valuation", "backtest", "portfolio",
                "calendar"):  # fmt: skip
        for path in (ROOT / "src" / "pqp" / pkg).rglob("*.py"):
            assert not any(m.startswith("pqp.riskmodel") for m in imports(path)), path
