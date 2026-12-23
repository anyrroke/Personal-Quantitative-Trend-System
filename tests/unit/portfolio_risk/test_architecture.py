"""Phase 11 layering (section 6): the portfolio risk engine never reads strategy signals; the
coordination layer sits above it; both are pure (stdlib + named pure pqp modules), place no
orders and do no I/O."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
RISK = ROOT / "src" / "pqp" / "portfolio_risk"
COORD = ROOT / "src" / "pqp" / "coordination"
PURE_FOR_RISK = ("pqp.portfolio_risk", "pqp.riskmodel.linalg", "pqp.riskmodel.pca_model",
                 "pqp.riskmodel.etf_model", "pqp.options_intel.bs")  # fmt: skip
PURE_FOR_COORD = (*PURE_FOR_RISK, "pqp.coordination")
TRADE_CALLS = {"place_order", "submit_order", "send_order", "buy", "sell", "cancel_order"}
IO_CALLS = {"open", "exec", "eval", "__import__", "urlopen", "connect"}


def imports(path: Path) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            # "from pqp.x import y" -> pqp.x.y (y may be a submodule); a plain name such as
            # a function gives pqp.x.f, which still starts with its package
            out |= {f"{node.module}.{a.name}" for a in node.names}
    return out


def _stdlib(m: str) -> bool:
    return m.split(".")[0] in sys.stdlib_module_names or m == "__future__"


def test_risk_engine_does_not_depend_on_strategies_or_coordination() -> None:
    for path in RISK.glob("*.py"):
        for m in imports(path):
            assert not m.startswith(("pqp.strategies", "pqp.coordination", "pqp.services",
                                     "pqp.api")), (path.name, m)  # fmt: skip
            assert _stdlib(m) or m.startswith(PURE_FOR_RISK), (path.name, m)


def test_coordination_is_pure_and_above_the_risk_engine() -> None:
    for path in COORD.glob("*.py"):
        for m in imports(path):
            assert not m.startswith(("pqp.strategies", "pqp.services", "pqp.api")), (
                path.name, m)  # fmt: skip
            assert _stdlib(m) or m.startswith(PURE_FOR_COORD), (path.name, m)


def test_no_order_or_io_calls() -> None:
    for path in [*RISK.glob("*.py"), *COORD.glob("*.py")]:
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call):
                f = node.func
                name = f.id if isinstance(f, ast.Name) else (
                    f.attr if isinstance(f, ast.Attribute) else "")  # fmt: skip
                assert name not in TRADE_CALLS | IO_CALLS, (path.name, name)
