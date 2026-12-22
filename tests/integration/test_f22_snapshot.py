# ruff: noqa: E501 - long SQL literals
"""Phase 3B-F2-2b-2: consistent_snapshot() against REAL PostgreSQL snapshot identifiers on pqp_test.

Moved unchanged from tests/unit/test_f22.py (F2-2b-2 v3) so that unit tests never touch a
database. Needs TEST_SUPERUSER_URL (superuser socket on pqp_test); production is never contacted.
"""

import importlib.util
import sys
from pathlib import Path
from typing import Any

import psycopg
import pytest

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("f22", ROOT / "scripts" / "f22.py")
assert _spec and _spec.loader
f22 = importlib.util.module_from_spec(_spec)
sys.modules["f22"] = f22
_spec.loader.exec_module(f22)


# ---- actual snapshot identifiers on PostgreSQL (pqp_test) ------------------------------------------


@pytest.fixture
def pg() -> Any:
    from pqp.core.config import get_settings

    if get_settings().test_superuser_url is None:
        pytest.skip("TEST_SUPERUSER_URL is required for the snapshot tests")
    c = f22.connect("superuser", "pqp_test")
    yield c
    c.rollback()
    c.close()


def _other() -> Any:
    return f22.connect("superuser", "pqp_test", autocommit=True)


@pytest.mark.integration
def test_real_snapshot_is_stable_exported_and_released(pg: Any) -> None:
    with f22.consistent_snapshot(pg, export=True) as info:
        first = pg.execute("SELECT pg_current_snapshot()::text").fetchone()[0]
        captured = f22.capture_checks(pg, info)
        assert (
            pg.execute("SELECT pg_current_snapshot()::text").fetchone()[0]
            == first
            == info["snapshot"]
        )
        with f22.connect("superuser", "pqp_test") as imp:  # what pg_dump --snapshot does
            imp.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            imp.execute(f"SET TRANSACTION SNAPSHOT '{info['exported']}'")
            assert (
                imp.execute("SELECT pg_current_snapshot()::text").fetchone()[0] == info["snapshot"]
            )
            imp.rollback()
    assert (
        captured["snapshot"]["id"] == info["snapshot"]
        and len(captured["fingerprint"]["tables"]) >= 30
    )
    assert pg.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    assert (pg.isolation_level, pg.read_only) == (None, None)
    with _other() as o:
        state = o.execute(
            "SELECT state FROM pg_stat_activity WHERE pid = %s", (pg.info.backend_pid,)
        ).fetchone()[0]
    assert state == "idle"  # not "idle in transaction": snapshot and locks released


@pytest.mark.integration
def test_concurrent_commits_are_invisible_inside_the_snapshot(pg: Any) -> None:
    with _other() as o:
        o.execute("DROP TABLE IF EXISTS public.zz_f22_snapprobe")
        o.execute("CREATE TABLE public.zz_f22_snapprobe (id int PRIMARY KEY)")
    try:
        with f22.consistent_snapshot(pg) as info:
            before = f22.fingerprint(pg, schemas=("public",), end_transaction=False)["tables"][
                "public.zz_f22_snapprobe"
            ]
            with _other() as o:
                o.execute("INSERT INTO public.zz_f22_snapprobe VALUES (1)")  # committed elsewhere
            during = f22.fingerprint(pg, schemas=("public",), end_transaction=False)["tables"][
                "public.zz_f22_snapprobe"
            ]
            assert (
                pg.execute("SELECT pg_current_snapshot()::text").fetchone()[0] == info["snapshot"]
            )
        assert before == during and before["rows"] == 0
        after = f22.fingerprint(pg, schemas=("public",))["tables"]["public.zz_f22_snapprobe"]
        assert after["rows"] == 1
    finally:
        with _other() as o:
            o.execute("DROP TABLE IF EXISTS public.zz_f22_snapprobe")


@pytest.mark.integration
def test_a_check_ending_the_transaction_early_is_detected(pg: Any) -> None:
    with pytest.raises(f22.F22Error, match="snapshot changed"), f22.consistent_snapshot(pg):
        f22.fingerprint(pg, schemas=("public",))  # default end_transaction=True ends it
    assert pg.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    assert pg.execute("SELECT 1").fetchone()[0] == 1  # connection still usable
    pg.rollback()


@pytest.mark.integration
def test_errors_inside_roll_back_and_release(pg: Any) -> None:
    with pytest.raises(psycopg.Error), f22.consistent_snapshot(pg):
        pg.execute("SELECT * FROM zz_no_such_table")
    assert pg.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    assert (pg.isolation_level, pg.read_only) == (None, None)
    assert pg.execute("SELECT 1").fetchone()[0] == 1
    pg.rollback()


# ---- added in F2-2b-2 v3 as direct evidence: pg_dump --snapshot reads the OPEN snapshot ---------


def test_pg_dump_reads_the_open_snapshot_and_fails_after_it_closed(pg: Any, tmp_path: Path) -> None:
    """A row committed AFTER the snapshot was exported is absent from both the pg_dump archive
    (read back as SQL text only - never restored into a database) and the in-snapshot
    fingerprint; once the snapshot is closed, the exported id can no longer be used."""
    from sqlalchemy import make_url

    from pqp.core.config import get_settings

    u = make_url(get_settings().test_superuser_url.get_secret_value())  # type: ignore[union-attr]
    sock, user = f22.socket_dir(u), str(u.username)
    ident, rec = tmp_path / "age" / "k", tmp_path / "age" / "r"
    f22.generate_age_key(ident, rec)  # throw-away test key
    with _other() as o:
        o.execute("DROP TABLE IF EXISTS public.zz_f22_dumpprobe")
        o.execute("CREATE TABLE public.zz_f22_dumpprobe (id int PRIMARY KEY)")
    try:
        with f22.consistent_snapshot(pg, export=True) as info:
            with _other() as o:
                o.execute(
                    "INSERT INTO public.zz_f22_dumpprobe VALUES (424242)"
                )  # committed after export
            producer = [
                f22.pg_bin("pg_dump"), "-h", sock, "-U", user, "-d", "pqp_test",
                f"--snapshot={info['exported']}", "--format=custom", "--no-password",
                "--table=public.zz_f22_dumpprobe",
            ]  # fmt: skip
            dumped = f22.encrypt_stream(
                producer, tmp_path / "in.age", rec
            )  # while the snapshot is open
            checks = f22.capture_checks(pg, info)  # same snapshot
        assert checks["fingerprint"]["tables"]["public.zz_f22_dumpprobe"]["rows"] == 0
        sql = f22.decrypt_stream(
            tmp_path / "in.age", ident, [f22.pg_bin("pg_restore"), "--data-only", "--file=-"]
        )
        assert sql.plaintext_sha256 == dumped.plaintext_sha256
        assert (
            "COPY public.zz_f22_dumpprobe" in sql.consumer_output
            and "424242" not in sql.consumer_output
        )
        with pytest.raises(f22.F22Error, match="encryption stream failed"):
            f22.encrypt_stream(producer, tmp_path / "late.age", rec)  # exported id is invalid now
        assert not (tmp_path / "late.age").exists()
        assert (
            f22.fingerprint(pg, schemas=("public",))["tables"]["public.zz_f22_dumpprobe"]["rows"]
            == 1
        )
    finally:
        with _other() as o:
            o.execute("DROP TABLE IF EXISTS public.zz_f22_dumpprobe")
