"""Enforce dependency rules from CLAUDE.md section 3."""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "pqp"

VENDOR_SDKS = {"longport", "yfinance", "ib_async", "ib_insync"}


def _imports(path: Path) -> set[str]:
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def test_core_depends_on_nothing_else_in_pqp() -> None:
    for path in (SRC / "core").rglob("*.py"):
        bad = {m for m in _imports(path) if m.startswith("pqp.") and not m.startswith("pqp.core")}
        assert not bad, f"{path.relative_to(SRC)} imports {bad}"


def test_vendor_sdks_only_in_provider_modules() -> None:
    providers = SRC / "market_data" / "providers"
    for path in SRC.rglob("*.py"):
        if providers in path.parents:
            continue
        bad = {m for m in _imports(path) if m.split(".")[0] in VENDOR_SDKS}
        assert not bad, f"{path.relative_to(SRC)} imports vendor SDK {bad}"


def test_providers_do_not_import_each_other() -> None:
    providers = SRC / "market_data" / "providers"
    shared = {"__init__", "base", "registry", "errors", "config"}
    vendor_modules = {p.stem for p in providers.glob("*.py")} - shared
    for path in providers.glob("*.py"):
        if path.stem in shared:
            continue
        others = {f"pqp.market_data.providers.{m}" for m in vendor_modules - {path.stem}}
        bad = _imports(path) & others
        assert not bad, f"{path.name} imports other providers {bad}"


def test_calendar_library_only_used_by_calendar_package() -> None:
    calendar_pkg = SRC / "calendar"
    for path in SRC.rglob("*.py"):
        if calendar_pkg in path.parents:
            continue
        bad = {
            m
            for m in _imports(path)
            if m.split(".")[0] in {"pandas_market_calendars", "exchange_calendars"}
        }
        assert not bad, f"{path.relative_to(SRC)} must use pqp.calendar instead of {bad}"


def test_storage_does_not_depend_on_market_data() -> None:
    for path in (SRC / "storage").rglob("*.py"):
        bad = {m for m in _imports(path) if m.startswith(("pqp.market_data", "pqp.cli"))}
        assert not bad, f"{path.relative_to(SRC)} imports {bad}"


def test_core_is_storage_and_vendor_neutral() -> None:
    """Domain models must not depend on the database, YAML, or any vendor SDK."""
    forbidden = {"sqlalchemy", "alembic", "psycopg", "yaml", "pandas_market_calendars"}
    for path in (SRC / "core").rglob("*.py"):
        bad = {m for m in _imports(path) if m.split(".")[0] in forbidden | VENDOR_SDKS}
        assert not bad, f"{path.relative_to(SRC)} imports {bad}"


def test_business_code_uses_only_the_provider_contract() -> None:
    """Outside the providers package, only the contract modules may be imported - never a
    vendor adapter module (pqp.market_data.providers.<vendor>)."""
    providers = SRC / "market_data" / "providers"
    contract = {
        "pqp.market_data.providers",
        "pqp.market_data.providers.base",
        "pqp.market_data.providers.registry",
        "pqp.market_data.providers.errors",
        "pqp.market_data.providers.config",
    }
    for path in SRC.rglob("*.py"):
        if providers in path.parents:
            continue
        bad = {
            m
            for m in _imports(path)
            if m.startswith("pqp.market_data.providers") and m not in contract
        }
        assert not bad, f"{path.relative_to(SRC)} imports vendor adapter {bad}"
