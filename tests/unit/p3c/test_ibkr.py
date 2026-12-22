"""Phase 3C-3: IBKR adapter - fake backend, Web API on MockTransport, TWS on a fake `ib`.
SYNTHETIC data only; no TWS / Gateway / Client Portal is contacted."""

import ast
import json
import math
import sys
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from pqp.core.enums import Interval, PriceAdjustment, ProviderState
from pqp.market_data.providers import ibkr
from pqp.market_data.providers.base import (
    BarsRequest,
    Entitlement,
    FeedType,
    TimestampBasis,
)
from pqp.market_data.providers.errors import (
    AuthenticationError,
    NotSupportedError,
    PermissionDeniedError,
    ProviderUnavailableError,
    RateLimitedError,
    SdkNotInstalledError,
    SymbolNotFoundError,
)
from tests.fakes.brokers import FakeIbkrBackend, utc
from tests.unit.p3c.helpers import NOW, no_wait, ref, run, settings

SRC = Path(__file__).resolve().parents[3] / "src/pqp/market_data/providers/ibkr.py"
AAPL = {"conid": 265598, "symbol": "AAPL", "exchange": "NASDAQ", "currency": "USD",
        "market": "US"}  # fmt: skip


def backend(**kw: Any) -> FakeIbkrBackend:
    b = FakeIbkrBackend(contracts={"AAPL": dict(AAPL)}, **kw)
    b.snapshots = {265598: {"last": "190.1", "bid": "190", "ask": "190.2", "prev_close": "189",
                            "ts": int(utc(2026, 11, 20, 15, 0, 3).timestamp() * 1000),
                            "md_type": 1, "native": {"31": "190.1"}}}  # fmt: skip
    return b


def provider(b: Any, **kw: Any) -> ibkr.IbkrProvider:
    return ibkr.IbkrProvider(settings(**kw.pop("settings", {})), backend=b, clock=lambda: NOW,
                             sleep=no_wait, **kw)  # fmt: skip


def test_quotes_carry_feed_entitlement_currency_and_exchange() -> None:
    b = backend()
    batch = run(provider(b).get_quotes((ref("AAPL", 7),)))
    (o,) = batch.observations
    assert o.quote.last_price == Decimal("190.1") and o.quote.bid == 190 and o.quote.ask
    assert o.feed is FeedType.REALTIME and o.entitlement is Entitlement.GRANTED
    assert o.currency == "USD" and o.exchange == "NASDAQ"
    assert o.timestamp_basis is TimestampBasis.VENDOR_AWARE
    assert o.latency == timedelta(seconds=2) and o.vendor_fields == {"31": "190.1"}
    assert b.connects == 1 and batch.raw[0].payload_json["backend"] == "fake"


@pytest.mark.parametrize(("row", "feed", "ent"), [
    ({"md_type": 2}, FeedType.FROZEN, Entitlement.UNKNOWN),
    ({"md_type": 3}, FeedType.DELAYED, Entitlement.DELAYED_ONLY),  # asked live, got delayed
    ({"md_type": 4}, FeedType.DELAYED_FROZEN, Entitlement.DELAYED_ONLY),
    ({"availability": "RpB"}, FeedType.REALTIME, Entitlement.GRANTED),
    ({"availability": "DPB"}, FeedType.DELAYED, Entitlement.DELAYED_ONLY),
    ({"availability": "ZPB"}, FeedType.FROZEN, Entitlement.UNKNOWN),
    ({"availability": "YPB"}, FeedType.DELAYED_FROZEN, Entitlement.DELAYED_ONLY),
    ({"availability": "N"}, FeedType.UNKNOWN, Entitlement.NOT_ENTITLED),
    ({}, FeedType.UNKNOWN, Entitlement.UNKNOWN),
])  # fmt: skip
def test_feed_type_mapping(row: dict[str, Any], feed: FeedType, ent: Entitlement) -> None:
    assert ibkr.feed_of(row, requested=1) == (feed, ent)
    if feed is FeedType.DELAYED:
        assert ibkr.feed_of(row, requested=3) == (feed, Entitlement.UNKNOWN)  # delayed asked


