"""Phase 10-L local acceptance run (WP10-7). Drives the REAL local deployment through the
operation scripts and HTTP / WebSocket, and prints one evidence line per check.

    PQP_HOME=<scratch dir> PQP_PORT=8765 uv run python scripts/acceptance/local_acceptance.py

Uses ONLY the local application database cluster under $PQP_HOME (never pqp / pqp_test), no
external API, no data source (research endpoints must say INSUFFICIENT_DATA). The test user's
password is generated per run and never printed. Exit code 0 = every check passed.
"""

from __future__ import annotations

import asyncio
import json
import os
import platform
import secrets
import stat
import subprocess
import sys
import time
from pathlib import Path

import httpx
import websockets

REPO = Path(__file__).resolve().parents[2]
HOME = Path(os.environ["PQP_HOME"])
PORT = int(os.environ.get("PQP_PORT", "8765"))
BASE = f"http://127.0.0.1:{PORT}"
API = f"{BASE}/api/v1"
CSRF = {"X-Requested-With": "pqp-web"}
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
RESULTS: list[tuple[str, bool, str]] = []
PASSWORD = secrets.token_urlsafe(18)  # never printed


APP_DB = os.environ.get("PQP_APP_DB", "pqp_local_app")


def api_pid() -> int:
    """PID from the FIX-01 record "PID<TAB>START" (the start time guards against PID reuse)."""
    return int((HOME / "run/api.pid").read_text().split("\t", 1)[0])


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{(' - ' + detail) if detail else ''}", flush=True)
    return ok


