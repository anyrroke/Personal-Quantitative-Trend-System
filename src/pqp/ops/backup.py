"""Encrypted backup / verified restore of the ISOLATED local application database (WP10-5).

    python -m pqp.ops.backup create  --out DIR --recipients FILE         (age public key file)
    python -m pqp.ops.backup verify  --backup FILE.dump.age --identity KEYFILE
    python -m pqp.ops.backup restore --backup FILE.dump.age --identity KEYFILE --target-url-env VAR
    python -m pqp.ops.backup prune   --out DIR --keep N [--yes]          (dry run by default)

Design:
* `pg_dump -Fc` (custom format) of the application database -> SHA-256 of the plaintext ->
  encrypted with `age` to the given RECIPIENTS (public keys). The private identity is never
  needed to create a backup and must be stored apart from the backups.
* every backup has a JSON manifest: UTC time, PostgreSQL version, app schema revision, sizes,
  SHA-256 of plaintext and ciphertext, row counts per table. Files are created exclusively
  (an existing backup is never overwritten).
* verify = decrypt to a private temp dir, SHA-256 must match, `pg_restore --list` must parse.
* restore = verify first, then only into an EMPTY database (refuses pqp / pqp_test and any
  database that already has the app schemas), then row counts and schema revision are checked.
* failures are recorded in DIR/status/last_failure.json (and logged); success in last_success.json.
Passwords travel only via the PGPASSWORD environment of the child process; URLs are never
printed or logged. This tool is NOT used on the production database.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import make_url

from pqp.ops.appdb import (
    EXPECTED_ENV,
    AppDbError,
    app_engine,
    current_revision,
    validate_app_url,
)

log = logging.getLogger(__name__)
TABLES = ("auth.users", "auth.session_families", "auth.tokens", "auth.events", "app.reports",
          "app.jobs", "app.backtest_runs", "app.schema_version")  # fmt: skip
NAME_RE = re.compile(r"^pqp-app-\d{8}T\d{6}Z(-\d+)?\.dump\.age$")
FORMAT_VERSION = 1


class BackupError(RuntimeError):
    pass


@dataclass(frozen=True)
class Conn:
    args: list[str]
    env: dict[str, str]


def _conn(url: str) -> Conn:
    """libpq arguments for pg_dump / pg_restore; the password only in the child environment."""
    validate_app_url(url)
    u = make_url(url)
    host = str(u.query.get("host") or u.host or "localhost")
    args = ["-h", host, "-U", u.username or "postgres", "-d", u.database or ""]
    if u.port:
        args += ["-p", str(u.port)]
    env = {**os.environ}
    if u.password:
        env["PGPASSWORD"] = str(u.password)
    return Conn(args, env)


def _run(cmd: list[str], env: dict[str, str] | None = None, timeout: float = 3600) -> str:
    out = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout, check=False)
    if out.returncode != 0:  # stderr of pg tools / age contains no password
        raise BackupError(f"{Path(cmd[0]).name} failed: {out.stderr.strip()[-400:]}")
    return out.stdout


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _counts(url: str) -> dict[str, int]:
    engine = app_engine(url)
    try:
        with engine.connect() as c:
            return {
                t: int(c.execute(text(f"SELECT count(*) FROM {t}")).scalar() or 0) for t in TABLES
            }
    finally:
        engine.dispose()


def _record(out_dir: Path, name: str, payload: dict[str, object]) -> None:
    status = out_dir / "status"
    status.mkdir(mode=0o700, exist_ok=True)
    path = status / name
    path.write_text(json.dumps(payload, indent=2, sort_keys=True))
    os.chmod(path, 0o600)


def _private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def create(
    url: str,
    out_dir: Path,
    recipients: Path,
    now: datetime | None = None,
    expected_database: str | None = None,
) -> Path:
    """Encrypted, checksummed backup; returns the .dump.age path (never overwrites)."""
    out_dir = _private_dir(out_dir)
    try:
        if not recipients.is_file():
            raise BackupError("recipients file (age public keys) not found")
        engine = app_engine(url, expected_database=expected_database)
        try:
            revision = current_revision(engine)
            with engine.connect() as c:
                server = str(c.execute(text("SHOW server_version")).scalar())
        finally:
            engine.dispose()
        if revision is None:
            raise BackupError("application database has no app schema (nothing to back up)")
        counts = _counts(url)
        stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
        target = out_dir / f"pqp-app-{stamp}.dump.age"
        n = 1
        while target.exists() or _manifest_path(target).exists():
            target = out_dir / f"pqp-app-{stamp}-{n}.dump.age"
            n += 1
        conn = _conn(url)
        with tempfile.TemporaryDirectory(prefix="pqp-backup-") as tmp:
            os.chmod(tmp, 0o700)
            plain = Path(tmp) / "app.dump"
            _run(["pg_dump", "-Fc", "--no-owner", "--no-privileges", "-f", str(plain), *conn.args],
                 conn.env)  # fmt: skip
            plain_sha = _sha256(plain)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # never overwrite
            os.close(fd)
            try:
                _run(["age", "-R", str(recipients), "-o", str(target), str(plain)])
            except BackupError:
                target.unlink(missing_ok=True)  # no empty / partial backup is left behind
                raise
            os.chmod(target, 0o600)
            manifest = {
                "format_version": FORMAT_VERSION,
                "created_at": (now or datetime.now(UTC)).isoformat(),
                "postgres_server_version": server,
                "pg_dump_version": _run(["pg_dump", "--version"]).strip(),
                "app_schema_revision": revision,
                "plaintext_sha256": plain_sha,
                "plaintext_bytes": plain.stat().st_size,
                "ciphertext_sha256": _sha256(target),
                "ciphertext_bytes": target.stat().st_size,
                "encryption": "age (X25519 recipients)",
                "row_counts": counts,
            }
        mpath = _manifest_path(target)
        fd = os.open(mpath, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(manifest, f, indent=2, sort_keys=True)
        _record(out_dir, "last_success.json", {"backup": target.name, "at": manifest["created_at"]})
        return target
    except (BackupError, AppDbError, OSError, subprocess.SubprocessError) as exc:
        _record(out_dir, "last_failure.json",
                {"at": datetime.now(UTC).isoformat(), "error": str(exc)[:500]})  # fmt: skip
        log.error("backup failed: %s", exc)
        raise BackupError(str(exc)) from exc


def _manifest_path(backup: Path) -> Path:
    return backup.with_name(backup.name.removesuffix(".dump.age") + ".json")


def manifest_for(backup: Path) -> dict[str, object]:
    mpath = _manifest_path(backup)
    if not mpath.is_file():
        raise BackupError("manifest not found next to the backup")
    data: dict[str, object] = json.loads(mpath.read_text())
    return data


def _decrypt(backup: Path, identity: Path, tmp: Path) -> Path:
    if not identity.is_file():
        raise BackupError("identity (age private key) file not found")
    m = manifest_for(backup)
    if _sha256(backup) != m["ciphertext_sha256"]:
        raise BackupError("ciphertext SHA-256 does not match the manifest (corrupted or altered)")
    plain = tmp / "app.dump"
    _run(["age", "-d", "-i", str(identity), "-o", str(plain), str(backup)])
    if _sha256(plain) != m["plaintext_sha256"]:
        raise BackupError("plaintext SHA-256 does not match the manifest")
    return plain


def verify(backup: Path, identity: Path) -> dict[str, object]:
    """Decrypt, check both checksums and that pg_restore can read the archive."""
    with tempfile.TemporaryDirectory(prefix="pqp-verify-") as tmp:
        os.chmod(tmp, 0o700)
        plain = _decrypt(backup, identity, Path(tmp))
        listing = _run(["pg_restore", "--list", str(plain)])
    m = manifest_for(backup)
    return {"backup": backup.name, "checksums": "OK", "archive_entries": listing.count("\n"),
            "app_schema_revision": m["app_schema_revision"]}  # fmt: skip


# P10-FIX-03: what a freshly created PostgreSQL 16 database may contain. Anything else is a
# user object and makes the target "not empty".
SYSTEM_SCHEMAS = ("pg_catalog", "information_schema", "pg_toast")
_NOT_SYSTEM = (
    "n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')"
    " AND n.nspname NOT LIKE 'pg\\_temp\\_%' AND n.nspname NOT LIKE 'pg\\_toast\\_temp\\_%'"
)
USER_OBJECT_QUERIES: tuple[tuple[str, str], ...] = (
    (
        "schema",
        f"SELECT n.nspname FROM pg_namespace n WHERE {_NOT_SYSTEM} AND n.nspname <> 'public'",
    ),
    (
        "relation",  # tables, views, materialized views, sequences, indexes, foreign tables ...
        f"SELECT n.nspname || '.' || c.relname || ' (' || c.relkind::text || ')' FROM pg_class c"
        f" JOIN pg_namespace n ON n.oid = c.relnamespace WHERE {_NOT_SYSTEM}",
    ),
    (
        "function",
        f"SELECT n.nspname || '.' || p.proname FROM pg_proc p"
        f" JOIN pg_namespace n ON n.oid = p.pronamespace WHERE {_NOT_SYSTEM}",
    ),
    (
        "type",  # user-defined types (not the implicit row / array types of relations)
        f"SELECT n.nspname || '.' || t.typname FROM pg_type t"
        f" JOIN pg_namespace n ON n.oid = t.typnamespace WHERE {_NOT_SYSTEM}"
        " AND t.typrelid = 0 AND t.typelem = 0",
    ),
    ("extension", "SELECT extname FROM pg_extension WHERE extname <> 'plpgsql'"),
)


def user_objects(url: str) -> list[str]:
    """Every user object in the database (empty list = a truly empty database)."""
    engine = app_engine(url)
    found: list[str] = []
    try:
        with engine.connect() as c:
            for kind, sql in USER_OBJECT_QUERIES:
                found += [f"{kind} {r[0]}" for r in c.execute(text(sql))]
    finally:
        engine.dispose()
    return found


def restore(
    backup: Path, identity: Path, target_url: str, running_database: str | None = None
) -> dict[str, object]:
    """Verify, then restore into a TRULY EMPTY database and check revision + row counts.
    The target must follow the application database naming rule and must not be the running
    application database; nothing in the target is dropped or overwritten."""
    validate_app_url(target_url)
    if running_database and make_url(target_url).database == running_database:
        raise BackupError("restore target is the running application database: refused")
    existing = user_objects(target_url)
    if existing:
        shown = ", ".join(existing[:5]) + (" ..." if len(existing) > 5 else "")
        raise BackupError(f"restore target is not empty ({len(existing)} user objects: {shown})")
    m = manifest_for(backup)
    conn = _conn(target_url)
    with tempfile.TemporaryDirectory(prefix="pqp-restore-") as tmp:
        os.chmod(tmp, 0o700)
        plain = _decrypt(backup, identity, Path(tmp))
        _run(["pg_restore", "--no-owner", "--no-privileges", "--exit-on-error",
              "--single-transaction", *conn.args, str(plain)], conn.env)  # fmt: skip
    after = _counts(target_url)
    expected = {str(k): int(v) for k, v in dict(m["row_counts"]).items()}  # type: ignore[call-overload]
    engine = app_engine(target_url)
    try:
        revision = current_revision(engine)
    finally:
        engine.dispose()
    problems = [f"{t}: expected {expected[t]}, restored {after.get(t)}"
                for t in expected if after.get(t) != expected[t]]  # fmt: skip
    if revision != m["app_schema_revision"]:
        problems.append(f"schema revision {revision} != {m['app_schema_revision']}")
    if problems:
        raise BackupError("post-restore integrity check failed: " + "; ".join(problems))
    return {"backup": backup.name, "restored_rows": after, "app_schema_revision": revision,
            "integrity": "OK"}  # fmt: skip


def prune(out_dir: Path, keep: int, yes: bool = False) -> list[str]:
    """Retention: list (dry run) or remove backups beyond the newest `keep` (only files this
    tool created, matched by name, each with its manifest)."""
    if keep < 1:
        raise BackupError("keep must be >= 1")
    complete: list[tuple[str, str, Path]] = []
    for p in out_dir.glob("pqp-app-*.dump.age"):
        if not NAME_RE.match(p.name) or not _manifest_path(p).is_file():
            continue  # only complete backups (with a manifest) count; others are never touched
        created = str(json.loads(_manifest_path(p).read_text()).get("created_at", ""))
        complete.append((created, p.name, p))
    backups = [p for _, _, p in sorted(complete, reverse=True)]  # newest first, by manifest time
    victims = backups[keep:]
    if yes:
        for p in victims:
            p.unlink()
            _manifest_path(p).unlink(missing_ok=True)
    return [p.name for p in victims]


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m pqp.ops.backup")
    ap.add_argument("command", choices=("create", "verify", "restore", "prune"))
    ap.add_argument("--out", type=Path)
    ap.add_argument("--recipients", type=Path)
    ap.add_argument("--backup", type=Path)
    ap.add_argument("--identity", type=Path)
    ap.add_argument("--url-env", default="PQP_API_APP_DATABASE_URL")
    ap.add_argument("--target-url-env")
    ap.add_argument("--keep", type=int, default=14)
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args(argv)
    if not all(shutil.which(b) for b in ("pg_dump", "pg_restore", "age")):
        print("pg_dump, pg_restore and age must be installed", file=sys.stderr)
        return 2
    try:
        if a.command == "create":
            url = os.environ.get(a.url_env)
            if not url or a.out is None or a.recipients is None:
                print(f"needs {a.url_env}, --out and --recipients", file=sys.stderr)
                return 2
            expected = os.environ.get(EXPECTED_ENV)
            if not expected:
                print(f"needs {EXPECTED_ENV} (expected application database)", file=sys.stderr)
                return 2
            print(f"backup written: {create(url, a.out, a.recipients, None, expected).name}")
        elif a.command == "verify":
            print(json.dumps(verify(a.backup, a.identity), indent=2))
        elif a.command == "restore":
            url = os.environ.get(a.target_url_env or "")
            if not url:
                print(
                    "needs --target-url-env naming a variable with the EMPTY target",
                    file=sys.stderr,
                )
                return 2
            running = os.environ.get(EXPECTED_ENV)
            print(json.dumps(restore(a.backup, a.identity, url, running), indent=2))
        else:
            if a.out is None:
                print("needs --out", file=sys.stderr)
                return 2
            names = prune(a.out, a.keep, a.yes)
            print(
                ("removed: " if a.yes else "would remove (dry run): ") + ", ".join(names or ["-"])
            )
    except (BackupError, AppDbError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
