"""WP10-5: REAL encrypted backup / restore drill on a throw-away PostgreSQL cluster (never pqp /
pqp_test): pg_dump -> age -> SHA-256 manifest -> verify -> restore into an EMPTY database ->
row counts, schema revision and a login on the restored data. Tamper and refusal cases."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url

from pqp.api.app import create_app
from pqp.ops import appdb, backup
from pqp.ops.ephemeral_pg import EphemeralPostgres
from pqp.runtime import build_persistent_container
from tests.phase10.test_persistent_auth_and_records import BASE, Clock, _config, _login
from tests.unit.phase9.conftest import CSRF
from tests.unit.phase9.synthetic import DECISION_TIME, repositories

pytestmark = pytest.mark.ephemeral_pg
API = "/api/v1"


@pytest.fixture
def keys(tmp_path: Path) -> tuple[Path, Path]:
    """age key pair: identity (private) kept apart from the recipients file (public)."""
    key_dir = tmp_path / "keys"
    key_dir.mkdir(mode=0o700)
    identity = key_dir / "identity.txt"
    subprocess.run(["age-keygen", "-o", str(identity)], check=True, capture_output=True)
    public = subprocess.run(["age-keygen", "-y", str(identity)], check=True,
                            capture_output=True, text=True).stdout  # fmt: skip
    recipients = tmp_path / "recipients.txt"
    recipients.write_text(public)
    return identity, recipients


def _populate(url: str) -> None:
    clock = Clock(DECISION_TIME)
    c = TestClient(create_app(build_persistent_container(_config(url), repositories(), clock)),
                   base_url=BASE)  # fmt: skip
    _login(c)
    for _ in range(2):
        assert c.post(f"{API}/reports", json={"kind": "risk", "subject": "portfolio"},
                      headers=CSRF).status_code == 200  # fmt: skip


def _empty_db(pg: EphemeralPostgres) -> str:
    name = f"pqp_restore_{secrets.token_hex(4)}"
    pg.psql(f'CREATE DATABASE "{name}"', database="postgres")
    return pg.url.replace(f"/{pg.database}?", f"/{name}?")


def test_backup_verify_restore_drill(
    app_db: tuple[EphemeralPostgres, str], engine: object, keys: tuple[Path, Path], tmp_path: Path
) -> None:
    pg, url = app_db
    identity, recipients = keys
    _populate(url)
    out = tmp_path / "backups"
    path = backup.create(url, out, recipients)
    assert backup.NAME_RE.match(path.name) and (path.stat().st_mode & 0o777) == 0o600
    m = backup.manifest_for(path)
    assert m["app_schema_revision"] == "app_0001" and len(str(m["plaintext_sha256"])) == 64
    counts = dict(m["row_counts"])  # type: ignore[call-overload]
    assert counts["auth.users"] == 1 and counts["app.reports"] == 2 and counts["auth.events"] >= 1
    assert path.read_bytes().startswith(b"age-encryption.org/v1")  # encrypted, not a plain dump
    assert json.loads((out / "status" / "last_success.json").read_text())["backup"] == path.name

    v = backup.verify(path, identity)
    assert v["checksums"] == "OK" and int(v["archive_entries"]) > 0  # type: ignore[call-overload]

    target = _empty_db(pg)
    r = backup.restore(path, identity, target)
    assert r["integrity"] == "OK" and r["restored_rows"] == counts
    # the restored application works: the same user can log in on the restored database
    clock = Clock(DECISION_TIME)
    restored = TestClient(create_app(build_persistent_container(_config(target), repositories(),
                                                                clock)), base_url=BASE)  # fmt: skip
    _login(restored)
    assert len(restored.get(f"{API}/reports").json()["data"]) == 2


def test_backups_never_overwrite_and_tampering_is_detected(
    app_db: tuple[EphemeralPostgres, str], engine: object, keys: tuple[Path, Path], tmp_path: Path
) -> None:
    _pg, url = app_db
    identity, recipients = keys
    out = tmp_path / "backups"
    now = datetime(2026, 12, 4, 10, tzinfo=UTC)
    a = backup.create(url, out, recipients, now)
    b = backup.create(url, out, recipients, now)  # same second -> a new name, a kept intact
    assert a != b and a.exists() and b.name.endswith("-1.dump.age")
    data = bytearray(b.read_bytes())
    data[-10] ^= 0xFF
    b.write_bytes(bytes(data))
    with pytest.raises(backup.BackupError, match="ciphertext SHA-256"):
        backup.verify(b, identity)
    other = tmp_path / "other.txt"
    subprocess.run(["age-keygen", "-o", str(other)], check=True, capture_output=True)
    with pytest.raises(backup.BackupError):
        backup.verify(a, other)  # wrong private key


def test_restore_refuses_non_empty_and_forbidden_targets(
    app_db: tuple[EphemeralPostgres, str], engine: object, keys: tuple[Path, Path], tmp_path: Path
) -> None:
    _pg, url = app_db
    identity, recipients = keys
    path = backup.create(url, tmp_path / "b", recipients)
    with pytest.raises(backup.BackupError, match="not empty"):
        backup.restore(path, identity, url)  # the live database already has the schemas
    with pytest.raises(appdb.AppDbError):
        backup.restore(path, identity, "postgresql+psycopg://u@localhost/pqp")


def test_failure_is_recorded_and_prune_is_a_dry_run_by_default(
    app_db: tuple[EphemeralPostgres, str], engine: object, keys: tuple[Path, Path], tmp_path: Path
) -> None:
    _, url = app_db
    _, recipients = keys
    out = tmp_path / "b"
    with pytest.raises(backup.BackupError):
        backup.create(url, out, tmp_path / "missing-recipients.txt")
    failure = json.loads((out / "status" / "last_failure.json").read_text())
    assert "recipients" in failure["error"] and url not in json.dumps(failure)
    names = [backup.create(url, out, recipients, datetime(2026, 12, d, tzinfo=UTC)).name
             for d in (1, 2, 3)]  # fmt: skip
    assert backup.prune(out, keep=1) == [names[1], names[0]]  # dry run: nothing removed
    assert all((out / n).exists() for n in names)
    assert backup.prune(out, keep=1, yes=True) == [names[1], names[0]]
    assert [p.name for p in out.glob("*.dump.age")] == [names[2]]
    assert not (out / names[0].replace(".dump.age", ".json")).exists()


def test_empty_application_database_is_not_backed_up(
    app_db: tuple[EphemeralPostgres, str], keys: tuple[Path, Path], tmp_path: Path
) -> None:
    with pytest.raises(backup.BackupError):
        backup.create(app_db[1], tmp_path / "b", keys[1])


def test_password_never_appears_in_command_arguments() -> None:
    conn = backup._conn("postgresql+psycopg://u:S3cret@localhost:5433/pqp_appdb")
    assert "S3cret" not in " ".join(conn.args) and conn.env["PGPASSWORD"] == "S3cret"
    assert os.environ.get("PGPASSWORD") != "S3cret"  # not leaked into this process


def test_prune_orders_by_manifest_time_and_ignores_incomplete_backups(
    app_db: tuple[EphemeralPostgres, str], engine: object, keys: tuple[Path, Path], tmp_path: Path
) -> None:
    _, url = app_db
    out = tmp_path / "b"
    same = datetime(2026, 12, 4, 10, tzinfo=UTC)
    first = backup.create(url, out, keys[1], same)
    second = backup.create(url, out, keys[1], same.replace(microsecond=5))  # same second: "-1"
    stray = out / "pqp-app-20991231T000000Z.dump.age"  # no manifest: incomplete, never counted
    stray.write_bytes(b"partial")
    # by FILE NAME "-1" sorts before the plain name; by manifest time `second` is the newer one
    assert backup.prune(out, keep=1) == [first.name]
    assert stray.exists() and second.exists()


def test_failed_encryption_leaves_no_partial_backup(
    app_db: tuple[EphemeralPostgres, str], engine: object, tmp_path: Path
) -> None:
    _, url = app_db
    bad = tmp_path / "recipients.txt"
    bad.write_text("not-an-age-recipient\n")
    out = tmp_path / "b"
    with pytest.raises(backup.BackupError):
        backup.create(url, out, bad)
    assert list(out.glob("*.dump.age")) == []


@pytest.mark.parametrize(
    "ddl",
    [
        "CREATE TABLE public.foo (x int); INSERT INTO public.foo VALUES (1)",
        "CREATE VIEW public.v AS SELECT 1 AS one",
        "CREATE SEQUENCE public.s",
        "CREATE FUNCTION public.f() RETURNS int LANGUAGE sql AS 'SELECT 1'",
        "CREATE SCHEMA other",
        "CREATE TYPE public.mood AS ENUM ('a', 'b')",
    ],
)
def test_p10_fix_03_restore_refuses_any_user_object_and_changes_nothing(
    app_db: tuple[EphemeralPostgres, str], engine: object, keys: tuple[Path, Path],
    tmp_path: Path, ddl: str,
) -> None:  # fmt: skip
    pg, url = app_db
    path = backup.create(url, tmp_path / "b", keys[1])
    target = _empty_db(pg)
    assert backup.user_objects(target) == []  # a fresh database really counts as empty
    db = str(make_url(target).database)
    pg.psql(ddl, database=db)
    before = backup.user_objects(target)
    assert before
    with pytest.raises(backup.BackupError, match="not empty"):
        backup.restore(path, keys[0], target)
    assert backup.user_objects(target) == before  # nothing dropped, overwritten or added
    if "foo" in ddl:
        assert pg.psql("SELECT x FROM public.foo", database=db).strip() == "1"


def test_p10_fix_03_restore_refuses_the_running_application_database(
    app_db: tuple[EphemeralPostgres, str], engine: object, keys: tuple[Path, Path], tmp_path: Path
) -> None:
    pg, url = app_db
    path = backup.create(url, tmp_path / "b", keys[1])
    target = _empty_db(pg)
    running = str(make_url(target).database)
    with pytest.raises(backup.BackupError, match="running application database"):
        backup.restore(path, keys[0], target, running_database=running)


@pytest.mark.parametrize("racer", ["dump", "manifest"])
def test_fix06_a_file_created_concurrently_is_never_overwritten(
    app_db: tuple[EphemeralPostgres, str],
    engine: object,
    keys: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    racer: str,
) -> None:
    """FIX-06 / P10-10: the free-name loop alone is check-then-act; another process can create
    the chosen file (or its manifest) after the check. O_EXCL makes create() fail instead of
    writing into / over that file (the earlier 'equivalent mutant' claim was wrong)."""
    _pg, url = app_db
    out = tmp_path / "backups"
    now = datetime(2026, 12, 4, 10, tzinfo=UTC)
    target = out / "pqp-app-20261204T100000Z.dump.age"
    victim = target if racer == "dump" else target.with_name("pqp-app-20261204T100000Z.json")
    real_run = backup._run

    def racing_run(cmd: list[str], env: dict[str, str] | None = None, timeout: float = 3600) -> str:
        res = real_run(cmd, env, timeout)
        trigger = "pg_dump" if racer == "dump" else "age"
        if Path(cmd[0]).name == trigger and len(cmd) > 1 and not victim.exists():
            victim.write_bytes(b"FOREIGN")  # the concurrent writer wins the name
        return res

    monkeypatch.setattr(backup, "_run", racing_run)
    with pytest.raises(backup.BackupError):
        backup.create(url, out, keys[1], now)
    assert victim.read_bytes() == b"FOREIGN"  # never overwritten / appended to
    if racer == "dump":
        assert not target.with_name("pqp-app-20261204T100000Z.json").exists()  # no manifest
