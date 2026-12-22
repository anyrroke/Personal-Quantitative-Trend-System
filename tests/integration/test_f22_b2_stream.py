# ruff: noqa: E501 - long SQL literals
"""Phase 3B-F2-2b-2: pg_dump (pqp_test) streamed through age with a throw-away test key.

Production is never contacted. The archive is only ever read back as a stream: listed with
`pg_restore --list` or read completely into /dev/null - it is never restored into a database.
"""

import importlib.util
import os
import sys
from pathlib import Path

import pytest
from sqlalchemy import make_url

from pqp.core.config import get_settings

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("f22", ROOT / "scripts" / "f22.py")
assert _spec and _spec.loader
f22 = importlib.util.module_from_spec(_spec)
sys.modules["f22"] = f22
_spec.loader.exec_module(f22)


@pytest.fixture(scope="module")
def su() -> tuple[str, str]:
    s = get_settings()
    if s.test_superuser_url is None:
        pytest.skip("TEST_SUPERUSER_URL is required")
    u = make_url(s.test_superuser_url.get_secret_value())
    return f22.socket_dir(u), str(u.username)


@pytest.fixture
def keys(tmp_path: Path) -> tuple[Path, Path]:
    ident, rec = tmp_path / "age" / "test.agekey", tmp_path / "age" / "recipients.txt"
    f22.generate_age_key(ident, rec)
    return ident, rec


def test_streamed_backup_of_the_test_database(
    tmp_path: Path, keys: tuple[Path, Path], su: tuple[str, str]
) -> None:
    ident, rec = keys
    sock, user = su
    out_dir = tmp_path / "backup"
    out_dir.mkdir(mode=0o700)
    producer = [
        f22.pg_bin("pg_dump"),
        "-h",
        sock,
        "-U",
        user,
        "-d",
        "pqp_test",
        "--format=custom",
        "--compress=6",
        "--no-password",
    ]
    env = {**os.environ, "PGOPTIONS": "-c default_transaction_read_only=on"}
    res = f22.encrypt_stream(producer, out_dir / "pqp_test.dump.age", rec, env=env)
    assert sorted(os.listdir(out_dir)) == ["pqp_test.dump.age"]  # no plaintext file at any point
    assert res.plaintext_bytes > 10_000

    listed = f22.decrypt_stream(
        out_dir / "pqp_test.dump.age", ident, [f22.pg_bin("pg_restore"), "--list"]
    )
    assert (
        listed.plaintext_sha256 == res.plaintext_sha256
    )  # integrity: decrypted stream == dumped stream
    counts = f22.toc_counts(listed.consumer_output)
    import psycopg

    with psycopg.connect(
        host=sock, user=user, dbname="pqp_test", options="-c default_transaction_read_only=on"
    ) as c:
        tables = c.execute(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname IN ('ref','raw','md','fund','macro','dq','curated','public') AND c.relkind = 'r'"
        ).fetchone()[0]
        seqs = c.execute(
            "SELECT count(*) FROM pg_sequences WHERE schemaname IN ('ref','raw','md','fund','macro','dq','curated','public')"
        ).fetchone()[0]
        triggers = c.execute(
            "SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace WHERE NOT t.tgisinternal AND n.nspname IN ('ref','raw','md','fund','macro','dq','curated','public')"
        ).fetchone()[0]
    assert (counts["TABLE"], counts["TABLE DATA"], counts["SEQUENCE"], counts["TRIGGER"]) == (
        tables,
        tables,
        seqs,
        triggers,
    )
    assert counts["EXTENSION"] == 1  # btree_gist

    # the whole archive (all data blocks) can be read sequentially from a pipe - the way a
    # streamed restore would read it - without writing anything
    full = f22.decrypt_stream(
        out_dir / "pqp_test.dump.age", ident, [f22.pg_bin("pg_restore"), "--file=/dev/null"]
    )
    assert full.plaintext_sha256 == res.plaintext_sha256


# consumer that always exits 0 and prints how many credential-looking strings it saw
COUNT_SECRETS = (
    "import re, sys; "
    "print(len(re.findall(r'PASSWORD|SCRAM-SHA-256|md5[0-9a-f]{32}', sys.stdin.read())))"
)


def test_globals_without_passwords(
    tmp_path: Path, keys: tuple[Path, Path], su: tuple[str, str]
) -> None:
    ident, rec = keys
    sock, user = su
    producer = [
        f22.pg_bin("pg_dumpall"),
        "-h",
        sock,
        "-U",
        user,
        "--globals-only",
        "--no-role-passwords",
        "--no-password",
    ]
    res = f22.encrypt_stream(producer, tmp_path / "globals.sql.age", rec)
    shown = f22.decrypt_stream(
        tmp_path / "globals.sql.age",
        ident,
        [sys.executable, "-c", COUNT_SECRETS],
    )
    assert shown.plaintext_sha256 == res.plaintext_sha256
    assert shown.consumer_output.strip() == "0"


def test_failing_dump_produces_no_backup(
    tmp_path: Path, keys: tuple[Path, Path], su: tuple[str, str]
) -> None:
    _, rec = keys
    sock, user = su
    producer = [
        f22.pg_bin("pg_dump"),
        "-h",
        sock,
        "-U",
        user,
        "-d",
        "zz_f22_no_such_db_test",
        "--format=custom",
        "--no-password",
    ]
    out = tmp_path / "bad.dump.age"
    with pytest.raises(f22.F22Error, match="encryption stream failed"):
        f22.encrypt_stream(producer, out, rec)
    assert not out.exists()
