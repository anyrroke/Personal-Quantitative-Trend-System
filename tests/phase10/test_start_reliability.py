"""P10-12 / WP10LR1-01 (2026-12-12): the REAL start / status / stop scripts on throw-away
$PQP_HOME deployments (own PostgreSQL cluster, Unix socket only - never pqp / pqp_test).
Faults are injected with PATH shims (pg_ctl / pg_isready) or invalid API configuration."""

from __future__ import annotations

import os
import shutil
import socket
import stat
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
pytestmark = pytest.mark.skipif(shutil.which("pg_ctl") is None, reason="needs PostgreSQL tools")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Deployment:
    def __init__(self, home: Path) -> None:
        self.home, self.port = home, free_port()
        self.shims = home.parent / "shims"
        self.extra: dict[str, str] = {}

    def env(self) -> dict[str, str]:
        path = os.environ["PATH"]
        if self.shims.exists():
            path = f"{self.shims}:{path}"
        return {**os.environ, "PQP_HOME": str(self.home), "PQP_PORT": str(self.port),
                "PATH": path, "PQP_API_READY_WAIT": "30", **self.extra}  # fmt: skip

    def run(self, script: str, timeout: float = 180) -> subprocess.CompletedProcess[str]:
        cmd = ["/bin/bash", str(SCRIPTS / script)]
        return subprocess.run(cmd, env=self.env(), capture_output=True, text=True,
                              timeout=timeout, check=False)  # fmt: skip

    def popen(self, script: str) -> subprocess.Popen[str]:
        cmd = ["/bin/bash", str(SCRIPTS / script)]
        pipe = subprocess.PIPE
        return subprocess.Popen(cmd, env=self.env(), stdout=pipe, stderr=pipe, text=True)

    @property
    def pid_file(self) -> Path:
        return self.home / "run" / "api.pid"

    def api_pid(self) -> int | None:
        if not self.pid_file.exists():
            return None
        return int(self.pid_file.read_text().split("\t", 1)[0])

    def pg_ctl(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["pg_ctl", "-D", str(self.home / "pg/data"), *args],
                              capture_output=True, text=True, check=False)  # fmt: skip

    def pg_running(self) -> bool:
        return self.pg_ctl("status").returncode == 0

    def servers(self) -> list[str]:
        """uvicorn processes serving THIS deployment's port."""
        out = subprocess.run(["ps", "-ax", "-o", "pid=,command="], capture_output=True,
                             text=True, check=True).stdout  # fmt: skip
        return [ln for ln in out.splitlines()
                if "pqp.runtime.server" in ln and f"--port {self.port}" in ln]  # fmt: skip

    def shim(self, name: str, body: str) -> None:
        self.shims.mkdir(exist_ok=True)
        real = shutil.which(name, path=os.environ["PATH"])
        f = self.shims / name
        f.write_text(f"#!/bin/bash\nREAL={real}\n{body}\n")
        f.chmod(f.stat().st_mode | stat.S_IXUSR)

    def lock_free(self) -> bool:
        return not (self.home / "run" / "ops.lock").exists()


@pytest.fixture
def dep(tmp_path: Path) -> Iterator[Deployment]:
    d = Deployment(tmp_path / "home")
    yield d
    if d.shims.exists():
        shutil.rmtree(d.shims)
    d.extra = {}
    d.run("pqp-stop.sh")
    if d.pg_running():
        d.pg_ctl("-m", "immediate", "stop")


def started(d: Deployment) -> int:
    r = d.run("pqp-start.sh")
    assert r.returncode == 0, r.stderr[-400:]
    pid = d.api_pid()
    assert pid is not None
    return pid


def test_second_start_never_starts_a_second_api(dep: Deployment) -> None:
    pid = started(dep)
    r = dep.run("pqp-start.sh")
    assert r.returncode == 0 and "already running" in r.stdout and "ready" in r.stdout
    assert dep.api_pid() == pid and len(dep.servers()) == 1
    assert dep.run("pqp-status.sh").returncode == 0 and dep.lock_free()


def test_database_stopped_under_a_running_api_is_restarted(dep: Deployment) -> None:
    pid = started(dep)
    assert dep.pg_ctl("-w", "-m", "fast", "stop").returncode == 0
    st = dep.run("pqp-status.sh")
    assert st.returncode == 4 and "DEGRADED" in st.stdout  # alive, but never "healthy"
    r = dep.run("pqp-start.sh")
    assert r.returncode == 0, r.stderr[-400:]
    assert "starting it" in r.stdout and dep.pg_running()
    assert dep.api_pid() == pid and len(dep.servers()) == 1  # same API, not a second one
    assert dep.run("pqp-status.sh").returncode == 0


def test_database_start_failure_is_reported_and_cleaned_up(dep: Deployment) -> None:
    started(dep)
    assert dep.run("pqp-stop.sh").returncode == 0
    fail_start = 'for a in "$@"; do [ "$a" = start ] && { echo injected >&2; exit 1; }; done\n'
    dep.shim("pg_ctl", fail_start + 'exec "$REAL" "$@"')
    r = dep.run("pqp-start.sh")
    assert r.returncode == 1 and "PostgreSQL did not start" in r.stderr
    assert dep.api_pid() is None and dep.servers() == [] and dep.lock_free()


