"""Every code path in src/ that writes md.bars must assert MD_BARS_WRITE_LOCK in the same
function, before the write. New write paths fail this test until they do."""

import ast
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "pqp"

SQL_WRITE = re.compile(
    r"\b(INSERT\s+INTO|UPDATE|DELETE\s+FROM|TRUNCATE(\s+TABLE)?|COPY|MERGE\s+INTO|ALTER\s+TABLE)\s+(ONLY\s+)?md\.bars\b",
    re.IGNORECASE,
)
ORM_WRITERS = {"insert", "update", "delete"}

# The complete, reviewed list (file, function). Changing it requires review.
EXPECTED = {
    ("market_data/history/store.py", "upsert_bars"),
    ("market_data/history/store.py", "set_bar_quality"),
    ("market_data/history/maintenance.py", "_write_decisions"),
    ("market_data/history/maintenance.py", "rollback_adjusted_statuses"),
}


def _is_md_bar(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "Bar"
        and (isinstance(node.value, ast.Name) and node.value.id == "md")
    )


def _own_nodes(fn: ast.AST) -> list[ast.AST]:
    """Nodes of `fn` excluding nested function bodies (they are scanned on their own)."""
    out: list[ast.AST] = []
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            continue
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            continue  # docstring / bare string statement: prose, not executed SQL
        out.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return out


def _name(f: ast.AST) -> str:
    return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""


def _writes(fn: ast.AST) -> list[int]:
    lines: list[int] = []
    for node in _own_nodes(fn):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if SQL_WRITE.search(node.value):
                lines.append(node.lineno)
        elif isinstance(node, ast.Call):
            if _name(node.func) in ORM_WRITERS and node.args and _is_md_bar(node.args[0]):
                lines.append(node.lineno)  # insert(md.Bar) / update(md.Bar) / delete(md.Bar)
            if _is_md_bar(node.func):
                lines.append(node.lineno)  # md.Bar(...) -> session.add / merge
    return sorted(lines)


def _lock_check_line(fn: ast.AST) -> int | None:
    lines = [
        n.lineno
        for n in _own_nodes(fn)
        if isinstance(n, ast.Call) and _name(n.func) == "assert_xact_lock_held"
    ]
    return min(lines) if lines else None


def _inventory() -> dict[tuple[str, str], tuple[list[int], int | None]]:
    found: dict[tuple[str, str], tuple[list[int], int | None]] = {}
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        for fn in ast.walk(ast.parse(path.read_text())):
            if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef) and (w := _writes(fn)):
                found[(rel, fn.name)] = (w, _lock_check_line(fn))
    return found


def test_no_module_level_writes() -> None:
    for path in SRC.rglob("*.py"):
        assert not _writes(ast.parse(path.read_text())), path


def test_inventory_is_exactly_the_reviewed_list() -> None:
    assert set(_inventory()) == EXPECTED


def test_every_writer_asserts_lock_before_first_write() -> None:
    for where, (writes, lock_line) in _inventory().items():
        assert lock_line is not None, f"{where} writes md.bars without assert_xact_lock_held"
        assert lock_line < min(writes), (
            f"{where}: lock check (line {lock_line}) after write {writes}"
        )


def test_scanner_detects_all_write_forms() -> None:
    samples = [
        'def a(s):\n    s.execute(text("UPDATE md.bars SET x = 1"))\n',
        'def b(s):\n    s.execute(text("insert into md.bars values (1)"))\n',
        'def c(s):\n    s.execute(text("DELETE FROM md.bars"))\n',
        'def d(s):\n    s.execute(text("TRUNCATE md.bars"))\n',
        'def e(s):\n    s.execute(text("COPY md.bars FROM STDIN"))\n',
        "def f(s):\n    s.execute(insert(md.Bar).values([]))\n",
        "def g(s):\n    s.execute(update(md.Bar))\n",
        "def h(s):\n    s.execute(delete(md.Bar))\n",
        "def i(s):\n    s.add(md.Bar(instrument_id=1))\n",
        'def j(s):\n    s.execute(text("ALTER TABLE md.bars DISABLE TRIGGER t"))\n',
    ]
    for src in samples:
        fn = ast.parse(src).body[0]
        assert _writes(fn), src
        assert _lock_check_line(fn) is None
    assert not _writes(
        ast.parse('def k(s):\n    s.execute(text("SELECT * FROM md.bars"))\n').body[0]
    )
    doc = 'def m(s):\n    """rollback needs ALTER TABLE md.bars"""\n    return 1\n'
    assert not _writes(ast.parse(doc).body[0])  # docstrings are prose, not SQL
