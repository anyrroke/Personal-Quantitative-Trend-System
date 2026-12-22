"""IB Gateway / TWS detection for the local runtime (Phase 3C-R3 A.2, 2026-12-13).

Read-only checks, in order, each answering one question - nothing is installed, started,
logged in or configured here:

  1. configuration guard: the API host must be this machine (localhost only); a port that by
     IBKR convention belongs to a LIVE session (4001 Gateway / 7496 TWS) is refused unless
     PQP_IBKR_ALLOW_LIVE=1 (live-account connection needs separate authorisation);
  2. installed?   IB Gateway / TWS application bundles or the ~/Jts install tree;
  3. running?     an IB Gateway / TWS process in the process table;
  4. port open?   a TCP connect to host:port (no API message is sent);
  then the IBKR adapter's own read-only handshake (ib_async connect(readonly=True)) decides
  API_CONNECTED and maps session / permission / subscription errors.

The paper / live environment is reported "BY_PORT_CONVENTION" (4002 / 7497 paper, 4001 /
7496 live) until an API handshake confirms it. No account number, user name or password is
read, stored or shown."""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

OFFICIAL_DOWNLOAD = "https://www.interactivebrokers.com/en/trading/ibgateway-stable.php"
PAPER_PORTS = {4002: "IB Gateway paper", 7497: "TWS paper"}
LIVE_PORTS = {4001: "IB Gateway live", 7496: "TWS live"}

NOT_INSTALLED = "IB_GATEWAY_NOT_INSTALLED"
NOT_RUNNING = "IB_GATEWAY_NOT_RUNNING"
PORT_UNAVAILABLE = "IB_GATEWAY_PORT_UNAVAILABLE"
REACHABLE = "IB_GATEWAY_REACHABLE"  # port answers; the API handshake decides the rest
CONFIG_REFUSED = "IBKR_CONFIG_REFUSED"
LIVE_NOT_AUTHORISED = "IBKR_LIVE_NOT_AUTHORISED"
# set later from the adapter's handshake / first requests (see ibkr_state_for_error)
API_CONNECTED = "API_CONNECTED"
SESSION_EXPIRED = "IB_GATEWAY_SESSION_EXPIRED"
PERMISSION_BLOCKED = "IBKR_PERMISSION_BLOCKED"
SUBSCRIPTION_REQUIRED = "MARKET_DATA_SUBSCRIPTION_REQUIRED"

GUIDE = {
    NOT_INSTALLED: f"IB Gateway is not installed. Official download: {OFFICIAL_DOWNLOAD} "
                   "(see ibgateway-download-install-guide.md; installation needs your approval).",
    NOT_RUNNING: "IB Gateway is installed but not running: start it, log in to the PAPER "
                 "account, and enable the API (Read-Only, localhost only).",
    PORT_UNAVAILABLE: "IB Gateway runs but the configured API port does not answer: check "
                      "Configure > Settings > API > Socket port (paper Gateway default 4002) "
                      "and PQP's IB_PORT setting (.env).",
    REACHABLE: "The API port answers; PQP connects read-only and reports the result.",
    CONFIG_REFUSED: "IB_HOST must be this machine (127.0.0.1 / localhost / ::1).",
    LIVE_NOT_AUTHORISED: "The configured port belongs to a LIVE session by IBKR convention; "
                         "PQP connects to paper sessions only unless PQP_IBKR_ALLOW_LIVE=1.",
}  # fmt: skip


@dataclass
class GatewayProbe:
    state: str
    host: str
    port: int
    client_id: int
    installed: bool = False
    install_paths: list[str] = field(default_factory=list)
    version: str | None = None
    process: str | None = None  # "IB Gateway" / "TWS" / None
    port_open: bool | None = None  # None = not checked
    environment: str = "UNKNOWN"  # PAPER_BY_PORT_CONVENTION / LIVE_BY_PORT_CONVENTION
    read_only: str = "NOT_VERIFIED"  # the client always connects readonly=True; the gateway's
    # own "Read-Only API" setting can only be confirmed by a refused write, which PQP never sends
    detail: str = ""
    guide: str = ""
    official_download: str = OFFICIAL_DOWNLOAD

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def is_loopback(host: str) -> bool:
    if host.strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip()).is_loopback
    except ValueError:
        return False


def environment_by_port(port: int) -> str:
    if port in PAPER_PORTS:
        return "PAPER_BY_PORT_CONVENTION"
    if port in LIVE_PORTS:
        return "LIVE_BY_PORT_CONVENTION"
    return "UNKNOWN"


