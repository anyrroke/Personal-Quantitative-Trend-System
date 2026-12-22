"""Phase 7 architecture rules (CLAUDE.md section 0, Phase 7 exception).

* pqp.backtest imports only the standard library, pqp (root version), pqp.core, pqp.calendar
  and itself - no storage, market_data, providers, brokers, valuation, intelligence, factors;
* no trading vocabulary, no network / file / environment access.
"""

import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "src" / "pqp" / "backtest"
STDLIB = set(sys.stdlib_module_names)
FORBIDDEN_STDLIB = {"socket", "ssl", "http", "urllib", "ftplib", "smtplib", "subprocess", "shutil",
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


def test_expected_modules() -> None:
    assert {"data", "strategy", "costs", "engine", "metrics", "validation", "robustness",
            "record", "adapters", "types"} <= {p.stem for p in FILES}  # fmt: skip


def test_imports_only_allowed_layers() -> None:
    for path in FILES:
        for mod in imports(path):
            top = mod.split(".")[0]
            if top == "pqp":
                allowed = ("pqp.core", "pqp.calendar", "pqp.backtest")
                assert mod == "pqp" or mod.startswith(allowed), (path.name, mod)
            else:
                assert top in STDLIB and top not in FORBIDDEN_STDLIB, (path.name, mod)


TRADE_WORDS = re.compile(
    r"\b(place_order|submit_order|cancel_order|modify_order|send_order|create_order|"
    r"exchange_currency|transfer_funds|execute_trade|broker_client|live_trading)\b"
)


def test_no_trading_vocabulary_or_io() -> None:
    for path in FILES:
        text = path.read_text()
        assert not TRADE_WORDS.search(text), path.name
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in ("open", "exec", "eval", "__import__"), path.name
            if isinstance(node, ast.Attribute):
                assert node.attr not in ("environ", "getenv", "write_text", "write_bytes"), (
                    path.name, node.attr)  # fmt: skip


def test_runtime_import_loads_no_forbidden_layer() -> None:
    code = (
        "import sys, pqp.backtest.engine, pqp.backtest.validation, pqp.backtest.record, "
        "pqp.backtest.adapters, pqp.backtest.robustness\n"
        "bad=[m for m in sys.modules if m.startswith(('pqp.storage','pqp.market_data',"
        "'pqp.valuation','pqp.intelligence','pqp.factors','sqlalchemy','httpx','longport',"
        "'ib_async'))]\nprint(bad)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_outputs_carry_no_trading_note() -> None:
    from pqp.backtest.types import NO_TRADING

    assert "no order is sent" in NO_TRADING and "not a forecast" in NO_TRADING
    assert "NO_TRADING" in (PKG / "engine.py").read_text()
    assert "NO_TRADING" in (PKG / "record.py").read_text()