def sh(script: str, *args: str, timeout: float = 240) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PQP_HOME": str(HOME), "PQP_PORT": str(PORT)}
    return subprocess.run(
        ["/bin/bash", str(REPO / "scripts" / script), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def app_db_url() -> str:
    out = subprocess.run(
        ["/bin/bash", "-c", f'source "{REPO}/scripts/lib/pqp-common.sh"; pqp_app_db_url'],
        env={**os.environ, "PQP_HOME": str(HOME)},
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


class Session:
    """A browser-like cookie holder: Chrome sends Secure cookies to 127.0.0.1 (secure context);
    httpx does not over plain http, so cookies are forwarded explicitly."""

    def __init__(self) -> None:
        self.cookies: dict[str, str] = {}
        self.client = httpx.Client(timeout=20)

    def _absorb(self, r: httpx.Response) -> None:
        for h in r.headers.get_list("set-cookie"):
            name, _, rest = h.partition("=")
            value = rest.split(";", 1)[0]
            if value in ('""', ""):
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = value

    def req(self, method: str, path: str, **kw: object) -> httpx.Response:
        hdrs = dict(kw.pop("headers", {}) or {})  # type: ignore[call-overload]
        if self.cookies:
            hdrs["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        r = self.client.request(method, API + path, headers=hdrs, **kw)  # type: ignore[arg-type]
        self._absorb(r)
        return r


def create_user(url: str) -> None:
    """Provision the acceptance user directly in the application database (the CLI asks for
    the password via getpass, which a non-interactive run cannot answer)."""
    from pqp.auth.models import Permission
    from pqp.auth.passwords import PasswordService
    from pqp.auth.ratelimit import SlidingWindowRateLimiter
    from pqp.auth.service import AuthService, add_user_with_hash
    from pqp.ops.appdb import app_engine
    from pqp.persistence.auth_store import PgAuthEventLog, PgSessionRepository, PgUserRepository

    e = app_engine(url)
    auth = AuthService(
        PgUserRepository(e),
        PgSessionRepository(e),
        PgAuthEventLog(e),
        PasswordService(),
        SlidingWindowRateLimiter(5),
    )
    if auth.users.get_by_username("acceptance") is None:
        add_user_with_hash(
            auth, "acceptance", PasswordService().hash(PASSWORD), frozenset(Permission)
        )
    e.dispose()


def wait_ready(seconds: float = 30) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        try:
            if httpx.get(f"{API}/health/ready", timeout=2).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    return False


def main() -> int:
    check(
        "platform",
        True,
        f"{platform.system()} {platform.machine()} python {platform.python_version()}",
    )
    sh("pqp-stop.sh")
    # 1) one-command start from the stopped state (fresh PQP_HOME = first installation)
    r = sh("pqp-start.sh")
    check(
        "start from stopped state",
        r.returncode == 0 and "running" in r.stdout,
        r.stdout.strip().splitlines()[-1] if r.stdout else r.stderr[-200:],
    )
    check("second start does not duplicate", "already running" in sh("pqp-start.sh").stdout)
    check("status reports running", sh("pqp-status.sh").returncode == 0)
    check("health: live + ready + UI + database", sh("pqp-health.sh").returncode == 0)

    # 2) database initialisation + a user (programmatic; the CLI asks via getpass)
    env = {
        **os.environ,
        "PQP_API_APP_DATABASE_URL": app_db_url(),
        "PQP_API_APP_DATABASE_NAME": APP_DB,
    }  # FIX-02: the expected database is required
    st = subprocess.run(
        [sys.executable, "-m", "pqp.ops.appdb", "status"], env=env, capture_output=True, text=True
    )
    check("application database initialised (app_0001)", "revision: app_0001" in st.stdout)
    try:
        create_user(env["PQP_API_APP_DATABASE_URL"])
        made, why = True, ""
    except Exception as exc:  # reported as a failed check, never with the password
        made, why = False, type(exc).__name__
    check("user created in the application database", made, why)

    # 3) login / refresh / logout
    s = Session()
    check(
        "unauthenticated research call refused", s.req("GET", "/market/overview").status_code == 401
    )
    check(
        "login without CSRF header refused",
        s.req(
            "POST", "/auth/login", json={"username": "acceptance", "password": PASSWORD}
        ).status_code
        == 403,
    )
    check(
        "wrong password refused",
        s.req(
            "POST",
            "/auth/login",
            headers=CSRF,
            json={"username": "acceptance", "password": "wrong-password-x"},
        ).status_code
        == 401,
    )
    lr = s.req(
        "POST", "/auth/login", headers=CSRF, json={"username": "acceptance", "password": PASSWORD}
    )
    cookie_attrs = " | ".join(h.split(";", 1)[1].strip() for h in lr.headers.get_list("set-cookie"))
    check("login", lr.status_code == 200 and "token" not in lr.text.lower(), cookie_attrs)
    check(
        "cookies HttpOnly + Secure + SameSite=Strict",
        all(x in cookie_attrs for x in ("HttpOnly", "Secure", "SameSite=strict")),
    )
    old_refresh = s.cookies.get("pqp_refresh", "")
    check(
        "session refresh rotates the refresh token",
        s.req("POST", "/auth/refresh", headers=CSRF).status_code == 200
        and s.cookies.get("pqp_refresh") != old_refresh,
    )

    # 4) browser: the built UI loads and renders under the strict CSP (headless Chrome)
    ui = httpx.get(f"{BASE}/", timeout=10)
    assets = [a for a in ui.text.split('"') if a.startswith("/assets/")]
    check(
        "UI index + assets served same-origin",
        ui.status_code == 200
        and bool(assets)
        and all(httpx.get(BASE + a).status_code == 200 for a in assets),
        f"{len(assets)} assets",
    )
    if Path(CHROME).exists():
        for route in ("", "#/market", "#/watchlist", "#/portfolio", "#/intelligence"):
            dom = subprocess.run(
                [
                    CHROME,
                    "--headless=new",
                    "--disable-gpu",
                    "--no-first-run",
                    "--virtual-time-budget=6000",
                    "--dump-dom",
                    f"{BASE}/{route}",
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
            rendered = '<div id="root"></div>' not in dom.stdout and len(dom.stdout) > 600
            check(
                f"headless Chrome renders {route or '/'}",
                dom.returncode == 0 and rendered,
                f"{len(dom.stdout)} bytes DOM",
            )
    else:
        check("headless Chrome", False, "Chrome not installed - browser check NOT performed")

    # 5) REST completeness without a data source
    gets = [
        "/health",
        "/health/live",
        "/health/ready",
        "/auth/me",
        "/market/overview",
        "/watchlists",
        "/instruments/1",
        "/instruments/1/bars",
        "/instruments/1/intelligence",
        "/instruments/1/valuation",
        "/portfolio",
        "/portfolio/risk",
        "/intelligence/feed",
        "/reports",
        "/jobs",
        "/system/status",
    ]
    bad = []
    for path in gets:
        rr = s.req("GET", path)
        if rr.status_code != 200:
            bad.append(f"{path}:{rr.status_code}")
    check("all GET endpoints answer 200", not bad, ", ".join(bad) or f"{len(gets)} endpoints")
    research = [
        "/market/overview",
        "/instruments/1",
        "/instruments/1/valuation",
        "/portfolio",
        "/intelligence/feed",
    ]
    honest = [
        p
        for p in research
        if s.req("GET", p).json()["meta"]["status"] == "INSUFFICIENT_DATA"
        and "NO_DATA_SOURCE_CONFIGURED" in s.req("GET", p).json()["meta"]["flags"]
    ]
    check(
        "no data source -> INSUFFICIENT_DATA + NO_DATA_SOURCE_CONFIGURED (no synthetic data)",
        len(honest) == len(research),
        f"{len(honest)}/{len(research)}",
    )
    val = s.req("GET", "/instruments/1/valuation").json()
    check(
        "valuation without data: INSUFFICIENT_DATA, no value",
        val["meta"]["status"] == "INSUFFICIENT_DATA" and val["data"] is None,
    )
    rep = s.req("POST", "/reports", headers=CSRF, json={"kind": "risk", "subject": "portfolio"})
    check("report created and persisted", rep.status_code == 200, rep.json()["meta"]["status"])
    rid = rep.json()["data"]["id"]

    # 6) WebSocket
    async def ws_check() -> tuple[bool, bool]:
        hdr = {"Cookie": f"pqp_access={s.cookies['pqp_access']}", "Origin": BASE}
        async with websockets.connect(
            f"ws://127.0.0.1:{PORT}/api/v1/ws", additional_headers=hdr
        ) as w:
            await w.send(json.dumps({"op": "ping"}))
            pong = json.loads(await asyncio.wait_for(w.recv(), 5))["type"] == "pong"
        try:
            async with websockets.connect(
                f"ws://127.0.0.1:{PORT}/api/v1/ws", additional_headers={"Origin": BASE}
            ) as w2:
                await asyncio.wait_for(w2.recv(), 5)
            refused = False
        except websockets.ConnectionClosed as e:
            refused = e.rcvd is not None and e.rcvd.code == 4401
        return pong, refused

    pong, refused = asyncio.run(ws_check())
    check("WebSocket connect + ping/pong", pong)
    check("WebSocket without login closed 4401", refused)

    # 7) background job with a controlled failure (no watchlist configured)
    job = s.req(
        "POST", "/jobs/watchlist-analysis", headers=CSRF, json={"watchlist_id": "core"}
    ).json()
    check(
        "job runs; its result is not reported as OK without data",
        job["data"]["state"] in ("SUCCEEDED", "FAILED") and job["meta"]["status"] != "OK",
        f"state={job['data']['state']} status={job['meta']['status']}",
    )

    # 8) database restart while running
    pg = subprocess.run(
        [
            "pg_ctl",
            "-D",
            str(HOME / "pg/data"),
            "-w",
            "-t",
            "60",
            "-m",
            "fast",
            "-l",
            str(HOME / "logs/postgres.log"),
            "restart",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=120,
    )
    check("database restart", pg.returncode == 0)
    check("readiness recovers after database restart", wait_ready())
    check(
        "session + report survive database restart",
        s.req("GET", f"/reports/{rid}").status_code == 200,
    )

    # 9) backend restart: authentication is persistent
    check("backend restart (pqp-restart.sh)", sh("pqp-restart.sh").returncode == 0 and wait_ready())
    check(
        "access cookie still valid after backend restart",
        s.req("GET", "/auth/me").status_code == 200,
    )
    check(
        "report still there after backend restart",
        s.req("GET", f"/reports/{rid}").status_code == 200,
    )

    # 10) backup + verify + restore drill (local application database only)
    if not (HOME / "keys/identity.txt").exists():
        check("backup key pair generated", sh("pqp-backup.sh", "keygen").returncode == 0)
    b = sh("pqp-backup.sh", "create")
    check("encrypted backup created", b.returncode == 0, b.stdout.strip())
    latest = sorted((HOME / "backups").glob("pqp-app-*.dump.age"))[-1]
    v = sh("pqp-backup.sh", "verify", str(latest))
    check(
        "backup verified (checksums + archive)",
        v.returncode == 0 and '"checksums": "OK"' in v.stdout,
    )
    target = f"pqp_restore_{secrets.token_hex(3)}"
    rs = sh("pqp-backup.sh", "restore", str(latest), target)
    check(
        "restore into a NEW database + integrity check",
        rs.returncode == 0 and '"integrity": "OK"' in rs.stdout,
        target,
    )
    check(
        "restore into the live database refused",
        sh("pqp-backup.sh", "restore", str(latest), "pqp_local_app").returncode != 0,
    )

    # 11) stop and start again (data kept)
    check("stop", sh("pqp-stop.sh").returncode == 0)
    check("data directory kept after stop", (HOME / "pg/data/PG_VERSION").exists())
    check("start again", sh("pqp-start.sh").returncode == 0 and wait_ready())
    check(
        "login works after stop/start",
        Session()
        .req(
            "POST",
            "/auth/login",
            headers=CSRF,
            json={"username": "acceptance", "password": PASSWORD},
        )
        .status_code
        == 200,
    )

    # 12) crash recovery (SIGKILL of the API process)
    pid = api_pid()
    os.kill(pid, 9)
    time.sleep(1)
    check("crash detected by status", sh("pqp-status.sh").returncode == 3)
    check("start recovers after a crash", sh("pqp-start.sh").returncode == 0 and wait_ready())

    # 12b) P10-12: the database stops while the API keeps running
    pg_stop = subprocess.run(["pg_ctl", "-D", str(HOME / "pg/data"), "-w", "-m", "fast", "stop"],
                             capture_output=True, text=True, check=False)  # fmt: skip
    before = api_pid()
    check("database stopped under a running API", pg_stop.returncode == 0)
    check("status: API alive but DEGRADED (not healthy)", sh("pqp-status.sh").returncode == 4)
    r = sh("pqp-start.sh")
    check(
        "start restores the database, keeps the same API, reports ready",
        r.returncode == 0 and api_pid() == before and wait_ready(),
        r.stdout.strip()[-120:],
    )

    # 13) logs, permissions, secrets
    api_log = HOME / "logs/api.log"
    lines = api_log.read_text().splitlines() if api_log.exists() else []
    check(
        "API log is JSON with UTC timestamps",
        bool(lines) and all(json.loads(x)["ts"].endswith("+00:00") for x in lines[:50]),
    )
    all_logs = "".join(
        p.read_text(errors="ignore") for p in (HOME / "logs").glob("*") if p.is_file()
    )
    leaked = [n for n, v in (("password", PASSWORD), *s.cookies.items()) if v and v in all_logs]
    check("no password or token in any log", not leaked, ",".join(leaked))
    modes = {
        p.name: oct(stat.S_IMODE(p.stat().st_mode))
        for p in (HOME, HOME / "keys", HOME / "backups", HOME / "logs", HOME / "run")
    }
    check(
        "data / key / backup / log directories are 0700",
        set(modes.values()) == {"0o700"},
        str(modes),
    )
    key_mode = oct(stat.S_IMODE((HOME / "keys/identity.txt").stat().st_mode))
    check("backup private key is 0600 and separate from backups", key_mode == "0o600", key_mode)
    hdr = httpx.get(f"{API}/health").headers
    check(
        "security headers on API",
        hdr.get("x-frame-options") == "DENY"
        and "default-src 'none'" in hdr.get("content-security-policy", ""),
    )
    listen = subprocess.run(
        ["lsof", "-nP", f"-iTCP:{PORT}", "-sTCP:LISTEN"], capture_output=True, text=True
    ).stdout
    check("API listens on 127.0.0.1 only", "127.0.0.1:" in listen and "*:" not in listen)
    pg_tcp = subprocess.run(
        [
            "/bin/bash",
            "-c",
            f"lsof -nP -a -iTCP -sTCP:LISTEN -p $(head -1 {HOME}/pg/data/postmaster.pid)",
        ],
        capture_output=True,
        text=True,
    ).stdout
    check("application database has no TCP listener", pg_tcp.strip() == "")

    sh("pqp-stop.sh")
    failed = [n for n, ok, _ in RESULTS if not ok]
    print(
        f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed"
        + (f"; FAILED: {failed}" if failed else "")
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
