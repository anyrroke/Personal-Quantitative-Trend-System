"""GET /market/instrument/{symbol} and the runtime source wrapper. TEST DATA; no network."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from pqp.api.config import ApiConfig
from pqp.api.container import build_container
from pqp.auth.models import Permission
from pqp.auth.service import create_user
from pqp.runtime import broker_data as rb
from tests.unit.broker_data.test_broker_data import FakeBackend
from tests.unit.phase9.conftest import PASSWORD, Clock, login, make_auth, make_client
from tests.unit.phase9.synthetic import repositories

NOW = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
URL = "/api/v1/market/instrument/"


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"broker data test attempted a network connection: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    yield


def client(backend: Any = None) -> Any:
    clk = Clock(NOW)
    auth = make_auth(clk)
    create_user(auth, "alice", PASSWORD, frozenset(Permission))
    c = make_client(build_container(ApiConfig(app_env="test"), repositories(), auth, clk,
                                    broker_backend=backend))  # fmt: skip
    login(c)
    return c


def test_endpoint_not_configured_and_validation() -> None:
    c = client()
    body = c.get(URL + "NVDA").json()
    assert body["data"] is None and "BROKER_DATA_NOT_CONFIGURED" in body["meta"]["flags"]
    assert c.get(URL + "NV$DA").status_code == 422


def test_endpoint_answers_with_sources() -> None:
    body = client(FakeBackend()).get(URL + "MU").json()
    assert body["meta"]["status"] == "PARTIAL" and body["meta"]["trust"] == "UNVERIFIED"
    assert body["data"]["quote"]["source"] == "ibkr"
    assert body["data"]["quote"]["attempts"][0]["status"] == "ERROR"
    assert "DELAYED_QUOTES" in body["meta"]["flags"]


def test_vendor_spelling() -> None:
    assert rb.vendor_symbol("longbridge", "BRK.B", "STOCK") == "BRK.B.US"
    assert rb.vendor_symbol("ibkr", "BRK.B", "STOCK") == "BRK B"
    assert rb.vendor_symbol("yahoo", "BRK.B", "STOCK") == "BRK-B"
    assert rb.vendor_symbol("yahoo", "^SPX", "INDEX") == "^SPX"
    assert rb.vendor_symbol("ibkr", "^SPX", "INDEX") == "SPX"


class FakeProvider:
    """Mimics the provider contract (QuoteBatch / BarSeries / option calls). TEST DATA."""

    def __init__(self) -> None:
        self.refs: list[Any] = []

    async def get_quotes(self, refs: tuple[Any, ...]) -> Any:
        self.refs += refs
        q = SimpleNamespace(last_price=Decimal("137"), prev_close=Decimal("141.44"), open=None,
                            high=None, low=None, bid=None, ask=None, volume=Decimal("10"),
                            change_pct=None, source_ts=NOW, received_at=NOW)  # fmt: skip
        obs = SimpleNamespace(quote=q, vendor_symbol=refs[0].vendor_symbol, currency="USD",
                              exchange="NASDAQ", feed=SimpleNamespace(value="DELAYED"),
                              entitlement=SimpleNamespace(value="DELAYED_ONLY"),
                              timestamp_basis=SimpleNamespace(value="RECEIVED"))  # fmt: skip
        return SimpleNamespace(observations=(obs,), unavailable=())

    async def get_historical_bars(self, req: Any) -> Any:
        self.refs.append(req.symbol)
        b = SimpleNamespace(bar_start_ts=NOW, open=Decimal(1), high=Decimal(2), low=Decimal(0),
                            close=Decimal("1.5"), volume=Decimal(9))  # fmt: skip
        return SimpleNamespace(bars=(b,))

    async def option_expiries(self, symbol: str) -> list[date]:
        return [date(2027, 1, 15)]

    async def option_definitions(self, ref: Any) -> list[dict[str, Any]]:
        return [{"expirations": ["20261218", "20270115", "20270115"]}]

    async def search_symbols(self, q: str) -> list[dict[str, Any]]:
        return [{"symbol": "MU", "currency": "USD"}, {"symbol": "MU", "currency": "EUR"}]


def test_runtime_wrapper_shapes() -> None:
    lb, ib = FakeProvider(), FakeProvider()
    src = rb.BrokerSources({"longbridge": lb, "ibkr": ib}, clock=lambda: NOW)
    assert src.sources("quote", "STOCK") == ("longbridge", "ibkr")
    assert src.sources("quote", "INDEX") == ("ibkr",)
    q = asyncio.run(src.quote("ibkr", "BRK.B", "STOCK"))
    assert q is not None and q["last"] == 137.0 and q["feed"] == "DELAYED"
    assert ib.refs[0].vendor_symbol == "BRK B" and ib.refs[0].attributes["sec_type"] == "STK"
    rows = asyncio.run(src.bars("longbridge", "NVDA", "STOCK", "1d", 30))
    assert rows[0]["c"] == 1.5 and lb.refs[-1].vendor_symbol == "NVDA.US"
    assert asyncio.run(src.option_expiries("longbridge", "NVDA")) == ["2027-01-15"]
    assert asyncio.run(src.option_expiries("ibkr", "NVDA")) == ["2027-01-15"]  # expired dropped
    assert [r["currency"] for r in asyncio.run(src.search("micron"))] == ["USD"]


def test_build_needs_named_sources_and_longbridge_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    from pqp.core.config import Settings

    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert rb.build_providers(s, []) == {}
    assert "longbridge" not in rb.build_providers(s, ["longbridge"])  # no credentials


def test_ibkr_connect_survives_a_caller_timeout() -> None:
    """A deadline on one request must not cut the gateway handshake (TEST DOUBLE)."""

    class SlowConnect(FakeProvider):
        def __init__(self) -> None:
            super().__init__()
            self.connects, self.connected = 0, False

        async def ensure_connected(self) -> None:
            self.connects += 1
            await asyncio.sleep(0.2)
            self.connected = True

    async def scenario() -> tuple[int, bool, Any]:
        ib = SlowConnect()
        src = rb.BrokerSources({"ibkr": ib}, clock=lambda: NOW)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(src.quote("ibkr", "NVDA", "STOCK"), 0.05)
        await asyncio.sleep(0.3)  # the handshake went on in its own task
        q = await asyncio.wait_for(src.quote("ibkr", "NVDA", "STOCK"), 0.05)
        return ib.connects, ib.connected, q

    connects, connected, q = asyncio.run(scenario())
    assert connects == 1 and connected and q is not None