def test_empty_snapshot_and_missing_event_time() -> None:
    b = backend()
    b.snapshots[265598] = {"last": None, "bid": None, "ask": None}
    batch = run(provider(b).get_quotes((ref("AAPL"),)))
    assert batch.observations == () and "no market data" in batch.unavailable[0]
    b.snapshots[265598] = {"last": "1", "ts": None}
    (o,) = run(provider(b).get_quotes((ref("AAPL"),))).observations
    assert o.timestamp_basis is TimestampBasis.RECEIVED and o.latency is None
    assert o.quote.source_ts == NOW


def test_dropped_connection_is_reconnected_and_retried() -> None:
    b = backend(fail_next=[ConnectionError("socket closed")])
    p = provider(b)
    run(p.get_quotes((ref("AAPL"),)))  # resolve -> drop -> reconnect -> resolve ok
    assert b.connects == 2 and p.get_provider_health().state is ProviderState.OK


def test_connection_down_for_good_is_unreachable() -> None:
    b = backend(fail_next=[ConnectionError("down")] * 10)
    p = provider(b, reconnect_attempts=2)
    with pytest.raises(ProviderUnavailableError, match="cannot connect"):
        run(p.get_quotes((ref("AAPL"),)))
    health = p.get_provider_health()
    assert health.state is ProviderState.UNREACHABLE and health.details["connected"] is False


def test_tws_backend_without_sdk_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "ib_async", None)  # simulate the extra being absent
    p = ibkr.IbkrProvider(settings(), clock=lambda: NOW, sleep=no_wait)  # default: tws
    assert p.backend.name == "tws"
    with pytest.raises(SdkNotInstalledError, match="ib-async"):
        run(p.get_quotes((ref("AAPL"),)))
    with pytest.raises(NotSupportedError, match="ib_backend"):
        ibkr.IbkrProvider(settings(ib_backend="carrier-pigeon"))


