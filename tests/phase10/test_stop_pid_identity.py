"""P10-FIX-01: the stop script signals a process ONLY while its pid, start time and command all
identify our server. Uses stand-in processes; never touches a real deployment."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
STOP = ROOT / "scripts" / "pqp-stop.sh"


def fake_server(ignore_term: bool = False) -> subprocess.Popen[bytes]:
    """A process whose command line contains `pqp.runtime.server` (like the real one)."""
    code = "import signal, time\n"
    if ignore_term:
        code += "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    code += "time.sleep(120)\n"
    p = subprocess.Popen([sys.executable, "-c", code, "pqp.runtime.server"])
    time.sleep(0.3)
    return p


def start_time(pid: int) -> str:
    out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True,
                         text=True, env={**os.environ, "LC_ALL": "C"}, check=True)  # fmt: skip
    return out.stdout.strip()


@pytest.fixture
def home(tmp_path: Path) -> Iterator[Path]:
    h = tmp_path / "h"
    (h / "run").mkdir(parents=True)
    yield h


def stop(home: Path, timeout: int = 2) -> subprocess.CompletedProcess[str]:
    env = {"HOME": str(home.parent), "PQP_HOME": str(home), "PATH": "/usr/bin:/bin:/usr/sbin",
           "PQP_STOP_TIMEOUT": str(timeout)}  # fmt: skip
    return subprocess.run(["/bin/bash", str(STOP)], env=env, capture_output=True, text=True,
                          timeout=60, check=False)  # fmt: skip


def write_pid(home: Path, pid: int, start: str) -> None:
    (home / "run" / "api.pid").write_text(f"{pid}\t{start}\n")


def alive(p: subprocess.Popen[bytes]) -> bool:
    return p.poll() is None


def test_stops_our_server_and_removes_the_pid_file(home: Path) -> None:
    srv = fake_server()
    write_pid(home, srv.pid, start_time(srv.pid))
    r = stop(home)
    srv.wait(timeout=10)
    assert r.returncode == 0 and "API stopped" in r.stdout
    assert not (home / "run" / "api.pid").exists()


def test_pid_reused_by_an_unrelated_program_is_never_signalled(home: Path) -> None:
    other = subprocess.Popen(["sleep", "60"])  # not our server
    try:
        write_pid(home, other.pid, start_time(other.pid))  # even with its REAL start time
        r = stop(home)
        assert alive(other) and "nothing signalled" in r.stdout
    finally:
        other.kill()


def test_forged_start_time_is_never_signalled_even_for_a_pqp_command(home: Path) -> None:
    """The original server exited and its PID now belongs to another (pqp-looking) process:
    the recorded start time no longer matches, so nothing is signalled."""
    srv = fake_server()
    try:
        write_pid(home, srv.pid, "Thu Jan  1 00:00:00 1970")
        r = stop(home)
        assert alive(srv) and "nothing signalled" in r.stdout
    finally:
        srv.kill()


def test_stale_pid_file_of_a_finished_process(home: Path) -> None:
    gone = subprocess.Popen(["true"])
    gone.wait()
    write_pid(home, gone.pid, "Thu Jan  1 00:00:00 1970")
    r = stop(home)
    assert r.returncode == 0 and "nothing signalled" in r.stdout
    assert not (home / "run" / "api.pid").exists()


def test_old_format_pid_file_is_not_trusted(home: Path) -> None:
    srv = fake_server()
    try:
        (home / "run" / "api.pid").write_text(f"{srv.pid}\n")  # no start time: cannot verify
        r = stop(home)
        assert alive(srv) and "nothing signalled" in r.stdout + r.stderr
    finally:
        srv.kill()


def test_a_server_ignoring_sigterm_is_killed_only_after_reverification(home: Path) -> None:
    srv = fake_server(ignore_term=True)
    write_pid(home, srv.pid, start_time(srv.pid))
    r = stop(home, timeout=1)
    srv.wait(timeout=15)
    assert srv.returncode == -signal.SIGKILL and "sending SIGKILL" in r.stderr
    assert not (home / "run" / "api.pid").exists()


def test_fast_exit_after_sigterm_is_handled(home: Path) -> None:
    srv = fake_server()
    write_pid(home, srv.pid, start_time(srv.pid))
    r = stop(home)
    assert r.returncode == 0 and srv.wait(timeout=10) == -signal.SIGTERM
