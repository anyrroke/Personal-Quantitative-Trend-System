"""Phase 5 architecture rules (CLAUDE.md section 0, Phase 5 exception).

* pqp.intelligence imports only the standard library, pqp.core, pqp.calendar, pqp.factors and
  itself - no storage, providers, brokers, realtime, SDKs, network or file-writing modules;
* no trading vocabulary (order placement / cancel / FX / account mutation) in the package;
* no file writes, no environment / credential access.
"""

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "src" / "pqp" / "intelligence"
STDLIB = set(sys.stdlib_module_names)
NETWORK_OR_IO = {"socket", "ssl", "http", "urllib", "ftplib", "smtplib", "subprocess", "shutil",
                 "sqlite3", "tempfile", "os", "pathlib", "asyncio", "threading"}  # fmt: skip
FILES = sorted(PKG.glob("*.py"))


def imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def test_package_exists_with_expected_modules() -> None:
    names = {p.stem for p in FILES}
    assert {
        "types",
        "mtf",
        "regime",
        "risk",
        "news",
        "impact",
        "confidence",
        "opportunity",
        "replay",
        "catalog",
    } <= names


def test_imports_only_pure_layers() -> None:
    for path in FILES:
        for mod in imports(path):
            top = mod.split(".")[0]
            if top == "pqp":
                assert mod.startswith(("pqp.core", "pqp.calendar", "pqp.factors",
                                       "pqp.intelligence")), (path.name, mod)  # fmt: skip
            else:
                assert top in STDLIB and top not in NETWORK_OR_IO, (path.name, mod)


def test_no_storage_provider_or_broker_imports() -> None:
    for path in FILES:
        text = path.read_text()
        for bad in (
            "pqp.storage",
            "pqp.market_data",
            "pqp.instruments",
            "sqlalchemy",
            "longport",
            "ib_async",
            "ib_insync",
            "rockflow",
            "httpx",
            "requests",
        ):
            assert f"import {bad}" not in text and f"from {bad}" not in text, (path.name, bad)


TRADE_WORDS = re.compile(
    r"\b(place_order|submit_order|cancel_order|modify_order|send_order|create_order|"
    r"exchange_currency|convert_currency|transfer_funds|set_leverage|execute_trade|"
    r"buy_market|sell_market)\b"
)


def test_no_trading_vocabulary() -> None:
    for path in FILES:
        assert not TRADE_WORDS.search(path.read_text()), path.name


def test_no_file_writes_or_environment_access() -> None:
    for path in FILES:
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in ("open", "exec", "eval", "__import__"), path.name
            if isinstance(node, ast.Attribute):
                assert node.attr not in ("environ", "getenv", "write_text", "write_bytes"), (
                    path.name, node.attr)  # fmt: skip


def test_outputs_carry_no_execution_note() -> None:
    from pqp.intelligence.types import NO_EXECUTION

    assert "No Automated Execution" in NO_EXECUTION
    for mod in ("risk", "opportunity"):
        assert "NO_EXECUTION" in (PKG / f"{mod}.py").read_text()


def test_import_does_not_pull_forbidden_modules() -> None:
    import subprocess

    code = (
        "import sys, pqp.intelligence.opportunity, pqp.intelligence.replay, "
        "pqp.intelligence.news, pqp.intelligence.catalog\n"
        "bad=[m for m in sys.modules if m.startswith(('pqp.storage','pqp.market_data',"
        "'sqlalchemy','httpx','longport','ib_async'))]\nprint(bad)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"
