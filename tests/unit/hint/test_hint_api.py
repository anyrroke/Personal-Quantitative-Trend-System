"""Search + research-hint API (hint-v1). Market data come only from the Phase 9
SYNTHETIC-TEST-DATA; the SEC ticker map and ad-hoc bars are hand-made fakes; no network."""

from __future__ import annotations

import socket
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

import pytest

from pqp.api.config import ApiConfig
from pqp.api.container import build_container
from pqp.auth.models import Permission
from pqp.auth.service import create_user
from pqp.core.enums import Interval
from pqp.services.repositories import StoredBar
from pqp.services.symbol_search import SeedSymbol, SymbolSearchService
from tests.unit.phase9.conftest import (
    PASSWORD,
    Clock,
    login,
    make_auth,
    make_client,
)
from tests.unit.phase9.synthetic import DECISION_TIME, repositories


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"hint API test attempted a network connection: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    yield


@dataclass(frozen=True)
class Row:
    cik: str
    ticker: str
    title: str | None


async def sec_rows() -> Sequence[Row]:
    return [Row("0000000101", "ZZADH", "Zz Adhoc Test Corp"), Row("0000000102", "ZZS1", "Zz S1")]


def client(search: SymbolSearchService | None = None, adhoc_bars: Any = None,
           use_valuation: bool = False) -> Any:  # fmt: skip
    clk = Clock(DECISION_TIME)
    auth = make_auth(clk)
    create_user(auth, "alice", PASSWORD, frozenset(Permission))
    c = build_container(ApiConfig(app_env="test"), repositories(), auth, clk, search=search,
                        adhoc_bars=adhoc_bars, hint_use_valuation=use_valuation)  # fmt: skip
    cl = make_client(c)
    login(cl)
    return cl


def seed_search() -> SymbolSearchService:
    return SymbolSearchService([SeedSymbol("ZZS1", "Synthetic 1", 1)], sec_rows)


def test_hint_needs_login() -> None:
    clk = Clock(DECISION_TIME)
    c = make_client(build_container(ApiConfig(app_env="test"), repositories(), make_auth(clk), clk))
    assert c.get("/api/v1/hints/1").status_code == 401
    assert c.get("/api/v1/search/instruments", params={"q": "zz"}).status_code == 401


def test_search_without_a_ticker_map_is_reported_not_faked() -> None:
    r = client().get("/api/v1/search/instruments", params={"q": "zz"})
    assert r.status_code == 200
    body = r.json()
    assert body["meta"]["status"] == "INSUFFICIENT_DATA"
    assert "SYMBOL_SEARCH_NOT_CONFIGURED" in body["meta"]["flags"]
    assert body["data"]["results"] == []


def test_search_returns_seed_and_adhoc_stocks() -> None:
    r = client(seed_search()).get("/api/v1/search/instruments", params={"q": "zz"})
    assert r.status_code == 200
    rows = {x["ticker"]: x for x in r.json()["data"]["results"]}
    assert rows["ZZS1"]["instrument_ref"] == "1" and rows["ZZS1"]["in_watchlist"] is True
    assert rows["ZZADH"]["instrument_ref"] == "adhoc:ZZADH"


def test_seed_hint_is_unverified_without_valuation_and_never_buy_watch() -> None:
    c = client()
    for iid in (1, 2, 3, 4):
        r = c.get(f"/api/v1/hints/{iid}")
        assert r.status_code == 200, r.text
        body = r.json()
        data, meta = body["data"], body["meta"]
        assert data["hint"] in {"LEAN_BUY", "NEUTRAL", "LEAN_SELL", "SELL_WATCH",
                                "INSUFFICIENT_DATA"}  # fmt: skip
        assert data["status"] == "UNVERIFIED_SIGNAL" and data["rule_version"] == "hint-v1"
        assert "V" in data["missing_components"]
        assert "VALUATION_IN_DECISIONS_DISABLED" in meta["flags"]
        assert meta["trust"] == "UNVERIFIED" and meta["status"] != "OK"
        assert all(comp["name"] != "V" for comp in data["components"])
        assert "不是投资建议" in data["note"] or "not investment advice" in data["note"]


def test_seed_hint_uses_momentum_and_risk_from_the_existing_analysis() -> None:
    data = client().get("/api/v1/hints/1").json()["data"]
    names = {comp["name"] for comp in data["components"]}
    assert "M" in names and "R" in names


@pytest.mark.parametrize(("ref", "code"), [("999", 404), ("adhoc:NOPE", 404), ("abc", 422),
                                           ("adhoc:ab_c", 422)])  # fmt: skip
def test_unknown_or_malformed_refs(ref: str, code: int) -> None:
    assert client(seed_search()).get(f"/api/v1/hints/{ref}").status_code == code