def test_daily_and_intraday_history() -> None:
    b = backend()
    b.bars[265598] = [
        {"t": date(2026, 11, 19), "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 10},
        {"t": date(2026, 11, 20), "o": 1.5, "h": 2, "l": 1, "c": 2, "v": 20},
    ]
    series = run(provider(b).get_historical_bars(BarsRequest(
        symbol=ref("AAPL"), interval=Interval.D1, start=utc(2026, 11, 19),
        end=utc(2026, 11, 21))))  # fmt: skip
    assert [x.bar_start_ts for x in series.bars] == [
        utc(2026, 11, 19, 14, 30),
        utc(2026, 11, 20, 14, 30),
    ]
    assert series.timestamp_basis is TimestampBasis.VENDOR_SESSION_DATE
    assert series.bars[0].low == Decimal("0.5") and series.currency == "USD"
    assert b.calls[-1] == "history:265598:1d:TRADES"
    starts = [utc(2026, 11, 20, 14, 30) + timedelta(hours=i) for i in range(7)]
    b.bars[265598] = [{"t": int(t.timestamp() * 1000), "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}
                      for t in starts]  # fmt: skip
    hourly = run(provider(b).get_historical_bars(BarsRequest(
        symbol=ref("AAPL"), interval=Interval.H1, start=utc(2026, 11, 20),
        end=utc(2026, 11, 21), adjustment=PriceAdjustment.SPLIT_DIVIDEND)))  # fmt: skip
    assert hourly.bars[0].bar_start_ts == starts[0] and "bar start" in hourly.bar_time_rule
    assert b.calls[-1] == "history:265598:1h:ADJUSTED_LAST"
    with pytest.raises(NotSupportedError):
        run(provider(b).get_historical_bars(BarsRequest(
            symbol=ref("AAPL"), interval=Interval.D1, start=utc(2026, 11, 19),
            end=utc(2026, 11, 21), adjustment=PriceAdjustment.SPLIT)))  # fmt: skip


def test_identical_history_requests_are_spaced_15_seconds() -> None:
    clock = {"t": 0.0}
    waits: list[float] = []

    async def sleep(s: float) -> None:
        waits.append(s)
        clock["t"] += s

    b = backend()
    b.bars[265598] = []
    p = ibkr.IbkrProvider(settings(), backend=b, clock=lambda: NOW, sleep=sleep,
                          monotonic=lambda: clock["t"])  # fmt: skip
    req = BarsRequest(symbol=ref("AAPL"), interval=Interval.D1, start=utc(2026, 11, 19),
                      end=utc(2026, 11, 21))  # fmt: skip

    async def twice() -> None:  # one event loop per provider (limiters are loop-bound)
        await p.get_historical_bars(req)
        clock["t"] += 4
        await p.get_historical_bars(req)

    run(twice())
    assert waits and math.isclose(waits[0], 11.0)  # 15 s gap honoured, not an error


def test_history_pacing_60_per_10_minutes() -> None:
    clock = {"t": 0.0}

    async def sleep(s: float) -> None:
        clock["t"] += s

    b = backend()
    b.bars[265598] = []
    p = ibkr.IbkrProvider(settings(), backend=b, clock=lambda: NOW, sleep=sleep,
                          monotonic=lambda: clock["t"])  # fmt: skip

    async def burst() -> None:
        for i in range(61):  # distinct requests
            await p.get_historical_bars(BarsRequest(
                symbol=ref("AAPL"), interval=Interval.D1, start=utc(2026, 1, 1) + timedelta(
                    days=i), end=utc(2026, 1, 2) + timedelta(days=i)))  # fmt: skip

    run(burst())
    assert clock["t"] >= 600  # the 61st request waited for the 10-minute window


@pytest.mark.parametrize(("code", "error"), [
    (162, RateLimitedError), (354, PermissionDeniedError), (200, SymbolNotFoundError),
    (1100, ProviderUnavailableError),
])  # fmt: skip
def test_tws_error_codes(code: int, error: type[Exception]) -> None:
    assert isinstance(ibkr.map_tws_error(code, "synthetic"), error)


# ---- Web API backend on MockTransport --------------------------------------------------------


class Gateway:
    def __init__(self, authenticated: bool = True) -> None:
        self.authenticated = authenticated
        self.snapshot_calls = 0
        self.paths: list[str] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        self.paths.append(path)
        if path.endswith("/iserver/auth/status"):
            return httpx.Response(
                200, json={"authenticated": self.authenticated, "connected": True}
            )
        if path.endswith("/iserver/secdef/search"):
            return httpx.Response(200, json=[{"conid": 265598, "companyName": "ZZ APPLE"}])
        if path.endswith("/iserver/contract/265598/info"):
            return httpx.Response(
                200, json={"symbol": "AAPL", "exchange": "NASDAQ", "currency": "USD"}
            )
        if path.endswith("/iserver/marketdata/snapshot"):
            self.snapshot_calls += 1
            if self.snapshot_calls == 1:  # preflight: subscription opened, no data yet
                return httpx.Response(200, json=[{"conid": 265598}])
            return httpx.Response(
                200,
                content=json.dumps(
                    [
                        {
                            "conid": 265598,
                            "31": "C190.10",
                            "84": "190.05",
                            "86": "190.15",
                            "87": "1.2M",
                            "7741": "189.00",
                            "6509": "DPB",
                            "_updated": int(utc(2026, 11, 20, 14, 45).timestamp() * 1000),
                        }
                    ]
                ).encode(),
            )
        if path.endswith("/iserver/marketdata/history"):
            start = utc(2026, 11, 20, 14, 30)
            data = [{"t": int((start + timedelta(minutes=5 * i)).timestamp() * 1000), "o": 1.5,
                     "h": 2, "l": 1, "c": 1.75, "v": 300} for i in range(12)]  # fmt: skip
            return httpx.Response(200, json={"data": data, "symbol": "AAPL"})
        return httpx.Response(404, json={})


def web(gw: Gateway) -> ibkr.IbkrProvider:
    return ibkr.IbkrProvider(settings(ib_backend="web"), transport=httpx.MockTransport(gw),
                             clock=lambda: NOW, sleep=no_wait)  # fmt: skip


def test_web_api_snapshot_with_preflight_prefixes_and_suffixes() -> None:
    gw = Gateway()
    p = web(gw)
    (o,) = run(p.get_quotes((ref("AAPL"),))).observations
    assert gw.snapshot_calls == 2  # preflight retried once
    assert o.quote.last_price == Decimal("190.10") and o.quote.volume == Decimal(1_200_000)
    assert o.quote.prev_close == 189 and o.feed is FeedType.DELAYED
    assert o.quote.source_ts == utc(2026, 11, 20, 14, 45) and o.currency == "USD"
    assert o.vendor_fields["6509"] == "DPB"


def test_web_api_history_and_unsupported_adjustment() -> None:
    series = run(web(Gateway()).get_historical_bars(BarsRequest(
        symbol=ref("AAPL"), interval=Interval.M5, start=utc(2026, 11, 20),
        end=utc(2026, 11, 21))))  # fmt: skip
    assert len(series.bars) == 12 and series.bars[0].close == Decimal("1.75")
    assert series.bars[0].bar_start_ts == utc(2026, 11, 20, 14, 30)
    with pytest.raises(NotSupportedError, match="unadjusted"):
        run(web(Gateway()).get_historical_bars(BarsRequest(
            symbol=ref("AAPL"), interval=Interval.M5, start=utc(2026, 11, 20),
            end=utc(2026, 11, 21), adjustment=PriceAdjustment.SPLIT_DIVIDEND)))  # fmt: skip


def test_web_api_unauthenticated_session_is_not_retried() -> None:
    gw = Gateway(authenticated=False)
    p = web(gw)
    with pytest.raises(AuthenticationError, match="not authenticated"):
        run(p.get_quotes((ref("AAPL"),)))
    assert gw.paths.count("/v1/api/iserver/auth/status") == 1  # no reconnect storm


# ---- TWS backend with a fake `ib` ----------------------------------------------------------


class FakeIB:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.connected = False

    async def connectAsync(self, host: str, port: int, clientId: int, readonly: bool) -> None:
        self.calls.append(("connect", (host, port, clientId, readonly)))
        self.connected = True

    def reqMarketDataType(self, t: int) -> None:
        self.calls.append(("mdtype", t))

    def isConnected(self) -> bool:
        return self.connected

    def disconnect(self) -> None:
        self.connected = False

    async def qualifyContractsAsync(self, c: Any) -> list[Any]:
        return [
            SimpleNamespace(conId=265598, symbol=c.symbol, primaryExchange="NASDAQ", currency="USD")
        ]

    async def reqTickersAsync(self, *contracts: Any) -> list[Any]:
        return [SimpleNamespace(contract=contracts[0], last=190.5, bid=math.nan, ask=190.6,
                                bidSize=1.0, askSize=2.0, open=189.0, high=191.0, low=188.5,
                                close=189.5, volume=12345.0, time=utc(2026, 11, 20, 15, 0, 1),
                                marketDataType=3)]  # fmt: skip

    async def reqHistoricalDataAsync(self, contract: Any, **kw: Any) -> list[Any]:
        self.calls.append(("history", kw))
        return [
            SimpleNamespace(
                date=date(2026, 11, 20), open=1.0, high=2.0, low=0.5, close=1.5, volume=100.0
            )
        ]


def test_tws_backend_maps_ticker_and_bars_readonly() -> None:
    fake = FakeIB()
    tws = ibkr.IbkrTwsBackend("127.0.0.1", 7497, 1, market_data_type=3, ib_factory=lambda: fake,
                              contract_factory=lambda s, a: SimpleNamespace(symbol=s))  # fmt: skip
    p = ibkr.IbkrProvider(settings(ib_market_data_type=3), backend=tws, clock=lambda: NOW,
                          sleep=no_wait)  # fmt: skip

    async def both() -> Any:
        quotes = await p.get_quotes((ref("AAPL"),))
        bars = await p.get_historical_bars(BarsRequest(
            symbol=ref("AAPL"), interval=Interval.D1, start=utc(2026, 11, 20),
            end=utc(2026, 11, 21)))  # fmt: skip
        return quotes, bars

    batch, series = run(both())
    (o,) = batch.observations
    assert fake.calls[0] == ("connect", ("127.0.0.1", 7497, 1, True))  # readonly=True
    assert fake.calls[1] == ("mdtype", 3)
    assert o.quote.bid is None and o.quote.last_price == Decimal("190.5")  # NaN -> None
    assert o.feed is FeedType.DELAYED and o.entitlement is Entitlement.UNKNOWN  # delayed asked
    kw = fake.calls[-1][1]
    assert kw["whatToShow"] == "TRADES" and kw["formatDate"] == 2 and kw["useRTH"] is True
    assert kw["barSizeSetting"] == "1 day" and series.bars[0].close == Decimal("1.5")
    assert ibkr.tws_duration(utc(2026, 1, 1), utc(2026, 1, 1, 1)) == "3600 S"
    assert ibkr.tws_duration(utc(2025, 1, 1), utc(2026, 1, 1)) == "365 D"
    assert ibkr.tws_duration(utc(2020, 1, 1), utc(2026, 1, 1)) == "7 Y"


def test_ibkr_module_never_touches_orders_or_accounts_static() -> None:
    text = SRC.read_text()
    for word in ("placeOrder", "cancelOrder", "reqAccount", "reqPositions", "/iserver/account",
                 "/order", "whatIfOrder"):  # fmt: skip
        assert word not in text, word
    used = {n.attr for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Attribute)
            and isinstance(n.value, ast.Attribute) and n.value.attr == "_ib"}  # fmt: skip
    assert used and used <= ibkr.IbkrTwsBackend.IB_METHODS, used


def test_naive_times_are_flagged() -> None:
    b = backend()
    b.snapshots[265598]["ts"] = datetime(2026, 11, 20, 15, tzinfo=None)  # noqa: DTZ001
    (o,) = run(provider(b).get_quotes((ref("AAPL"),))).observations
    assert o.timestamp_basis is TimestampBasis.VENDOR_NAIVE_ASSUMED_UTC


def test_ticker_row_drops_nan_and_minus_one_sentinels() -> None:
    from types import SimpleNamespace

    t = SimpleNamespace(contract=SimpleNamespace(conId=416904), last=7348.54, bid=-1.0, ask=-1.0,
                        bidSize=float("nan"), askSize=-1, open=float("nan"), high=7366.67,
                        low=7316.62, close=7349.16, volume=float("nan"), time=None,
                        marketDataType=3)  # fmt: skip
    row = ibkr.ticker_to_row(t)
    assert row["bid"] is None and row["ask"] is None and row["bid_size"] is None
    assert row["ask_size"] is None and row["open"] is None and row["volume"] is None
    assert row["last"] == 7348.54 and row["prev_close"] == 7349.16 and row["md_type"] == 3


def test_contract_key_separates_an_option_from_its_underlying() -> None:
    assert ibkr.contract_key("NVDA", {}) == "NVDA"
    opt = {"sec_type": "OPT", "expiry": "20270115", "strike": 140, "right": "call"}
    assert ibkr.contract_key("NVDA", opt) == "NVDA|OPT|20270115|140|C"
    assert ibkr.contract_key("SPX", {"sec_type": "IND"}) == "SPX|IND"
