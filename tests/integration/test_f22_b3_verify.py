# ruff: noqa: E501 - long SQL literals
"""Phase 3B-F2-2b-3: the restore comparators on real catalog data of pqp_test.

Nothing is restored, created or dropped. Differences are introduced only inside a superuser
transaction that is always rolled back.
"""

import importlib.util
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pqp.core.config import get_settings

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("f22", ROOT / "scripts" / "f22.py")
assert _spec and _spec.loader
f22 = importlib.util.module_from_spec(_spec)
sys.modules["f22"] = f22
_spec.loader.exec_module(f22)


@pytest.fixture
def conn() -> Iterator[Any]:
    if get_settings().test_superuser_url is None:
        pytest.skip("TEST_SUPERUSER_URL is required")
    c = f22.connect("superuser", "pqp_test")
    yield c
    c.rollback()
    c.close()


def snapshot(c: Any) -> dict[str, Any]:
    return {
        "schema": f22.schema_dump("pqp_test"),
        "acl": f22.acl_snapshot(c),
        "fingerprint": f22.fingerprint(c),
        "special": f22.special_checks(c),
    }


def test_comparator_is_deterministic_on_real_data(conn: Any) -> None:
    a, b = snapshot(conn), snapshot(conn)
    problems = f22.restore_verification(a, b)
    # identical snapshots: only the audited production baseline (MRNA / adjusted rows) is
    # absent from the test database
    assert problems and all(p.startswith("special vs audited baseline:") for p in problems)
    assert {p.split(": ")[1] for p in problems} == {
        "adjusted differs",
        "mrna_key_bars differs",
        "mrna_non_valid differs",
    }


def test_comparator_detects_acl_and_data_changes(conn: Any) -> None:
    before = snapshot(conn)
    conn.execute("GRANT SELECT ON md.bars TO PUBLIC")  # rolled back by the fixture
    conn.execute(
        "INSERT INTO ref.exchanges (mic, name, country, timezone, calendar_code) VALUES ('ZZF2', 'zz', 'US', 'UTC', 'XNYS')"
    )
    # acl_snapshot() / fingerprint() end the transaction, so read the changed ACLs directly first
    acl = [
        [str(v) for v in r]
        for r in conn.execute(
            f22.ACL_SNAPSHOT_SQL["relations"], {"s": list(f22.DATA_SCHEMAS)}
        ).fetchall()
    ]
    changed = dict(before["acl"])
    changed["relations"] = acl
    fp = f22.fingerprint(conn)  # sees the uncommitted row, then rolls back
    problems = f22.restore_verification(before, {**before, "acl": changed, "fingerprint": fp})
    assert "acl: relations differs" in problems
    assert "data: table ref.exchanges differs" in problems