def find_installs(home: Path | None = None,
                  roots: Sequence[Path] = (Path("/Applications"),)) -> list[Path]:  # fmt: skip
    home = home or Path.home()
    found: list[Path] = []
    for root in (*roots, home / "Applications"):
        if root.is_dir():
            found += sorted(p for p in root.iterdir()
                            if re.match(r"(IB Gateway|Trader Workstation)", p.name))  # fmt: skip
    jts = home / "Jts"
    for kind in ("ibgateway", "tws"):
        if (jts / kind).is_dir():
            found += sorted(p for p in (jts / kind).iterdir() if p.name.isdigit())
    return found


def version_of(paths: Sequence[Path]) -> str | None:
    """Build directory names like ~/Jts/ibgateway/1050 -> '10.50'; app names kept as given."""
    for p in paths:
        if p.name.isdigit() and len(p.name) >= 3:
            return f"{p.name[:-2]}.{p.name[-2:]}"
    for p in paths:
        m = re.search(r"(\d+\.\d+)", p.name)
        if m:
            return m.group(1)
    return None


# structural paths only: the app bundle or the ~/Jts/<product>/<build>/ install tree (a command
# line that merely mentions a class or product name - e.g. a shell editing this file - is not
# a running gateway)
_GATEWAY = re.compile(r"IB Gateway[^/]*\.app/Contents/|/Jts/ibgateway/\d+/")
_TWS = re.compile(r"Trader Workstation[^/]*\.app/Contents/|/Jts/tws/\d+/")


def running_process(ps_lines: Sequence[str]) -> str | None:
    """Only the applications themselves count: their bundle / install path or Java main class
    (a mere mention of "ibgateway" - e.g. this project's own scripts - is not a gateway)."""
    if any(_GATEWAY.search(line) for line in ps_lines):
        return "IB Gateway"
    if any(_TWS.search(line) for line in ps_lines):
        return "TWS"
    return None


def ps_lines() -> list[str]:
    out = subprocess.run(["ps", "-axo", "command"], capture_output=True, text=True, timeout=10,
                         check=False)  # fmt: skip
    return out.stdout.splitlines()


def port_open(host: str, port: int, timeout_s: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return True
    except OSError:
        return False


def diagnose(host: str, port: int, client_id: int, env: Mapping[str, str] | None = None, *,
             installs: Callable[[], Sequence[Path]] = find_installs,
             processes: Callable[[], Sequence[str]] = ps_lines,
             port_check: Callable[[str, int], bool] = port_open) -> GatewayProbe:  # fmt: skip
    env = env if env is not None else os.environ
    probe = GatewayProbe(state="", host=host, port=port, client_id=client_id,
                         environment=environment_by_port(port))  # fmt: skip

    def done(state: str, detail: str) -> GatewayProbe:
        probe.state, probe.detail, probe.guide = state, detail, GUIDE.get(state, "")
        return probe

    if not is_loopback(host):
        return done(CONFIG_REFUSED, f"host {host!r} is not this machine")
    if port in LIVE_PORTS and env.get("PQP_IBKR_ALLOW_LIVE") != "1":
        return done(LIVE_NOT_AUTHORISED, f"port {port} = {LIVE_PORTS[port]} by convention")
    paths = list(installs())
    probe.installed, probe.install_paths = bool(paths), [str(p) for p in paths]
    probe.version = version_of(paths)
    probe.process = running_process(list(processes()))
    if probe.process is None:
        if not paths:
            return done(NOT_INSTALLED, "no IB Gateway / TWS installation found")
        return done(NOT_RUNNING, "installed, no IB Gateway / TWS process")
    probe.port_open = port_check(host, port)
    if not probe.port_open:
        return done(PORT_UNAVAILABLE, f"{probe.process} runs; {host}:{port} does not answer")
    return done(REACHABLE, f"{probe.process} answers on {host}:{port}")


NOT_CONNECTED_YET = "IBKR_NOT_CONNECTED_YET"
PACING_LIMITED = "IBKR_PACING_LIMITED"
CLIENT_ID_IN_USE = "IBKR_CLIENT_ID_IN_USE"
API_DISCONNECTED = "IBKR_API_DISCONNECTED"


def api_state(tracker: Any) -> str:
    """The IBKR API state from the adapter's HealthTracker (outcomes of real calls only)."""
    state = getattr(tracker, "state", None)
    error = (getattr(tracker, "last_error", None) or "").lower()
    value = getattr(state, "value", state)
    if value is None:
        return NOT_CONNECTED_YET
    if value == "OK":
        return API_CONNECTED
    if "authenticationerror" in error or value == "MISSING_CREDENTIALS":
        return SESSION_EXPIRED
    if value == "NO_PERMISSION":
        return (SUBSCRIPTION_REQUIRED if "tws 354" in error or "subscri" in error
                else PERMISSION_BLOCKED)  # fmt: skip
    if value == "RATE_LIMITED":
        return PACING_LIMITED
    if "326" in error or "already in use" in error:
        return CLIENT_ID_IN_USE
    return API_DISCONNECTED
