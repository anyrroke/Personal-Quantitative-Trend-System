"""P2 architecture rules: adapters depend only on core + provider contract + the shared HTTP
helper; the business layer never imports a vendor adapter or a network/database library."""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "src" / "pqp"
ADAPTERS = [SRC / "market_data/providers/sec_edgar.py", SRC / "market_data/providers/fred.py"]
BUSINESS = [
    *(SRC / "market_data/pit").glob("*.py"),
    *(SRC / "market_data/fundamentals").glob("*.py"),
    *(SRC / "market_data/macro").glob("*.py"),
]


def imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def test_adapters_depend_only_on_core_contract_and_http_helper() -> None:
    allowed = (
        "pqp.core",
        "pqp.market_data.providers.base",
        "pqp.market_data.providers.config",
        "pqp.market_data.providers.errors",
        "pqp.market_data.http_client",
    )
    for path in ADAPTERS:
        for mod in imports(path):
            if mod.startswith("pqp."):
                assert mod.startswith(allowed), (path.name, mod)


def test_business_layer_never_imports_adapters_network_or_database() -> None:
    for path in BUSINESS:
        for mod in imports(path):
            assert not mod.startswith("pqp.market_data.providers"), (path.name, mod)
            assert mod.split(".")[0] not in {"httpx", "requests", "socket", "urllib", "sqlalchemy"}


def test_only_the_http_helper_creates_http_clients() -> None:
    for path in SRC.rglob("*.py"):
        if path.name == "http_client.py":
            continue
        text = path.read_text()
        assert "httpx.AsyncClient(" not in text and "httpx.Client(" not in text, path
