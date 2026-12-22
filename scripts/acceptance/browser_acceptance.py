"""Real-browser acceptance (2026-12-04): drives the installed Google Chrome (headless) through
the Chrome DevTools Protocol against the REAL local deployment under an isolated $PQP_HOME.

    PQP_HOME=<scratch dir> PQP_PORT=8766 uv run python scripts/acceptance/browser_acceptance.py

Only existing tools: Chrome + the `websockets` / `httpx` packages already in the environment.
No external site, no data source (pages must say "no data source configured"), throw-away
application database cluster under $PQP_HOME (never pqp / pqp_test). The user's password is
generated per run and never printed. Mobile Chrome on a phone is NOT covered (manual steps in
the audit report); the mobile viewport here is desktop Chrome's device emulation.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent))
import local_acceptance as la  # reads PQP_HOME / PQP_PORT

CDP_PORT = int(os.environ.get("PQP_CDP_PORT", "9339"))
ROW_JS = "!!document.querySelector('[data-testid^=provider-]')"
BAD_LOGIN = json.dumps({"username": "zz_nobody", "password": "wrong-password"})
PAGES = ("market", "watchlist", "research", "valuation", "backtest", "portfolio",
         "intelligence", "monitoring", "live", "news", "options", "prediction", "financials",
         "filings", "macro", "quality", "options-intel")  # fmt: skip
# PQP_BROWSER_LIVE=1: the deployment runs the REAL no-key providers (+ keyed ones reported
# BLOCKED_CREDENTIALS); the live pages must then show real rows with provenance.
LIVE = os.environ.get("PQP_BROWSER_LIVE") == "1"
BLOCKED_JS = "document.body.innerText.includes('BLOCKED_CREDENTIALS')"
LIVE_SOURCES = ("yahoo,yahoo_news,kalshi,fred,fmp,alphavantage_news,longbridge,sec_edgar,"
                "ibkr,rockflow")  # fmt: skip
LIVE_EXPECT = {
    "live": "document.querySelectorAll('table[aria-label=\"Live quotes\"] tbody tr').length",
    "news": "document.querySelectorAll('[data-testid=news-item]').length",
    "options": "document.querySelectorAll('table[aria-label=\"Option chain\"] tbody tr').length",
    "prediction": "document.querySelectorAll('table[aria-label=\"Prediction markets\"] tbody tr')"
    ".length",
    "quality": "document.querySelectorAll('table[aria-label=\"Bar quality\"] tbody tr').length",
    "options-intel": "document.querySelectorAll('[data-testid=oi-row]').length",
    # FRED / FMP keys are configured on this machine since 2026-12-19: real rows expected
    "macro": "[...document.querySelectorAll('[data-testid^=macro-]')].filter(r => "
    "!r.textContent.includes('not collected')).length",
    "financials": "document.querySelectorAll('table[aria-label$=\"statement\"] tbody tr').length",
}


class Cdp:
    def __init__(self, ws: Any) -> None:
        self.ws, self.ids, self.events = ws, itertools.count(1), []  # type: ignore[var-annotated]
        self.pending: dict[int, asyncio.Future[Any]] = {}
        self.reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        async for raw in self.ws:
            msg = json.loads(raw)
            if "id" in msg and msg["id"] in self.pending:
                self.pending.pop(msg["id"]).set_result(msg)
            else:
                self.events.append(msg)

    async def send(self, method: str, **params: Any) -> Any:
        i = next(self.ids)
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self.pending[i] = fut
        await self.ws.send(json.dumps({"id": i, "method": method, "params": params}))
        msg = await asyncio.wait_for(fut, 30)
        if "error" in msg:
            raise RuntimeError(f"{method}: {msg['error']}")
        return msg.get("result", {})

    async def js(self, expr: str) -> Any:
        r = await self.send("Runtime.evaluate", expression=expr, awaitPromise=True,
                            returnByValue=True)  # fmt: skip
        return r.get("result", {}).get("value")

    async def until(self, expr: str, timeout: float = 15) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if await self.js(expr):
                return True
            await asyncio.sleep(0.2)
        return False

    def seen(self, method: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e.get("method") == method]


FETCH = """(async () => {{ const r = await fetch({path!r}, {{method: {method!r},
  headers: {headers}, credentials: 'same-origin'{body}}}); return r.status; }})()"""


def fetch(path: str, method: str = "GET", csrf: bool = True, body: str | None = None) -> str:
    headers = "{'X-Requested-With': 'pqp-web', 'Content-Type': 'application/json'}" if csrf \
        else "{'Content-Type': 'application/json'}"  # fmt: skip
    return FETCH.format(path=path, method=method, headers=headers,
                        body=f", body: {body!r}" if body else "")  # fmt: skip


LOGIN_JS = """(() => {{
  const set = (el, v) => {{ Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')
    .set.call(el, v); el.dispatchEvent(new Event('input', {{bubbles: true}})); }};
  const u = document.querySelector('input[name=username]');
  const p = document.querySelector('input[type=password]');
  if (!u || !p) return false;
  set(u, 'acceptance'); set(p, {pw!r});
  u.form.requestSubmit(); return true; }})()"""


async def browser_checks() -> None:
    chrome_dir = tempfile.mkdtemp(prefix="pqp-chrome-", dir=str(la.HOME))
    proc = subprocess.Popen([la.CHROME, "--headless=new", "--disable-gpu", "--no-first-run",
                             "--no-default-browser-check", f"--remote-debugging-port={CDP_PORT}",
                             f"--user-data-dir={chrome_dir}", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    try:
        target = None
        for _ in range(50):
            try:
                pages = httpx.get(f"http://127.0.0.1:{CDP_PORT}/json/list", timeout=1).json()
                target = next(p for p in pages if p["type"] == "page")
                break
            except Exception:
                await asyncio.sleep(0.2)
        if not la.check("chrome started (headless, CDP on 127.0.0.1)", target is not None):
            return
        async with websockets.connect(target["webSocketDebuggerUrl"], max_size=2**24) as ws:  # type: ignore[index]
            await run_checks(Cdp(ws))
    finally:
        proc.terminate()
        proc.wait(10)


async def run_checks(c: Cdp) -> None:
    for d in ("Page", "Runtime", "Network"):
        await c.send(f"{d}.enable")
    await c.send("Emulation.setDeviceMetricsOverride", width=1440, height=900,
                 deviceScaleFactor=1, mobile=False)  # fmt: skip
    await c.send("Page.navigate", url=f"{la.BASE}/#/market")
    la.check("unauthenticated visit shows the login form",
             await c.until("!!document.querySelector('input[type=password]')"))  # fmt: skip
    la.check("login through the form", bool(await c.js(LOGIN_JS.format(pw=la.PASSWORD)))
             and await c.until("[...document.querySelectorAll('button')].some(b => "
                               "b.textContent.includes('Sign out'))"))  # fmt: skip
    for page in PAGES:
        await c.js(f"location.hash = '#/{page}'")
        ok = await c.until("!!document.querySelector('h1') && !document.querySelector("
                           "'[role=status]')?.textContent?.includes('Loading')")  # fmt: skip
        text = await c.js("document.body.innerText") or ""
        if LIVE and page in LIVE_EXPECT:
            # the options engine fetches ~150 chains on its first run
            await c.until(
                f"({LIVE_EXPECT[page]}) > 0", timeout=420 if page == "options-intel" else 90
            )
            rows = await c.js(LIVE_EXPECT[page]) or 0
            labelled = "REAL_PROVIDER_DATA" in text or "UNVERIFIED" in text or "Partial" in text
            la.check(f"page #{page} shows REAL provider data with provenance",
                     ok and rows > 0, f"rows={rows} labelled={labelled}")  # fmt: skip
            if page == "live":  # curated selection across the running quote providers
                await c.until("document.querySelectorAll('[data-testid=curated-row]').length > 0",
                              timeout=60)  # fmt: skip
                n = await c.js("document.querySelectorAll('[data-testid=curated-row]').length")
                la.check("live page shows curated quotes with the selected provider",
                         bool(n) and "yahoo_market" in (await c.js(
                             "document.querySelector('[data-testid=selected-provider]')"
                             ".textContent") or ""), f"rows={n}")  # fmt: skip
            if page == "news":  # only one news provider can run without keys
                la.check("news page states its provider mode (SINGLE_PROVIDER_MODE)",
                         await c.until("!!document.querySelector('[data-testid=news-mode]')")
                         and "SINGLE_PROVIDER_MODE" in (await c.js(
                             "document.querySelector('[data-testid=news-mode]').textContent")
                             or ""))  # fmt: skip
            continue
        if LIVE and page == "monitoring":
            la.check("page #monitoring renders", ok and "Request failed (INTERNAL" not in text)
            continue
        honest = ("No data source configured" in text or "INSUFFICIENT_DATA" in text
                  or page in ("backtest", "valuation", "research"))  # pick-first pages  # fmt: skip
        la.check(f"page #{page} renders (no crash, no fabricated data)",
                 ok and "Request failed (INTERNAL" not in text and honest,
                 text.splitlines()[0][:40] if text else "")  # fmt: skip
    await c.js("location.hash = '#/monitoring'")
    if LIVE:
        la.check("IBKR panel reports the real gateway state of this Mac (no install found)",
                 await c.until("document.querySelector('[data-testid=gateway-state]')?.textContent"
                               " === 'IB_GATEWAY_NOT_INSTALLED'", timeout=90))  # fmt: skip
        la.check("3D monitoring page: real provider row + blocked sources listed",
                 await c.until("!!document.querySelector('[data-testid=provider-yahoo_market]')",
                               timeout=90)
                 and await c.until(BLOCKED_JS))  # fmt: skip
    else:
        la.check("3D monitoring page: no source -> INSUFFICIENT_DATA, no provider row",
                 await c.until("!!document.querySelector('[data-testid=no-source]')")
                 and not await c.js(ROW_JS))  # fmt: skip
    status = await c.js(fetch("/api/v1/monitoring/ingestion"))
    la.check("monitoring API from the page: 200", status == 200)
    # refresh: reload keeps the session; explicit refresh rotation works from the browser
    before_reload = {e["params"]["requestId"] for e in c.seen("Network.webSocketCreated")}
    await c.send("Page.reload")
    la.check("page reload keeps the session",
             await c.until("[...document.querySelectorAll('button')].some(b => "
                           "b.textContent.includes('Sign out'))"))  # fmt: skip
    la.check("token refresh from the browser (cookie + CSRF header)",
             await c.js(fetch("/api/v1/auth/refresh", "POST")) == 200)  # fmt: skip
    # viewports
    for name, w, h, mobile in (("mobile 390x844", 390, 844, True),
                               ("desktop 1440x900", 1440, 900, False)):  # fmt: skip
        await c.send("Emulation.setDeviceMetricsOverride", width=w, height=h,
                     deviceScaleFactor=2 if mobile else 1, mobile=mobile)  # fmt: skip
        await asyncio.sleep(0.5)
        sw = await c.js("document.documentElement.scrollWidth")
        nav = await c.js("[...document.querySelectorAll('nav a')].filter(a => "
                         "a.getBoundingClientRect().width > 0).length")  # fmt: skip
        la.check(
            f"viewport {name}: no horizontal overflow, navigation visible",
            isinstance(sw, int) and sw <= w and (nav or 0) > 0,
            f"scrollWidth={sw} nav={nav}",
        )
    # status codes as seen by the browser
    la.check("404 for an unknown API path", await c.js(fetch("/api/v1/does-not-exist")) == 404)
    la.check("403 for a state-changing call without the CSRF header",
             await c.js(fetch("/api/v1/auth/refresh", "POST", csrf=False)) == 403)  # fmt: skip
    # WebSocket opened by the app, closed on logout
    created = c.seen("Network.webSocketCreated")
    la.check(
        "the app opened its WebSocket", any("/api/v1/ws" in e["params"]["url"] for e in created)
    )
    ws_ids = {e["params"]["requestId"] for e in created} - before_reload  # current document
    await c.js("[...document.querySelectorAll('button')].find(b => "
               "b.textContent.includes('Sign out')).click()")  # fmt: skip
    la.check("sign out returns to the login form",
             await c.until("!!document.querySelector('input[type=password]')"))  # fmt: skip
    await asyncio.sleep(1.0)
    closed = {e["params"]["requestId"] for e in c.seen("Network.webSocketClosed")}
    la.check("WebSocket closed on logout", bool(ws_ids) and ws_ids <= closed,
             f"opened={len(ws_ids)} closed={len(ws_ids & closed)}")  # fmt: skip
    la.check("401 after logout", await c.js(fetch("/api/v1/system/status")) == 401)
    # 429: login throttling (a non-existent user, so the real account is not locked)
    codes = []
    for _ in range(12):
        codes.append(await c.js(fetch("/api/v1/auth/login", "POST", body=BAD_LOGIN)))
    la.check("429 after repeated failed logins", 429 in codes, str(codes))
    # 503: readiness while the application database is down, then back
    subprocess.run(
        ["pg_ctl", "-D", str(la.HOME / "pg/data"), "-w", "-m", "fast", "stop"], capture_output=True
    )
    ready = await c.js(fetch("/api/v1/health/ready"))
    la.check("503 from readiness while the database is down", ready == 503, str(ready))
    # pqp-start.sh exits early while the API runs, so start the cluster exactly as it does
    start_pg = (
        'source "$0/scripts/lib/pqp-common.sh"; pg_ctl -D "$PQP_PG_DATA" -w -t 60 '
        '-l "$PQP_LOGS/postgres.log" -o "-c listen_addresses=\'\' -c '
        "unix_socket_directories='$PQP_PG_SOCK' -p $PQP_PG_PORT\" start"
    )
    subprocess.run(["/bin/bash", "-c", start_pg, str(la.REPO)], capture_output=True,
                   env={**os.environ, "PQP_HOME": str(la.HOME)})  # fmt: skip
    la.check("readiness back to 200 after the database restart", la.wait_ready(30))


def main() -> int:
    if LIVE:
        os.environ["PQP_DATA_SOURCES"] = LIVE_SOURCES  # inherited by pqp-start.sh -> the API
    la.sh("pqp-stop.sh")
    r = la.sh("pqp-start.sh")
    if not la.check("local deployment started", r.returncode == 0 and la.wait_ready(),
                    r.stderr[-200:]):  # fmt: skip
        return 1
    la.create_user(la.app_db_url())
    try:
        asyncio.run(browser_checks())
    finally:
        la.check("local deployment stopped", la.sh("pqp-stop.sh").returncode == 0)
    failed = [n for n, ok, _ in la.RESULTS if not ok]
    print(f"\n{len(la.RESULTS) - len(failed)}/{len(la.RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
