"""Phase 8 architecture rules: pqp.portfolio imports only the standard library, pqp.core and
itself (Phase 5 / 6 / 7 outputs are read through adapters, never imported); no storage, provider,
broker, network or file modules; no order / trading calls; no other package imports it."""

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "src" / "pqp" / "portfolio"
FORBIDDEN_STDLIB = {
    "socket",
    "ssl",
    "http",
    "urllib",
    "ftplib",
    "smtplib",
    "subprocess",
    "shutil",
    "sqlite3",
    "tempfile",
    "os",
    "pathlib",
    "asyncio",
    "threading",
    "random",
}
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


def test_expected_modules() -> None:
    assert {p.stem for p in PKG.glob("*.py")} == {
        "__init__", "types", "contract", "returns", "risk", "limits", "optimize", "sizing",
        "adapters", "assessment", "report"}  # fmt: skip


def test_imports_only_stdlib_core_and_itself() -> None:
    for path in PKG.glob("*.py"):
        for mod in imports(path):
            top = mod.split(".")[0]
            if top == "pqp":
                assert mod.startswith(("pqp.core", "pqp.portfolio")), (path.name, mod)
            else:
                assert top in sys.stdlib_module_names and top not in FORBIDDEN_STDLIB, (
                    path.name,
                    mod,
                )


def test_no_trading_calls_or_io() -> None:
    for path in PKG.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call):
                name = node.func.id if isinstance(node.func, ast.Name) else (
                    node.func.attr if isinstance(node.func, ast.Attribute) else "")  # fmt: skip
                assert name not in TRADE_CALLS | {"open", "exec", "eval", "__import__"}, (
                    path.name, name)  # fmt: skip


def test_lower_layers_do_not_import_portfolio() -> None:
    # Phase 9 (user-authorised 2026-12-03): pqp.services is the single composition layer above
    # the engines; tests/unit/phase9/test_layering.py checks that nothing else (api, auth, ...)
    # imports them, so this rule keeps applying to every other package.
    services = ROOT / "src" / "pqp" / "services"
    for path in (ROOT / "src" / "pqp").rglob("*.py"):
        if PKG in path.parents or services in path.parents:
            continue
        # exact package match: pqp.portfolio_risk (Phase 11) is a different package
        assert not any(m == "pqp.portfolio" or m.startswith("pqp.portfolio.")
                       for m in imports(path)), path  # fmt: skip
