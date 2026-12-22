"""Live valuation of any stock (cache, collecting, API, hint V). TEST DATA; no network."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from pqp.api.config import ApiConfig
from pqp.api.container import build_container
from pqp.auth.models import Permission
from pqp.auth.service import create_user
from pqp.core.financial_inputs import Consensus, FinancialsBundle, Quote
from pqp.services.live_valuation import FAILURE_TTL, LiveValuations
from tests.unit.phase6.test_dcf_inputs import MARKET, REV, facts
from tests.unit.phase9.conftest import PASSWORD, Clock, login, make_auth, make_client
from tests.unit.phase9.synthetic import repositories

NOW = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
URL = "/api/v1/valuation/"


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"valuation test attempted a network connection: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    yield


class Loader:
    """Fake SEC loader: TST has filings, ETF has none, BAD raises."""

    def __init__(self, delay: float = 0.0) -> None:
        self.calls: list[str] = []
        self.delay = delay

    async def __call__(self, symbol: str) -> FinancialsBundle:
        self.calls.append(symbol)
        await asyncio.sleep(self.delay)
        if symbol == "BAD":
            raise RuntimeError("SEC down")
        if symbol == "ETF":
            return FinancialsBundle(symbol, NOW, notes=("not in the SEC company ticker list",))
        cons = (
            None
            if symbol == "NOCONS"
            else Consensus("yahoo", NOW, target_median=42.0, analysts=12, eps_next=2.5)
        )
        pe = Quote(20.0, NOW.date(), "yahoo:SPY.trailingPE", NOW)
        return FinancialsBundle(symbol, NOW, tuple(facts(REV)), MARKET, "Test Corp", "0000000001",
                                "3674", "Semiconductors", ("sec_edgar", "test"),
                                consensus=cons, market_pe=pe)  # fmt: skip


def client(loader: Any = None) -> Any:
    clk = Clock(NOW)
    auth = make_auth(clk)
    create_user(auth, "alice", PASSWORD, frozenset(Permission))
    c = make_client(build_container(ApiConfig(app_env="test"), repositories(), auth, clk,
                                    financials=loader))  # fmt: skip
    login(c)
    return c


def test_endpoint_not_configured_and_validation() -> None:
    c = client()
    body = c.get(URL + "TST").json()
    assert body["data"] is None and "FINANCIALS_NOT_CONFIGURED" in body["meta"]["flags"]
    assert c.get(URL + "T$T").status_code == 422


def test_endpoint_values_with_the_inputs_behind_them() -> None:
    body = client(Loader()).get(URL + "tst").json()
    d = body["data"]
    assert body["meta"]["trust"] == "UNVERIFIED"
    assert {s["name"] for s in d["report"]["scenarios"]} == {"BEAR", "BASE", "BULL"}
    assert all(s["fair_value"] is not None for s in d["report"]["scenarios"])
    assert d["inputs"]["rule_version"] == "dcf-input-v1.1"
    names = {a["name"] for a in d["inputs"]["assumptions"]}
    assert {"wacc", "terminal_growth", "revenue_growth_y1_2", "operating_margin"} <= names
    assert d["inputs"]["financials"][0]["revenue"] == 1331.0
    assert d["inputs"]["company"]["industry"] == "Semiconductors"
    assert "VALUATION_UNVERIFIED: Phase 6 pending independent review" in body["meta"]["flags"]


def test_no_statements_is_said_plainly() -> None:
    body = client(Loader()).get(URL + "ETF").json()
    assert body["data"]["report"] is None
    assert "NO_FINANCIAL_STATEMENTS" in body["meta"]["flags"]
    assert body["data"]["inputs"]["notes"] == ["not in the SEC company ticker list"]


def test_cache_collecting_and_failure_retry() -> None:
    async def scenario() -> None:
        clk = Clock(NOW)
        slow = Loader(delay=0.2)
        live = LiveValuations(slow, clk)
        assert await live.ensure("TST", wait=0.01) is None  # still fetching: caller stops waiting
        assert live.collecting("TST")
        await asyncio.sleep(0.3)
        e = live.cached("TST")
        assert e is not None and e.case is not None and slow.calls == ["TST"]
        assert await live.ensure("TST") is e  # cached: no second fetch
        bad = await live.ensure("BAD")
        assert bad is not None and bad.case is None and "SEC down" in bad.bundle.notes[0]
        clk.at = NOW + FAILURE_TTL + timedelta(seconds=1)
        assert live.cached("BAD") is None  # a failure is retried after 10 minutes

    asyncio.run(scenario())


def test_hint_uses_the_live_valuation_when_opted_in() -> None:
    clk = Clock(NOW)
    auth = make_auth(clk)
    create_user(auth, "alice", PASSWORD, frozenset(Permission))
    c = make_client(build_container(ApiConfig(app_env="test"), repositories(), auth, clk,
                                    financials=Loader(), hint_use_valuation=True))  # fmt: skip
    login(c)
    body = c.get("/api/v1/hints/1").json()
    flags = body["meta"]["flags"]
    assert "HINT_VALUATION_UNVERIFIED_OPT_IN" in flags
    names = {x["name"] for x in body["data"]["components"]}
    assert "V" in names and "V" not in body["data"]["missing_components"]


def test_hint_v_is_the_street_median_score() -> None:
    loader = Loader()
    c = client(loader)
    body = c.get(URL + "TST").json()
    st = body["data"]["street"]
    assert st["central"] is not None and st["score"] is not None
    assert {m["name"] for m in st["methods"] if m["value"] is not None} >= {
        "analyst_target", "forward_pe_market"}  # fmt: skip
    no = c.get(URL + "NOCONS").json()["data"]["street"]
    assert "NO_ANALYST_CONSENSUS" in no["flags"]
