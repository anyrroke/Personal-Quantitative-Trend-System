"""Throw-away PostgreSQL clusters for tests, migration checks and backup / restore drills.

A cluster is created with `initdb` in a private temporary directory, listens on NO TCP port
(Unix socket inside that directory only), uses a generated superuser and database name, and is
removed on `stop()`. It shares nothing with the production database `pqp` or the shared test
database `pqp_test`, and refuses those names.
"""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

FORBIDDEN_DATABASES = frozenset({"pqp", "pqp_test"})
PORT = 5432  # only names the socket file (.s.PGSQL.5432) inside the private directory


class EphemeralPgError(RuntimeError):
    pass


def binaries_available() -> bool:
    return all(shutil.which(b) for b in ("initdb", "pg_ctl", "psql", "pg_isready"))


def _run(args: list[str], timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    out = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    if out.returncode != 0:
        raise EphemeralPgError(f"{args[0]} failed ({out.returncode}): {out.stderr.strip()[-500:]}")
    return out


@dataclass
class EphemeralPostgres:
    """`with EphemeralPostgres() as pg: pg.url` - an isolated, disposable cluster."""

    database: str = field(default_factory=lambda: f"pqp_ephemeral_{secrets.token_hex(4)}")
    root: Path = field(default_factory=lambda: Path(tempfile.mkdtemp(prefix="pqp-pg-")))
    user: str = "pqp_ephemeral"
    _started: bool = False

    def __post_init__(self) -> None:
        if self.database in FORBIDDEN_DATABASES:
            raise EphemeralPgError(f"refusing database name {self.database!r}")
        os.chmod(self.root, 0o700)

    @property
    def data_dir(self) -> Path:
        return self.root / "data"

    @property
    def socket_dir(self) -> Path:
        return self.root / "sock"

    @property
    def url(self) -> str:
        return f"postgresql+psycopg://{self.user}@/{self.database}?host={self.socket_dir}"

    @property
    def libpq_args(self) -> list[str]:
        """Connection arguments for psql / pg_dump / pg_restore (socket, user, database)."""
        return ["-h", str(self.socket_dir), "-p", str(PORT), "-U", self.user, "-d", self.database]

    def start(self) -> EphemeralPostgres:
        if not binaries_available():
            raise EphemeralPgError("PostgreSQL server binaries (initdb, pg_ctl) not on PATH")
        self.socket_dir.mkdir(mode=0o700, exist_ok=True)
        if not self.data_dir.exists():
            _run(["initdb", "-D", str(self.data_dir), "-U", self.user, "-A", "trust",
                  "-E", "UTF8", "--no-instructions"], timeout=120)  # fmt: skip
        opts = f"-c listen_addresses='' -c unix_socket_directories='{self.socket_dir}' -p {PORT}"
        _run(["pg_ctl", "-D", str(self.data_dir), "-w", "-t", "60", "-o", opts,
              "-l", str(self.root / "server.log"), "start"], timeout=90)  # fmt: skip
        self._started = True
        exists = _run(["psql", *self.libpq_args[:-2], "-d", "postgres", "-tAc",
                       f"SELECT 1 FROM pg_database WHERE datname = '{self.database}'"])  # fmt: skip
        if exists.stdout.strip() != "1":
            _run(["psql", *self.libpq_args[:-2], "-d", "postgres", "-c",
                  f'CREATE DATABASE "{self.database}"'])  # fmt: skip
        return self

    def restart(self) -> None:
        """Stop and start the same cluster (data kept): a database restart."""
        _run(["pg_ctl", "-D", str(self.data_dir), "-w", "-t", "60", "-m", "fast", "stop"])
        self._started = False
        self.start()

    def psql(self, sql: str, database: str | None = None) -> str:
        args = [*self.libpq_args[:-2], "-d", database or self.database, "-v", "ON_ERROR_STOP=1"]
        return _run(["psql", *args, "-tAc", sql]).stdout

    def stop(self, remove: bool = True) -> None:
        if self._started:
            subprocess.run(["pg_ctl", "-D", str(self.data_dir), "-w", "-t", "60", "-m", "fast",
                            "stop"], capture_output=True, timeout=90, check=False)  # fmt: skip
            self._started = False
        if remove:
            shutil.rmtree(self.root, ignore_errors=True)

    def __enter__(self) -> EphemeralPostgres:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()
