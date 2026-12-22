"""R9 First Local Runtime & Login Verification (2026-12-19) - REAL browser, REAL runtime.

    PQP_HOME=<new scratch dir> PQP_PORT=8790 uv run python scripts/acceptance/first_run_e2e.py

1. read-only snapshot of the production database `pqp` (DATABASE_URL, read-only transaction)
   and of ~/.pqp-local (must not exist);
2. ./scripts/pqp-first-run.sh: isolated deployment under $PQP_HOME + FIRST administrator via
   `bootstrap-admin` (password generated here, piped on stdin, never printed / written);
   a second bootstrap must be refused;
3. headless Google Chrome (CDP): login page, protected API 401, wrong password, login,
   dashboard, 9-page smoke test (per page: load / API statuses / sources / as-of / auth /
   console errors / network errors / missing-data markers), access-token expiry + refresh,
   logout, protected route after logout, re-login;
4. restart (stop + start) and re-login; clean shutdown (port closed);
5. production database snapshot unchanged; ~/.pqp-local still absent; password absent from
   every log. Writes first_run_e2e.json next to the audit evidence (no secret values)."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent))
from browser_acceptance import Cdp, fetch

REPO = Path(__file__).resolve().parents[2]
HOME = Path(os.environ["PQP_HOME"])
PORT = int(os.environ.get("PQP_PORT", "8790"))
BASE = f"http://127.0.0.1:{PORT}"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
CDP_PORT = int(os.environ.get("PQP_CDP_PORT", "9341"))
OUT = Path(os.environ.get("PQP_E2E_OUT", str(
    REPO / "docs/audits/phase-r9-local-research-terminal/evidence/first-run/first_run_e2e.json")))
ADMIN = "r9admin"
PASSWORD = secrets.token_urlsafe(18)  # never printed
SOURCES = ("yahoo,yahoo_news,kalshi,fred,treasury_fiscal,cftc_cot,worldbank,ecb,bls,gdelt,"
           "tiingo,massive,alphavantage_news,sec_edgar")  # fmt: skip
PAGES = [  # (dashboard area, route)
    ("Market Overview", "market"),
    ("Watchlist", "watchlist/core"),
    ("Technical Research", "technical/2"),
    ("Fundamental / DCF", "valuation/2"),
    ("Options Intelligence", "options-intel"),
    ("News Terminal", "news"),
    ("Provider Monitor", "providers"),
    ("Data Quality Center", "quality"),
    ("Stock Research", "research/2"),
    ("Pre-News Monitor", "prenews"),
]
RESULTS: list[dict[str, Any]] = []
REPORT: dict[str, Any] = {"started_at": datetime.now(UTC).isoformat(), "port": PORT,
                          "data_sources": SOURCES, "checks": RESULTS}  # fmt: skip


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append({"check": name, "ok": ok, "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{(' - ' + detail) if detail else ''}", flush=True)
    return ok


def env() -> dict[str, str]:
    return {**os.environ, "PQP_HOME": str(HOME), "PQP_PORT": str(PORT),
            "PQP_DATA_SOURCES": SOURCES, "PQP_API_ACCESS_TTL_SECONDS": "60",
            "PQP_PASSWORD_STDIN": "1"}  # fmt: skip


def sh(args: list[str], stdin: str | None = None, timeout: float = 600) -> Any:
    return subprocess.run(args, env=env(), input=stdin, capture_output=True, text=True,
                          timeout=timeout, check=False)  # fmt: skip


def prod_snapshot() -> dict[str, Any]:
    """Read-only facts about the production database (no values, counts / names only)."""
    from sqlalchemy import text

    from pqp.core.config import get_settings
    from pqp.storage.db import create_db_engine

    # read-only at the PostgreSQL level (default_transaction_read_only=on): any write fails.
    # The guarded app_engine() refuses this login until migration 0004 creates pqp_app.
    url = get_settings().database_url
    raw = url.get_secret_value() if hasattr(url, "get_secret_value") else str(url)
    e = create_db_engine(raw, read_only=True)
    try:
        with e.connect() as c:
            schemas = sorted(
                r[0]
                for r in c.execute(
                    text(
                        "select schema_name from information_schema.schemata "
                        "where schema_name not like 'pg_%' and schema_name <> 'information_schema'"
                    )
                )
            )
            tables = c.execute(
                text(
                    "select count(*) from information_schema.tables where "
                    "table_schema not in ('pg_catalog','information_schema')"
                )
            ).scalar()
            inst = c.execute(text("select count(*) from ref.instruments")).scalar()
            bars = c.execute(text("select count(*), max(ingested_at) from md.bars")).one()
            rev = c.execute(text("select version_num from alembic_version")).scalar()
        return {
            "schemas": schemas,
            "tables": tables,
            "instruments": inst,
            "md_bars": bars[0],
            "md_bars_last_ingested": str(bars[1]),
            "alembic": rev,
        }
    except Exception as exc:  # recorded; the run continues (verification then incomplete)
        return {"error": f"{type(exc).__name__}"}
    finally:
        e.dispose()


def wait_ready(seconds: float = 60) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        try:
            if httpx.get(f"{BASE}/api/v1/health/ready", timeout=2).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    return False


def port_closed() -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", PORT)) != 0


LOGIN_JS = """(() => {{
  const set = (el, v) => {{ Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')
    .set.call(el, v); el.dispatchEvent(new Event('input', {{bubbles: true}})); }};
  const u = document.querySelector('input[name=username]');
  const p = document.querySelector('input[type=password]');
  if (!u || !p) return false;
  set(u, {user!r}); set(p, {pw!r}); u.form.requestSubmit(); return true; }})()"""
LOGIN_FORM = "!!document.querySelector('input[type=password]')"
DASHBOARD = "!!document.querySelector('nav.nav') && !document.querySelector('input[type=password]')"


async def login(c: Cdp, pw: str) -> bool:
    await c.js(LOGIN_JS.format(user=ADMIN, pw=pw))
    return await c.until(DASHBOARD, 20)


async def smoke(c: Cdp, area: str, route: str) -> dict[str, Any]:
    n0 = len(c.events)
    await c.send("Page.navigate", url=f"{BASE}/#/{route}")
    loaded = await c.until(
        "!document.querySelector('[role=status]') || "
        "!!document.querySelector('[data-testid=meta-sources]') || "
        "!!document.querySelector('[data-testid=no-data-source]')",
        45,
    )
    await asyncio.sleep(2.5)  # let follow-up requests settle
    ev = c.events[n0:]
    reqs = {
        e["params"]["requestId"]: e["params"]["request"]["url"]
        for e in ev
        if e.get("method") == "Network.requestWillBeSent"
    }
    api = []
    for e in ev:
        if e.get("method") == "Network.responseReceived":
            url = e["params"]["response"]["url"]
            if "/api/v1/" in url:
                api.append(
                    {
                        "path": url.split("/api/v1", 1)[1].split("?")[0],
                        "status": e["params"]["response"]["status"],
                    }
                )
    failed = [
        reqs.get(e["params"]["requestId"], "?")
        for e in ev
        if e.get("method") == "Network.loadingFailed" and not e["params"].get("canceled")
    ]
    console = [
        a["text"] if "text" in a else str(a.get("value"))[:120]
        for e in ev
        if e.get("method") == "Runtime.consoleAPICalled" and e["params"]["type"] == "error"
        for a in e["params"]["args"][:1]
    ]
    exceptions = [
        e["params"]["exceptionDetails"].get("text", "")
        for e in ev
        if e.get("method") == "Runtime.exceptionThrown"
    ]
    info = await c.js("""(() => {
      const q = (s) => [...document.querySelectorAll(s)].map(x => x.textContent.trim());
      const body = document.body.innerText;
      return {sources: q('[data-testid=meta-sources]').slice(0, 4),
              as_of: q('[data-testid=meta-as-of]').slice(0, 2),
              flags: q('[data-testid=meta-flags]').slice(0, 2).map(t => t.slice(0, 160)),
              no_source: q('[data-testid=no-data-source]').length,
              insufficient: q('[data-testid=insufficient-data]').length,
              empty: q('[data-testid=empty]').length,
              request_failed: body.includes('Request failed'),
              login_form: !!document.querySelector('input[type=password]'),
              rows: document.querySelectorAll('table tbody tr').length,
              title: (document.querySelector('h1') || {}).textContent || ''}; })()""")
    return {"area": area, "route": route, "page_loaded": bool(loaded) and not info["login_form"]
            and not info["request_failed"], "api": api,
            "api_errors": [a for a in api if a["status"] >= 400],
            "data_sources": info["sources"], "data_freshness_as_of": info["as_of"],
            "flags": info["flags"], "authenticated": not info["login_form"],
            "console_errors": console + exceptions, "network_errors": failed,
            "missing_data": {"no_data_source": info["no_source"],
                             "insufficient_data": info["insufficient"], "empty": info["empty"]},
            "table_rows": info["rows"], "title": info["title"]}  # fmt: skip


async def browser() -> None:
    chrome_dir = tempfile.mkdtemp(prefix="pqp-chrome-", dir=str(HOME))
    proc = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--no-first-run",
                             "--no-default-browser-check", f"--remote-debugging-port={CDP_PORT}",
                             f"--user-data-dir={chrome_dir}", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    try:
        target = None
        for _ in range(60):
            try:
                pages = httpx.get(f"http://127.0.0.1:{CDP_PORT}/json/list", timeout=1).json()
                target = next(p for p in pages if p["type"] == "page")
                break
            except Exception:
                await asyncio.sleep(0.25)
        version = httpx.get(f"http://127.0.0.1:{CDP_PORT}/json/version", timeout=2).json()
        REPORT["chrome"] = version.get("Browser")
        if not check("Chrome launched (headless, CDP on 127.0.0.1)", target is not None,
                     str(version.get("Browser"))):  # fmt: skip
            return
        async with websockets.connect(target["webSocketDebuggerUrl"], max_size=2**25) as ws:  # type: ignore[index]
            await flow(Cdp(ws))
    finally:
        proc.terminate()
        proc.wait(10)


async def flow(c: Cdp) -> None:
    for d in ("Page", "Runtime", "Network"):
        await c.send(f"{d}.enable")
    await c.send("Emulation.setDeviceMetricsOverride", width=1440, height=900,
                 deviceScaleFactor=1, mobile=False)  # fmt: skip
    await c.send("Page.navigate", url=f"{BASE}/")
    check("1 open local dashboard URL -> Login Page shown", await c.until(LOGIN_FORM, 20), BASE)
    check(
        "protected API without a session -> 401",
        await c.js(fetch("/api/v1/market/overview")) == 401,
    )
    await c.js(LOGIN_JS.format(user=ADMIN, pw="wrong-" + PASSWORD[:6]))
    await asyncio.sleep(1.5)
    shown = await c.js("document.body.innerText")
    check(
        "wrong password rejected (stays on Login Page, error shown)",
        bool(await c.js(LOGIN_FORM))
        and (
            "invalid" in shown.lower() or "failed" in shown.lower() or "incorrect" in shown.lower()
        ),
        next((ln for ln in shown.splitlines() if "nvalid" in ln or "ailed" in ln), "")[:120],
    )
    check("2-4 login with the local test account succeeds", await login(c, PASSWORD))
    check(
        "5 dashboard loads (navigation visible)",
        await c.until("document.querySelectorAll('nav.nav a').length > 10", 10),
    )
    # wait for the first real collection (daily bars) before the smoke test
    t0 = time.time()
    got = False
    while time.time() - t0 < 900:
        st = await c.js("""(async () => {
          const r = await fetch('/api/v1/instruments/2/bars?limit=1',
            {credentials: 'same-origin'}); const j = await r.json();
          return r.status === 200 && j.data && j.data.length > 0; })()""")
        if st:
            got = True
            break
        await asyncio.sleep(10)
    check(
        "live hub collected real daily bars (Yahoo) for the research pages",
        got,
        f"after {int(time.time() - t0)} s",
    )
    await asyncio.sleep(5)
    REPORT["smoke"] = [await smoke(c, a, r) for a, r in PAGES]
    for p in REPORT["smoke"]:
        check(
            f"smoke: {p['area']} page loads with HTTP 2xx APIs",
            p["page_loaded"] and not p["api_errors"] and not p["console_errors"],
            f"api={len(p['api'])} errors={p['api_errors'][:2]} console={p['console_errors'][:1]}",
        )
    check(
        "6 route + access control: viewer permissions present, admin-only call allowed",
        await c.js(fetch("/api/v1/system/status")) == 200,
    )
    # access-token expiry (TTL 60 s here): wait, the API refuses the stale access cookie,
    # the refresh cookie renews it, and the page still works
    # block the refresh endpoint in the browser so the app cannot renew silently; the
    # blocked request never reaches the server (no token reuse), then refresh explicitly
    await c.send("Network.setBlockedURLs", urls=["*/api/v1/auth/refresh"])
    await asyncio.sleep(75)
    expired = await c.js(fetch("/api/v1/system/status"))
    await c.send("Network.setBlockedURLs", urls=[])
    # realistic renewal: the APP refreshes on reload (one refresh request; a second, manual
    # refresh racing it would trip refresh-token reuse detection, which revokes the session)
    # the app parked the user on #/login when its (blocked) refresh failed; opening a dashboard
    # route makes the app call the API -> 401 -> ONE refresh with the still-valid cookie
    await c.send("Page.navigate", url=f"{BASE}/#/market")
    renewed = await c.until(DASHBOARD, 20)
    after = None
    for _ in range(40):  # the app's own 401 -> refresh completes asynchronously
        after = await c.js(fetch("/api/v1/system/status"))
        if after == 200:
            break
        await asyncio.sleep(0.5)
    check("session expiry: access token expires (401); the app renews it on reload (200)",
          expired == 401 and renewed and after == 200,
          f"expired={expired} renewed={renewed} after={after}")
    check("reload keeps the session", await c.until(DASHBOARD, 20))
    await c.js("[...document.querySelectorAll('button')].find(b => "
               "b.textContent.includes('Sign out')).click()")  # fmt: skip
    check("7 logout returns to the Login Page", await c.until(LOGIN_FORM, 15))
    check("protected API after logout -> 401", await c.js(fetch("/api/v1/system/status")) == 401)
    await c.send("Page.navigate", url=f"{BASE}/#/technical/2")
    check("protected route after logout shows the Login Page", await c.until(LOGIN_FORM, 15))
    check("8 re-login works", await login(c, PASSWORD))
    # restart: stop + start, then the browser signs in again
    stop = sh(["/bin/bash", str(REPO / "scripts/pqp-stop.sh")])
    start = sh(["/bin/bash", str(REPO / "scripts/pqp-start.sh")])
    check(
        "restart: stop + start succeed, API ready",
        stop.returncode == 0 and start.returncode == 0 and wait_ready(),
        f"stop={stop.returncode} start={start.returncode}",
    )
    await c.send("Page.navigate", url=f"{BASE}/#/market")
    await asyncio.sleep(3)
    if await c.js(LOGIN_FORM):
        ok = await login(c, PASSWORD)
        check("after restart: sign in again", ok, "session ended with the process")
    else:
        check(
            "after restart: session restored from the application database",
            bool(await c.until(DASHBOARD, 10)),
        )


def main() -> int:
    if (Path.home() / ".pqp-local").exists():
        print("~/.pqp-local exists: this run never touches it, but stop for a human to look")
        return 2
    REPORT["prod_before"] = prod_snapshot()
    check(
        "production database reachable read-only (snapshot)",
        "error" not in REPORT["prod_before"],
        str(REPORT["prod_before"].get("error", "")),
    )
    sh(["/bin/bash", str(REPO / "scripts/pqp-stop.sh")])
    t = time.time()
    r = sh(["/bin/bash", str(REPO / "scripts/pqp-first-run.sh"), "--username", ADMIN],
           stdin=PASSWORD + "\n")  # fmt: skip
    REPORT["first_run_seconds"] = round(time.time() - t, 1)
    REPORT["first_run_stdout_tail"] = [ln for ln in r.stdout.splitlines()[-6:]]
    check(
        "first run: backend + frontend started, first administrator created",
        r.returncode == 0 and wait_ready() and "created" in r.stdout,
        r.stderr[-200:],
    )
    # the CLI needs the app database URL exactly as pqp-user.sh exports it
    again = sh(["/bin/bash", "-c", 'source "$0/scripts/lib/pqp-common.sh"; '
                'PQP_API_APP_DATABASE_URL="$(pqp_app_db_url)" "$0/.venv/bin/python" -m '
                'pqp.ops.users bootstrap-admin --username intruder --password-stdin',
                str(REPO)], stdin="x" * 20 + "\n")  # fmt: skip
    check(
        "second bootstrap-admin refused (users exist)",
        again.returncode == 3,
        again.stderr.strip()[:120],
    )
    health = httpx.get(f"{BASE}/api/v1/health", timeout=5)
    index = httpx.get(f"{BASE}/", timeout=5)
    check("API health check 200", health.status_code == 200, health.text[:160])
    check(
        "frontend served by the backend (index.html, same origin)",
        index.status_code == 200 and '<div id="root"' in index.text,
    )
    try:
        asyncio.run(browser())
    finally:
        stop = sh(["/bin/bash", str(REPO / "scripts/pqp-stop.sh")])
        check(
            "clean shutdown: pqp-stop.sh rc=0 and port closed",
            stop.returncode == 0 and port_closed(),
            f"rc={stop.returncode}",
        )
    REPORT["prod_after"] = prod_snapshot()
    same = {k: v for k, v in REPORT["prod_before"].items() if k != "md_bars_last_ingested"} == {
        k: v for k, v in REPORT["prod_after"].items() if k != "md_bars_last_ingested"
    } and REPORT["prod_before"].get("md_bars_last_ingested") == REPORT["prod_after"].get(
        "md_bars_last_ingested"
    )
    check("production database unchanged (schemas, tables, rows, alembic revision)", same)
    check("~/.pqp-local not created", not (Path.home() / ".pqp-local").exists())
    logs = "".join(p.read_text(errors="ignore") for p in (HOME / "logs").glob("*")
                   if p.is_file())  # fmt: skip
    check("password absent from every log", PASSWORD not in logs, f"{len(logs)} bytes scanned")
    REPORT["finished_at"] = datetime.now(UTC).isoformat()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(REPORT, indent=1, default=str))
    failed = [x["check"] for x in RESULTS if not x["ok"]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