def test_adhoc_hint_fetches_bars_on_demand_and_names_missing_parts() -> None:
    from tests.unit.phase9.synthetic import repositories as repos_factory

    seed_bars = repos_factory().prices.get_series(1, Interval.D1)
    assert seed_bars is not None
    calls: list[str] = []

    async def bars(ticker: str) -> tuple[Sequence[StoredBar], str]:
        calls.append(ticker)
        return seed_bars.bars, "fake-bars (TEST DATA)"

    c = client(seed_search(), bars)
    r = c.get("/api/v1/hints/adhoc:ZZADH")
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["instrument"] == {"ref": "adhoc:ZZADH", "symbol": "ZZADH",
                                  "name": "Zz Adhoc Test Corp", "adhoc": True}  # fmt: skip
    assert {"V", "O", "N"} <= set(data["missing_components"])
    assert any(comp["name"] == "M" for comp in data["components"])
    c.get("/api/v1/hints/adhoc:ZZADH")
    assert calls == ["ZZADH"]  # cached


def test_adhoc_hint_without_a_bar_source_is_insufficient_not_fabricated() -> None:
    data = client(seed_search()).get("/api/v1/hints/adhoc:ZZADH").json()["data"]
    assert data["hint"] in {"INSUFFICIENT_DATA", "SELL_WATCH"}
    assert all(comp["name"] != "M" for comp in data["components"])


def test_short_source_keeps_each_provider_once() -> None:
    from pqp.services.hints import short_source

    note = "(unofficial, delayed / end-of-day; HISTORICAL)"
    long = [f"yahoo_market {note}", f"yahoo_market {note},yahoo_market {note}; 1w from 1d"]
    assert short_source(long) == "yahoo_market"
    assert short_source(["a (x)", "b; y", "a"]) == "a,b"
    assert short_source([]) == ""


# ---- valuation opt-in (PQP_HINT_USE_VALUATION, user decision 2026-12-20) ----------------------


def test_valuation_is_off_by_default_even_where_an_input_exists() -> None:
    data, meta = (lambda b: (b["data"], b["meta"]))(client().get("/api/v1/hints/1").json())
    assert "V" in data["missing_components"]
    assert "VALUATION_IN_DECISIONS_DISABLED" in meta["flags"]


def test_valuation_opt_in_feeds_v_as_unverified() -> None:
    body = client(use_valuation=True).get("/api/v1/hints/1").json()
    data, meta = body["data"], body["meta"]
    v = [comp for comp in data["components"] if comp["name"] == "V"]
    assert len(v) == 1 and "UNVERIFIED" in v[0]["source"]
    assert -1.0 <= v[0]["x"] <= 1.0
    assert "V" not in data["missing_components"]
    assert "HINT_VALUATION_UNVERIFIED_OPT_IN" in meta["flags"]
    assert "VALUATION_IN_DECISIONS_DISABLED" not in meta["flags"]
    assert meta["trust"] == "UNVERIFIED" and data["status"] == "UNVERIFIED_SIGNAL"


def test_valuation_opt_in_without_an_input_stays_missing() -> None:
    data = client(use_valuation=True).get("/api/v1/hints/2").json()["data"]
    assert "V" in data["missing_components"]


def test_valuation_opt_in_does_not_change_the_valuation_endpoint() -> None:
    off = client().get("/api/v1/instruments/1/valuation").json()
    on = client(use_valuation=True).get("/api/v1/instruments/1/valuation").json()
    assert off["data"] == on["data"]
    assert "VALUATION_IN_DECISIONS_DISABLED" in on["meta"]["flags"]
    assert on["data"]["disabled_downstream"] is True


@pytest.mark.parametrize(("value", "on"), [("1", True), (" 1 ", True), ("", False), ("0", False),
                                           ("true", False), ("yes", False)])  # fmt: skip
def test_only_exactly_one_turns_the_opt_in_on(value: str, on: bool) -> None:
    from pqp.runtime.discovery import hint_use_valuation

    assert hint_use_valuation({"PQP_HINT_USE_VALUATION": value}) is on
    assert hint_use_valuation({}) is False


def test_adhoc_ref_of_a_watch_list_stock_uses_the_watch_list_entry() -> None:
    """#/stock/NVDA asks for adhoc:NVDA; NVDA is on the watch list -> its seed hint, not 404."""
    c = client(seed_search())
    seeded = c.get("/api/v1/hints/1").json()["data"]
    r = c.get("/api/v1/hints/adhoc:ZZS1")
    assert r.status_code == 200, r.text
    assert r.json()["data"]["hint"] == seeded["hint"]
