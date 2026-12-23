"""Phase 9 architecture rules (import scans): web entry layer -> services -> engines -> core;
auth is independent; Phase 5-8 / core never import the new layers; routers call one service
method; no trading calls; no synthetic data in src."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "src" / "pqp"
API, SERVICES, AUTH = SRC / "api", SRC / "services", SRC / "auth"
ENGINES = ("intelligence", "valuation", "backtest", "portfolio", "factors")
# the FastAPI stack: fastapi + starlette (+ anyio, starlette's concurrency library) + pydantic
API_THIRD_PARTY = {"fastapi", "starlette", "anyio", "pydantic", "pydantic_settings"}
TRADE_CALLS = {
    "place_order",
    "submit_order",
    "cancel_order",
    "modify_order",
    "send_order",
    "create_order",
    "execute_trade",
    "rebalance_account",
    "transfer_funds",
}


def imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def files(pkg: Path) -> list[Path]:
    out = sorted(pkg.rglob("*.py"))
    assert out, pkg
    return out


def test_api_imports_only_services_auth_core_and_the_web_stack() -> None:
    for path in files(API):
        for mod in imports(path):
            top = mod.split(".")[0]
            if top == "pqp":
                assert mod == "pqp" or mod.startswith(
                    ("pqp.api", "pqp.services", "pqp.auth", "pqp.core")
                ), (path.name, mod)
            else:
                assert top in sys.stdlib_module_names or top in API_THIRD_PARTY, (path.name, mod)


def test_api_never_touches_storage_providers_or_engines() -> None:
    banned = (
        "pqp.storage",
        "pqp.market_data",
        "pqp.calendar",
        "pqp.instruments",
        *(f"pqp.{e}" for e in ENGINES),
    )
    for path in files(API):
        bad = {
            m
            for m in imports(path)
            if m.startswith(banned)
            or m.split(".")[0] in {"sqlalchemy", "psycopg", "alembic", "httpx"}
        }
        assert not bad, (path.name, bad)


def test_services_do_not_import_the_web_layer_or_storage() -> None:
    for path in files(SERVICES):
        for mod in imports(path):
            top = mod.split(".")[0]
            assert top not in {
                "fastapi",
                "starlette",
                "uvicorn",
                "httpx",
                "sqlalchemy",
                "psycopg",
                "anyio",
                "pydantic_settings",
            }, (path.name, mod)
            assert not mod.startswith(
                ("pqp.api", "pqp.auth", "pqp.storage", "pqp.cli", "pqp.market_data.providers")
            ), (path.name, mod)


def test_auth_is_independent() -> None:
    for path in files(AUTH):
        for mod in imports(path):
            top = mod.split(".")[0]
            if top == "pqp":
                assert mod.startswith("pqp.auth"), (path.name, mod)
            else:
                assert top in sys.stdlib_module_names or top in {"argon2", "bcrypt"}, (
                    path.name,
                    mod,
                )


def test_lower_layers_never_import_services_api_or_auth() -> None:
    for pkg in (*ENGINES, "core", "calendar", "market_data", "storage", "instruments", "cli"):
        for path in files(SRC / pkg):
            bad = {
                m for m in imports(path) if m.startswith(("pqp.services", "pqp.api", "pqp.auth"))
            }
            assert not bad, (path.relative_to(SRC), bad)


def test_routers_call_at_most_one_service_method() -> None:
    for path in files(API / "routers"):
        tree = ast.parse(path.read_text())
        for fn in [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            if not any(
                isinstance(d, ast.Call)
                and isinstance(d.func, ast.Attribute)
                and d.func.attr in {"get", "post", "websocket"}
                for d in fn.decorator_list
            ):
                continue
            calls = [
                n
                for n in ast.walk(fn)
                if isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and "services" in ast.unparse(n.func).split(".")[:3]
                and ast.unparse(n.func).count(".") >= 3
            ]
            auth_calls = [
                n
                for n in ast.walk(fn)
                if isinstance(n, ast.Call) and ast.unparse(n.func).startswith("c.auth.")
            ]
            assert len(calls) + len(auth_calls) <= 1 or fn.name == "websocket_endpoint", (
                path.name,
                fn.name,
                [ast.unparse(c.func) for c in calls + auth_calls],
            )


def test_no_trading_calls_or_permissions_anywhere_new() -> None:
    for pkg in (API, SERVICES, AUTH):
        for path in files(pkg):
            text = path.read_text()
            for node in ast.walk(ast.parse(text)):
                if isinstance(node, ast.Call):
                    name = (
                        node.func.attr
                        if isinstance(node.func, ast.Attribute)
                        else (node.func.id if isinstance(node.func, ast.Name) else "")
                    )
                    assert name not in TRADE_CALLS | {"exec", "eval"}, (path.name, name)
            assert "trade:" not in text and "trading:" not in text, path.name


def test_no_synthetic_or_fabricated_data_in_src() -> None:
    for pkg in (API, SERVICES, AUTH):
        for path in files(pkg):
            assert "SYNTHETIC" not in path.read_text(), path.name


def test_runtime_import_loads_no_storage_provider_or_db_driver() -> None:
    code = (
        "import sys, pqp.api.app, pqp.api.main\n"
        "bad=[m for m in sys.modules if m.startswith(('pqp.storage','pqp.market_data.providers',"
        "'sqlalchemy','psycopg','longport','yfinance','ib_async','pqp.cli'))]\n"
        "print(bad)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=ROOT
    )
    assert out.stdout.strip() == "[]"


def test_only_the_service_layer_composes_the_engines() -> None:
    """Outside the Phase 5-8 packages themselves, pqp.services is the only importer of the
    intelligence / valuation / back-test / portfolio engines (API and auth never reach them).
    CTA-1: `strategies` is an engine package of the same tier (it reuses the back-test cost
    model and metrics), so it may import them and only services may import it.
    Phase 11: `portfolio_risk` and `coordination` are engine packages of the same tier."""
    phase_pkgs = ("intelligence", "valuation", "backtest", "portfolio", "strategies",
                  "portfolio_risk", "coordination")  # fmt: skip
    engines = tuple(f"pqp.{e}" for e in phase_pkgs)
    for path in files(SRC):
        rel = path.relative_to(SRC)
        if rel.parts[0] in (*phase_pkgs, "services"):
            continue
        bad = {m for m in imports(path) if m.startswith(engines)}
        assert not bad, (rel, bad)
