"""Search by code + instrument quote (InstrumentCodeService, /search/codes, /instrument-quote).
Vendor look-ups are hand-made fakes; no network."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from pqp.api.config import ApiConfig
from pqp.api.container import build_container
from pqp.auth.models import Permission
from pqp.auth.service import create_user
from pqp.services.edge import EdgeService
from pqp.services.errors import InvalidRequestError
from pqp.services.instrument_codes import (
    InstrumentCodeService,
    candidates,
    instrument_ref,
    occ_symbol,
    parse_occ,
    parse_ref,
)
from pqp.services.result import ContractStatus
from tests.unit.phase9.conftest import PASSWORD, Clock, login, make_auth, make_client
from tests.unit.phase9.synthetic import DECISION_TIME, repositories

T0 = datetime(2026, 12, 20, 15, 0, tzinfo=UTC)
VENDOR: dict[str, dict[str, Any]] = {
    "^VIX": {"quoteType": "INDEX", "shortName": "CBOE Volatility Index"},
    "ES=F": {"quoteType": "FUTURE", "shortName": "E-Mini S&P 500 Mar 27",
             "underlyingSymbol": "ESH27.CME"},
    "ES": {"quoteType": "EQUITY", "longName": "Eversource Energy"},
    "VOO": {"quoteType": "ETF", "longName": "Vanguard S&P 500 ETF"},
    "BRK-B": {"quoteType": "EQUITY", "longName": "Berkshire Hathaway Inc."},
    "NVDA261231C00150000": {"quoteType": "OPTION", "shortName": "NVDA Dec 2026 150.000 call",
                            "underlyingSymbol": "NVDA", "strikePrice": 150.0},
}  # fmt: skip


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"code search test attempted a network connection: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    yield


class Vendor:
    def __init__(self, fail: set[str] | None = None) -> None:
        self.calls: list[str] = []
        self.fail = fail or set()

    async def info(self, code: str) -> dict[str, Any] | None:
        self.calls.append(code)
        if code in self.fail:
            raise ConnectionError("vendor down")
        return VENDOR.get(code)

    async def detail(self, code: str, kind: str, info: Any) -> dict[str, Any]:
        return {"quote": {"lastPrice": 1.0}, "kind_seen": kind, "errors": {}}


def svc(v: Vendor, now: list[datetime]) -> InstrumentCodeService:
    return InstrumentCodeService(lambda: now[0], v.info, v.detail)


def test_parse_option_codes_both_spellings() -> None:
    occ = parse_occ("NVDA261231C00150000")
    assert occ == {"underlying": "NVDA", "expiry": "2026-12-31", "type": "CALL", "strike": 150.0}
    assert parse_occ("SPXW 270115P05000000") == {"underlying": "SPXW", "expiry": "2027-01-15",
                                                  "type": "PUT", "strike": 5000.0}  # fmt: skip
    assert parse_occ("NVDA261331C00150000") is None  # month 13
    [c] = candidates("nvda 2026-12-31 150 c")
    assert (c.code, c.kind) == ("NVDA261231C00150000", "OPTION")
    [c] = candidates("BRK.B 2027-01-15 487.5 PUT")
    assert c.code == "BRKB270115P00487500"


def test_candidates_by_code_shape() -> None:
    def kinds(q: str) -> list[tuple[str, str]]:
        return [(c.code, c.kind) for c in candidates(q)]

    assert kinds("^vix") == [("^VIX", "INDEX")]
    assert kinds("VIX") == [("^VIX", "INDEX"), ("VIX", "STOCK")]
    assert kinds("es=f") == [("ES=F", "FUTURE")]
    assert kinds("ES") == [("ES=F", "FUTURE"), ("ES", "STOCK")]
    assert kinds("ESH27") == [("ESH27.CME", "FUTURE"), ("ESH27", "STOCK")]
    assert kinds("GCG27") == [("GCG27.CMX", "FUTURE"), ("GCG27", "STOCK")]
    assert kinds("btc-usd") == [("BTC-USD", "CRYPTO")]
    assert kinds("DXY")[0] == ("DX-Y.NYB", "INDEX")
    assert kinds("brk.b") == [("BRK-B", "STOCK")]
    assert kinds("apple inc") == [] and kinds("") == [] and kinds("x" * 41) == []


def test_refs() -> None:
    assert instrument_ref("ETF", "VOO") == "adhoc:VOO"
    assert instrument_ref("STOCK", "BRK-B") == "adhoc:BRK.B"
    assert instrument_ref("OPTION", "NVDA261231C00150000") == "option:NVDA261231C00150000"
    assert parse_ref("index:^vix") == ("INDEX", "^VIX")
    assert occ_symbol("SPY", date(2027, 1, 15), "P", 600) == "SPY270115P00600000"
    for bad in ("adhoc:AAPL", "option:", "index:^VIX;rm", "stock:AAPL"):
        with pytest.raises(InvalidRequestError):
            parse_ref(bad)


def test_lookup_uses_the_vendor_type_and_drops_unknown_codes() -> None:
    v, now = Vendor(), [T0]
    s = svc(v, now)

    async def scenario() -> None:
        r = await s.lookup("ES")
        assert r.status is ContractStatus.PARTIAL and r.errors == ()  # UNVERIFIED: never OK
        hits = [
            (h["ticker"], h["kind"], h["instrument_ref"], h["page"]) for h in r.value["results"]
        ]
        assert hits == [("ES=F", "FUTURE", "future:ES=F", "instrument"),
                        ("ES", "STOCK", "adhoc:ES", "stock")]  # fmt: skip
        voo = (await s.lookup("voo")).value["results"]
        assert [(h["kind"], h["kind_label"], h["name"]) for h in voo] == [
            ("ETF", "ETF", "Vanguard S&P 500 ETF")]  # fmt: skip
        assert (await s.lookup("VIX")).value["results"][0]["instrument_ref"] == "index:^VIX"
        assert (await s.lookup("ZZZQX")).value["results"] == []  # unknown ticker: no hit
        assert (await s.lookup("SPY270115P00600000")).value["results"] == []  # unknown option
        assert (await s.lookup("apple inc")).value["flags"][0] == "NOT_A_CODE"
        n = len(v.calls)
        await s.lookup("ES")  # cached
        assert len(v.calls) == n
        now[0] = T0 + timedelta(hours=25)
        await s.lookup("ES")
        assert len(v.calls) == n + 2

    asyncio.run(scenario())


def test_vendor_down_keeps_parsed_derivatives_unverified() -> None:
    v = Vendor(fail={"NVDA261231C00150000", "AAPL"})
    s = svc(v, [T0])
    r = asyncio.run(s.lookup("NVDA261231C00150000"))
    assert r.status is ContractStatus.PARTIAL and "VENDOR_CHECK_FAILED" in r.flags
    [h] = r.value["results"]
    assert h["verified"] is False and h["details"]["strike"] == 150.0
    assert asyncio.run(s.lookup("AAPL")).value["results"] == []  # a ticker guess is not kept


def test_quote() -> None:
    s = svc(Vendor(), [T0])
    r = asyncio.run(s.quote("option:NVDA261231C00150000"))
    assert r.value["kind"] == "OPTION" and r.value["kind_seen"] == "OPTION"
    assert r.value["details"]["underlyingSymbol"] == "NVDA"
    missing = asyncio.run(s.quote("future:ZZ=F"))
    assert missing.status is ContractStatus.INSUFFICIENT_DATA
    assert missing.value["error"] == "vendor does not know this code"


def test_index_stock_page_skips_short_and_filings() -> None:
    calls: list[str] = []

    def loader(name: str) -> Any:
        async def load(symbol: str, history: list[float]) -> Any:
            calls.append(name)
            return {"section": name}

        return load

    edge = EdgeService(lambda: T0, {n: loader(n) for n in ("options_edge", "short", "news")},
                       archive=None, find_archive=False)  # fmt: skip
    v = asyncio.run(edge.page("^spx")).value
    assert v is not None and v["symbol"] == "^SPX"
    assert calls == ["options_edge"]
    assert v["short"]["flags"] == ["NOT_APPLICABLE_INDEX"]


def client() -> Any:
    clk = Clock(DECISION_TIME)
    auth = make_auth(clk)
    create_user(auth, "alice", PASSWORD, frozenset(Permission))
    c = build_container(ApiConfig(app_env="test"), repositories(), auth, clk)
    v = Vendor()
    codes = InstrumentCodeService(clk, v.info, v.detail)
    c = replace(c, services=replace(c.services, codes=codes))
    cl = make_client(c)
    login(cl)
    return cl


def test_api() -> None:
    clk = Clock(DECISION_TIME)
    anon = make_client(build_container(ApiConfig(app_env="test"), repositories(),
                                       make_auth(clk), clk))  # fmt: skip
    assert anon.get("/api/v1/search/codes", params={"q": "VIX"}).status_code == 401
    cl = client()
    r = cl.get("/api/v1/search/codes", params={"q": "^VIX"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["results"][0]["kind"] == "INDEX"
    assert r.json()["meta"]["trust"] == "UNVERIFIED"
    assert cl.get("/api/v1/search/codes", params={"q": ""}).status_code == 422
    q = cl.get("/api/v1/instrument-quote", params={"ref": "future:ES=F"})
    assert q.status_code == 200 and q.json()["data"]["name"] == "E-Mini S&P 500 Mar 27"
    assert cl.get("/api/v1/instrument-quote", params={"ref": "stock:AAPL"}).status_code == 422
    assert cl.get("/api/v1/stock-page/%5ESPX").status_code != 422


def test_sec_fund_ticker_map() -> None:
    import httpx

    from tests.fakes.sec_fred import Router
    from tests.unit.p2.helpers import run, sec

    body = {"fields": ["cik", "seriesId", "classId", "symbol"],
            "data": [[36405, "S000002839", "C000092055", "zzvoo"],
                     [36405, "S1", "C2", ""]]}  # fmt: skip

    def mf(r: httpx.Request) -> httpx.Response | None:
        return httpx.Response(200, json=body) if r.url.path.endswith("_mf.json") else None

    p, _ = sec(Router(override=mf))
    rows, _ = run(p.fetch_fund_tickers())
    assert [(r.cik, r.ticker, r.title) for r in rows] == [("0000036405", "ZZVOO", None)]
    bad, _ = sec(Router(override=lambda r: httpx.Response(200, json={"fields": []})))
    with pytest.raises(Exception, match="no data list"):
        run(bad.fetch_fund_tickers())
