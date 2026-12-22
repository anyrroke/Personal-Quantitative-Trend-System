"""Step 7: architecture rules for the Factor Library (CLAUDE.md section 0 exception).

* pqp.factors imports only the standard library, pqp.core, pqp.calendar and itself;
* pqp.calendar stays pure computation (no DB / network / vendor / file-writing modules);
* Entry Safety never imports the Momentum module (directly or transitively);
* at run time, an evaluation opens no socket, starts no process and writes no file.
"""

import ast
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "src" / "pqp"
FACTORS = SRC / "factors"
STDLIB = set(sys.stdlib_module_names)
NETWORK_OR_IO = {"socket", "ssl", "http", "urllib", "ftplib", "smtplib", "subprocess", "shutil",
                 "sqlite3", "tempfile"}  # fmt: skip
FORBIDDEN_THIRD_PARTY = {"sqlalchemy", "alembic", "psycopg", "httpx", "requests", "yaml",
                         "yfinance", "longport", "ib_async", "ib_insync", "tenacity"}  # fmt: skip


def imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def test_factors_import_only_stdlib_core_calendar_and_itself() -> None:
    for path in FACTORS.glob("*.py"):
        for mod in imports(path):
            top = mod.split(".")[0]
            if top == "pqp":
                assert mod.startswith(("pqp.core", "pqp.calendar", "pqp.factors")), (path, mod)
            else:
                assert top in STDLIB and top not in NETWORK_OR_IO, (path.name, mod)


def test_calendar_package_is_pure() -> None:
    allowed_third_party = {"pandas", "pandas_market_calendars"}
    for path in (SRC / "calendar").glob("*.py"):
        for mod in imports(path):
            top = mod.split(".")[0]
            assert top not in FORBIDDEN_THIRD_PARTY | NETWORK_OR_IO, (path.name, mod)
            if top == "pqp":
                assert mod.startswith(("pqp.core", "pqp.calendar")), (path.name, mod)
            elif top not in STDLIB:
                assert top in allowed_third_party, (path.name, mod)


def _factor_graph() -> dict[str, set[str]]:
    return {
        f"pqp.factors.{p.stem}": {m for m in imports(p) if m.startswith("pqp.factors.")}
        for p in FACTORS.glob("*.py")
        if p.stem != "__init__"
    }


def test_entry_safety_does_not_depend_on_momentum() -> None:
    graph = _factor_graph()
    seen, todo = set(), ["pqp.factors.entry_safety"]
    while todo:
        mod = todo.pop()
        if mod in seen:
            continue
        seen.add(mod)
        todo.extend(graph.get(mod, ()))
    assert "pqp.factors.momentum" not in seen and "pqp.factors.dual" not in seen
    assert {"pqp.factors.entry_safety", "pqp.factors.momentum"} <= graph["pqp.factors.dual"]


PROBE = r"""
import json, socket, sys
events = {"socket": 0, "subprocess": 0, "file_write": [], "env": 0}
def hook(ev, args):
    if ev.startswith("socket."): events["socket"] += 1
    elif ev in ("subprocess.Popen", "os.system", "os.posix_spawn", "os.fork", "os.exec"):
        events["subprocess"] += 1
    elif ev == "open":
        mode = args[1]
        if (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
                isinstance(mode, int) and mode & 0o3):
            events["file_write"].append(str(args[0]))
def deny(*a, **k): raise RuntimeError("network blocked")
socket.socket.connect = deny
socket.create_connection = deny
import pqp.factors as f
from tests.unit.factors.synthetic import AS_OF, instrument_series, make_input
from pqp.core.enums import AssetType
inp = make_input(instrument_series(drift=0.003, vol=0.008), AS_OF,
                 market=instrument_series(seed=77, asset_type=AssetType.ETF))
sys.addaudithook(hook)
r = f.evaluate(inp)
loaded = sorted(m for m in ("sqlalchemy", "psycopg", "httpx", "yfinance", "longport",
                            "pqp.storage", "pqp.market_data") if m in sys.modules)
print(json.dumps({"events": events, "loaded": loaded, "scored": r.momentum.score is not None}))
"""


def test_evaluation_has_no_side_effects() -> None:
    out = subprocess.run([sys.executable, "-c", PROBE], cwd=ROOT, capture_output=True, text=True,
                         check=True, timeout=300)  # fmt: skip
    result = json.loads(out.stdout.strip().splitlines()[-1])
    assert result["events"] == {"socket": 0, "subprocess": 0, "file_write": [], "env": 0}
    assert result["loaded"] == [] and result["scored"] is True


BLOCK_MOMENTUM = r"""
import importlib.abc, json, sys, types
from pathlib import Path
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name in ("pqp.factors.momentum", "pqp.factors.dual"):
            raise ImportError(f"{name} is blocked")
        return None
sys.meta_path.insert(0, Block())
import pqp
pkg = types.ModuleType("pqp.factors")  # skip the package __init__ (which imports momentum)
pkg.__path__ = [str(Path(pqp.__file__).parent / "factors")]
sys.modules["pqp.factors"] = pkg
from pqp.factors.entry_safety import compute_entry_safety
from tests.unit.factors.synthetic import AS_OF, instrument_series, make_input
r = compute_entry_safety(make_input(instrument_series(drift=0.003, vol=0.008), AS_OF))
loaded = "pqp.factors.momentum" in sys.modules
print(json.dumps({"score": r.score_exact, "momentum_loaded": loaded}))
"""


def test_entry_safety_runs_with_momentum_blocked() -> None:
    out = subprocess.run([sys.executable, "-c", BLOCK_MOMENTUM], cwd=ROOT, capture_output=True,
                         text=True, check=True, timeout=300)  # fmt: skip
    blocked = json.loads(out.stdout.strip().splitlines()[-1])
    from pqp.factors import compute_entry_safety
    from tests.unit.factors.synthetic import AS_OF, instrument_series, make_input

    normal = compute_entry_safety(make_input(instrument_series(drift=0.003, vol=0.008), AS_OF))
    assert blocked["momentum_loaded"] is False and blocked["score"] == normal.score_exact
