"""broker-data-v1: source order, reasons, caching, timeouts; IBKR search hits. TEST DATA only."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from pqp.services import broker_data as bd
from pqp.services.errors import InvalidRequestError
from pqp.services.instrument_codes import InstrumentCodeService, broker_hit

T0 = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
QUOTE = {"last": 137.0, "prev_close": 141.44, "bid": None, "ask": None, "feed": "DELAYED",
         "timestamp": "2026-12-22T14:59:00+00:00"}  # fmt: skip
BARS = [{"t": "2026-12-21T14:30:00+00:00", "o": 1.0, "h": 2.0, "l": 0.5, "c": 1.5, "v": 10.0}]


class Clock:
    def __init__(self) -> None:
        self.at = T0

    def __call__(self) -> datetime:
        return self.at


class FakeBackend:
    """longbridge fails, ibkr answers (TEST DATA); counts calls."""

    def __init__(self, ibkr_quote: Any = QUOTE, slow: str | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.ibkr_quote, self.slow = ibkr_quote, slow

    def sources(self, section: str, kind: str) -> tuple[str, ...]:
        if section == "options":
            return ("longbridge", "ibkr")
        return ("ibkr", "yahoo") if kind == "INDEX" else ("longbridge", "ibkr", "yahoo")

    async def _maybe_slow(self, source: str) -> None:
        if source == self.slow:
            await asyncio.sleep(60)

    async def quote(self, source: str, symbol: str, kind: str) -> Any:
        self.calls.append(("quote", source))
        await self._maybe_slow(source)
        if source == "longbridge":
            raise PermissionError("no quote permission")
        return self.ibkr_quote if source == "ibkr" else {"last": 140.0, "feed": "UNKNOWN"}

    async def bars(self, source: str, symbol: str, kind: str, interval: str, days: int) -> Any:
        self.calls.append((f"bars_{interval}", source))
        return BARS if source == "longbridge" else []

    async def option_expiries(self, source: str, symbol: str) -> list[str]:
        self.calls.append(("options", source))
        return [] if source == "longbridge" else ["2027-01-15"]


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_not_configured() -> None:
    r = run(bd.BrokerDataService(Clock()).overview("NVDA"))
    assert r.status.value == "INSUFFICIENT_DATA"
    assert "BROKER_DATA_NOT_CONFIGURED" in r.flags and "NO_DATA_SOURCE_CONFIGURED" in r.flags


def test_order_reasons_and_delayed_flag() -> None:
    r = run(bd.BrokerDataService(Clock(), FakeBackend()).overview("nvda"))
    v = r.value
    assert v["symbol"] == "NVDA" and v["kind"] == "STOCK"
    assert v["quote"]["source"] == "ibkr" and v["quote"]["data"]["last"] == 137.0
    first = v["quote"]["attempts"][0]
    assert first["source"] == "longbridge" and first["status"] == "ERROR"
    assert "no quote permission" in first["detail"]
    assert v["bars_1d"]["source"] == "longbridge"
    assert v["options"]["source"] == "ibkr"
    assert v["options"]["attempts"][0]["status"] == "NO_DATA"
    assert "DELAYED_QUOTES" in r.flags and r.status.value == "PARTIAL"
    assert r.sources == ("ibkr", "longbridge")


def test_cache_then_expiry() -> None:
    clk, be = Clock(), FakeBackend()
    svc = bd.BrokerDataService(clk, be)
    run(svc.overview("NVDA"))
    n = len(be.calls)
    run(svc.overview("NVDA"))
    assert len(be.calls) == n  # all four sections cached
    clk.at = T0 + timedelta(seconds=31)
    run(svc.overview("NVDA"))
    assert [c for c in be.calls[n:] if c[0] == "quote"]  # the quote expired, re-fetched
    assert not [c for c in be.calls[n:] if c[0] == "bars_1d"]


def test_slow_source_times_out_and_next_one_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bd, "SOURCE_TIMEOUT", 0.05)
    r = run(bd.BrokerDataService(Clock(), FakeBackend(slow="longbridge")).overview("MU"))
    q = r.value["quote"]
    assert q["attempts"][0]["status"] == "TIMEOUT" and q["source"] == "ibkr"


def test_nothing_priced_is_reported_not_invented() -> None:
    be = FakeBackend(ibkr_quote={"last": None, "bid": None, "ask": None, "feed": "REALTIME"})

    async def no_yahoo(source: str, symbol: str, kind: str) -> Any:
        if source == "yahoo":
            return None
        return await FakeBackend.quote(be, source, symbol, kind)

    be.quote = no_yahoo  # type: ignore[method-assign]
    r = run(bd.BrokerDataService(Clock(), be).overview("NVDA"))
    q = r.value["quote"]
    assert q["source"] is None and q["data"] is None
    assert [a["status"] for a in q["attempts"]] == ["ERROR", "NO_DATA", "NO_DATA"]
    assert "quote" in r.value["unavailable"] and "SOME_SECTIONS_UNAVAILABLE" in r.flags


def test_index_and_symbol_rules() -> None:
    assert bd.normalise("^spx") == ("^SPX", "INDEX")
    assert bd.normalise("brk-b") == ("BRK.B", "STOCK")
    with pytest.raises(InvalidRequestError):
        bd.normalise("NVDA; DROP")
    r = run(bd.BrokerDataService(Clock(), FakeBackend()).overview("^SPX"))
    assert r.value["quote"]["attempts"][0]["source"] == "ibkr"


def test_broker_hit_kinds() -> None:
    mu = {"symbol": "MU", "sec_type": "STK", "description": "MICRON TECHNOLOGY INC",
          "currency": "USD", "derivatives": ["OPT", "WAR"], "exchange": "NASDAQ"}  # fmt: skip
    stk = broker_hit(mu, "micron")
    assert stk is not None and stk["kind"] == "STOCK" and stk["instrument_ref"] == "adhoc:MU"
    assert stk["match"] == "NAME" and stk["source"] == "ibkr" and stk["page"] == "stock"
    etf = broker_hit({"symbol": "SPY", "sec_type": "STK", "exchange": "ARCA",
         "description": "SPDR S&P 500 ETF TRUST"},
                     "SPY")  # fmt: skip
    assert etf is not None and etf["kind"] == "ETF" and etf["match"] == "CODE"
    idx = broker_hit({"symbol": "SPX", "sec_type": "IND", "exchange": "CBOE",
         "description": "S&P 500 Stock Index"},
                     "spx")  # fmt: skip
    assert idx is not None and idx["ticker"] == "^SPX" and idx["page"] == "instrument"
    brk = broker_hit(
        {
            "symbol": "BRK B",
            "sec_type": "STK",
            "description": "BERKSHIRE HATH-B",
            "exchange": "NYSE",
        },
        "brk",
    )
    assert brk is not None and brk["ticker"] == "BRK.B"
    assert broker_hit({"symbol": "ES", "sec_type": "FUT"}, "es") is None
    for venue, sym in (
        ("KALSHI", "KXNVDAA"),
        ("EBS", "NVDAUSD"),
        ("LSEETF", "NVD3"),
        ("VALUE", "X"),
    ):
        sec = "IND" if venue == "KALSHI" else "STK"
        assert broker_hit({"symbol": sym, "sec_type": sec, "exchange": venue}, "nvda") is None
    assert broker_hit({"symbol": "BRKD.OLD", "sec_type": "STK", "exchange": "NYSE"}, "brk") is None


def test_code_search_merges_broker_hits_by_name() -> None:
    async def info(code: str) -> Any:
        return None  # Yahoo does not know a company name as a code

    async def search(q: str) -> list[dict[str, Any]]:
        return [{"symbol": "MU", "sec_type": "STK", "description": "MICRON TECHNOLOGY INC",
                 "currency": "USD", "derivatives": ["OPT"], "exchange": "NASDAQ"}]  # fmt: skip

    svc = InstrumentCodeService(lambda: T0, info=info, broker_search=search)
    r = run(svc.lookup("micron technology"))
    assert [h["ticker"] for h in r.value["results"]] == ["MU"]
    assert "ibkr" in r.sources


def test_code_search_reports_a_failed_broker_search() -> None:
    async def info(code: str) -> Any:
        return {"quoteType": "EQUITY", "longName": "NVIDIA Corporation"}

    async def search(q: str) -> list[dict[str, Any]]:
        raise ConnectionError("gateway not logged in")

    r = run(InstrumentCodeService(lambda: T0, info=info, broker_search=search).lookup("NVDA"))
    assert r.value["results"][0]["source"] == "yahoo_market"
    assert any("ibkr search: ConnectionError" in e for e in r.errors)