def test_api_running_but_database_unrecoverable_is_not_success(dep: Deployment) -> None:
    started(dep)
    assert dep.pg_ctl("-w", "-m", "fast", "stop").returncode == 0
    dep.shim("pg_ctl", 'for a in "$@"; do [ "$a" = start ] && exit 1; done\nexec "$REAL" "$@"')
    r = dep.run("pqp-start.sh")
    assert r.returncode == 1 and "already running" not in r.stdout
    assert dep.lock_free() and len(dep.servers()) == 1  # the API was not killed to hide it


def test_api_start_failure_removes_its_pid_record_and_lock(dep: Deployment) -> None:
    dep.extra = {"PQP_API_REQUEST_TIMEOUT_SECONDS": "-1"}  # invalid -> API refuses to start
    r = dep.run("pqp-start.sh")
    assert r.returncode == 1 and "exited during start-up" in r.stderr
    assert not dep.pid_file.exists() and dep.lock_free() and dep.servers() == []


def test_database_not_ready_fails_without_starting_the_api(dep: Deployment) -> None:
    dep.extra = {"PQP_PG_READY_WAIT": "2"}
    dep.shim("pg_isready", "exit 2")
    r = dep.run("pqp-start.sh")
    assert r.returncode == 1 and "not ready" in r.stderr
    assert dep.api_pid() is None and dep.servers() == [] and dep.lock_free()


def test_existing_database_is_never_migrated_implicitly(dep: Deployment) -> None:
    prep = subprocess.run(
        ["/bin/bash", "-c", f'source "{SCRIPTS}/lib/pqp-common.sh"; pqp_dirs; '
         'initdb -D "$PQP_PG_DATA" -U "$PQP_PG_USER" -A trust -E UTF8 >/dev/null && '
         'pqp_pg_start && pqp_wait_pg_ready 30 && '
         'createdb -h "$PQP_PG_SOCK" -p "$PQP_PG_PORT" -U "$PQP_PG_USER" "$PQP_APP_DB"'],
        env=dep.env(), capture_output=True, text=True, check=False)  # fmt: skip
    assert prep.returncode == 0, prep.stderr
    r = dep.run("pqp-start.sh")
    assert r.returncode == 1 and "PQP_INIT=1" in r.stderr
    tables = subprocess.run(
        ["/bin/bash", "-c", f'source "{SCRIPTS}/lib/pqp-common.sh"; psql -h "$PQP_PG_SOCK" '
         '-p "$PQP_PG_PORT" -U "$PQP_PG_USER" -d "$PQP_APP_DB" -tAc '
         "\"SELECT count(*) FROM information_schema.schemata "
         "WHERE schema_name IN ('auth','app')\""],
        env=dep.env(), capture_output=True, text=True, check=True).stdout.strip()  # fmt: skip
    assert tables == "0" and dep.api_pid() is None


def lstart(pid: int) -> str:
    env = {**os.environ, "LC_ALL": "C"}
    out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
                         env=env, check=True)  # fmt: skip
    return out.stdout.strip()


def test_stale_and_foreign_pid_records_are_replaced_never_signalled(dep: Deployment) -> None:
    (dep.home / "run").mkdir(parents=True)
    foreign = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        start = lstart(foreign.pid)
        dep.pid_file.write_text(f"{foreign.pid}\t{start}\n")  # a live process, but not ours
        pid = started(dep)
        assert pid != foreign.pid and foreign.poll() is None  # untouched
        dep.run("pqp-stop.sh")
        assert foreign.poll() is None
        dep.pid_file.write_text("999999\tMon Jan  1 00:00:00 2001\n")  # dead process
        assert started(dep) != 999999
    finally:
        foreign.kill()


def test_concurrent_starts_produce_exactly_one_api(dep: Deployment) -> None:
    procs = [dep.popen("pqp-start.sh") for _ in range(2)]
    results = [(p.wait(timeout=240), *p.communicate()) for p in procs]
    assert all(rc == 0 for rc, _, _ in results), results
    assert len(dep.servers()) == 1 and dep.lock_free()
    assert sum("already running" in out for _, out, _ in results) == 1


def test_lock_held_by_a_live_owner_times_out_and_stale_lock_is_broken(dep: Deployment) -> None:
    lock = dep.home / "run" / "ops.lock"
    lock.mkdir(parents=True)
    owner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        start = lstart(owner.pid)
        (lock / "owner").write_text(f"{owner.pid}\t{start}\n")
        dep.extra = {"PQP_LOCK_WAIT": "1"}
        r = dep.run("pqp-start.sh")
        assert r.returncode == 1 and "still in progress" in r.stderr and lock.exists()
    finally:
        owner.kill()
        owner.wait()
    time.sleep(0.2)
    dep.extra = {}
    r = dep.run("pqp-start.sh")  # owner gone -> stale lock broken, start proceeds
    assert r.returncode == 0 and "stale lock" in r.stderr and dep.lock_free()
