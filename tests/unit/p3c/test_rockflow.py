"""Phase 3C-4: RockFlow MCP adapter - read-only gateway on a FAKE MCP server (MockTransport).
No real RockFlow endpoint, account or OAuth flow is touched; the token is synthetic."""

import ast
import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from pqp.core.enums import Interval, PriceAdjustment, ProviderState
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.providers import rockflow as rf
from pqp.market_data.providers.base import FeedType, TimestampBasis
from pqp.market_data.providers.errors import (
    AuthenticationError,
    DataFormatError,
    NotSupportedError,
    ProviderUnavailableError,
)
from tests.fakes.brokers import ROCKFLOW_TOOLS, McpRouter, utc
from tests.unit.p3c.helpers import NOW, no_wait, ref, run, settings

SRC = Path(__file__).resolve().parents[3] / "src/pqp/market_data/providers/rockflow.py"
TOKEN = "ZZ-test-token"  # synthetic


async def token() -> str:
    return TOKEN


TICK = {"symbol": "AAPL", "price": "190.25", "prevClose": "189.00", "open": "189.5",
        "high": "191", "low": "188.9", "volume": 123456, "currency": "USD",
        "timestamp": int(utc(2026, 11, 20, 15, 0, 2).timestamp() * 1000)}  # fmt: skip


def provider(router: McpRouter, **kw: Any) -> rf.RockFlowProvider:
    return rf.RockFlowProvider(settings(), token_provider=kw.pop("token_provider", token),
                               transport=httpx.MockTransport(router), clock=lambda: NOW,
                               sleep=no_wait, **kw)  # fmt: skip


def test_unauthorized_by_default_and_nothing_is_sent() -> None:
    router = McpRouter()
    p = rf.RockFlowProvider(settings(), transport=httpx.MockTransport(router), clock=lambda: NOW)
    with pytest.raises(MissingCredentialsError, match="not authorized"):
        run(p.get_quotes((ref("AAPL"),)))
    health = run(p.verify())
    assert health.state is ProviderState.MISSING_CREDENTIALS and router.requests == []
    assert not hasattr(settings(), "rockflow_access_token")  # no token setting exists


def test_latest_tick_is_normalized_and_native_kept() -> None:
    router = McpRouter(results={"get_latest_tick": TICK})
    p = provider(router)
    batch = run(p.get_quotes((ref("AAPL", 5, market="US"),)))
    (o,) = batch.observations
    assert o.quote.last_price == Decimal("190.25") and o.quote.change == Decimal("1.25")
    assert o.currency == "USD" and o.feed is FeedType.UNKNOWN  # undocumented -> never REALTIME
    assert o.timestamp_basis is TimestampBasis.VENDOR_AWARE
    assert o.latency == timedelta(seconds=3) and o.vendor_fields["price"] == "190.25"
    methods = [r["method"] for r in router.requests]
    assert methods == ["initialize", "tools/call"]  # initialize happens before any tool
    assert router.requests[1]["params"]["name"] == "get_latest_tick"
    assert TOKEN not in json.dumps(batch.raw[0].model_dump(mode="json"))  # token never enveloped


def test_chart_daily_and_intraday() -> None:
    days = [
        {"t": "2026-11-19", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 10},
        {"t": "2026-11-20", "o": 1.5, "h": 2, "l": 1, "c": 2, "v": 20},
    ]
    p = provider(McpRouter(results={"get_chart": {"data": days}}))
    from pqp.market_data.providers.base import BarsRequest

    series = run(p.get_historical_bars(BarsRequest(
        symbol=ref("AAPL"), interval=Interval.D1, start=utc(2026, 11, 19),
        end=utc(2026, 11, 21))))  # fmt: skip
    assert [b.bar_start_ts for b in series.bars] == [
        utc(2026, 11, 19, 14, 30),
        utc(2026, 11, 20, 14, 30),
    ]
    assert series.timestamp_basis is TimestampBasis.VENDOR_SESSION_DATE
    start = utc(2026, 11, 20, 14, 30)
    intraday = [{"time": (start + timedelta(minutes=15 * i)).isoformat(), "open": 1, "high": 1,
                 "low": 1, "close": 1, "volume": 1} for i in range(8)]  # fmt: skip
    p2 = provider(McpRouter(results={"get_chart": {"candles": intraday}}))
    s2 = run(p2.get_historical_bars(BarsRequest(
        symbol=ref("AAPL"), interval=Interval.M15, start=utc(2026, 11, 20),
        end=utc(2026, 11, 21))))  # fmt: skip
    assert s2.bars[0].bar_start_ts == start and "bar start" in s2.bar_time_rule
    with pytest.raises(NotSupportedError, match="undocumented"):
        run(p2.get_historical_bars(BarsRequest(
            symbol=ref("AAPL"), interval=Interval.D1, start=utc(2026, 11, 19),
            end=utc(2026, 11, 21), adjustment=PriceAdjustment.SPLIT_DIVIDEND)))  # fmt: skip


@pytest.mark.parametrize("tool", ["create_order", "cancel_order", "exchange_currency",
                                  "get_positions", "get_assets", "get_better_buys",
                                  "transfer_everything"])  # fmt: skip
def test_non_whitelisted_tools_are_refused_before_any_request(tool: str) -> None:
    router = McpRouter()
    client = rf.McpHttpClient("https://mcp.example.invalid", token,
                              transport=httpx.MockTransport(router))  # fmt: skip
    gateway = rf.ReadOnlyToolGateway(client)
    with pytest.raises(rf.ForbiddenToolError, match="nothing was sent"):
        run(gateway._call(tool, {}))
    assert router.requests == [] and gateway.refused == [tool]


def test_whitelist_and_denylist_cover_the_official_tool_list() -> None:
    assert not rf.READ_ONLY_TOOLS & rf.FORBIDDEN_TOOLS
    assert set(ROCKFLOW_TOOLS) == rf.READ_ONLY_TOOLS | rf.FORBIDDEN_TOOLS
    assert len(ROCKFLOW_TOOLS) == 19 and len(rf.READ_ONLY_TOOLS) == 7
    assert {"create_order", "cancel_order", "exchange_currency"} <= rf.FORBIDDEN_TOOLS


def test_tool_audit_refuses_unknown_tools() -> None:
    router = McpRouter()
    router.tools.append("withdraw_funds")
    client = rf.McpHttpClient("https://mcp.example.invalid", token,
                              transport=httpx.MockTransport(router))  # fmt: skip
    audit = run(rf.ReadOnlyToolGateway(client).audit_tools())
    assert len(audit["allowed"]) == 7 and "create_order" in audit["forbidden"]
    assert audit["unknown_refused"] == ["withdraw_funds"]


def test_trading_capability_is_not_reachable_from_the_provider_layer() -> None:
    p = provider(McpRouter())
    public = {n for n in dir(p) if not n.startswith("_")}
    assert not {n for n in public if "order" in n or "call" in n or "client" in n
                or "exchange" in n or "position" in n}  # fmt: skip
    gateway = p._gateway
    assert not [n for n in dir(gateway) if n in ("client", "call_tool", "_client")]
    tree = ast.parse(SRC.read_text())
    literals = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
                and n.value in ("create_order", "cancel_order", "exchange_currency")]  # fmt: skip
    assert sorted(literals) == ["cancel_order", "create_order", "exchange_currency"]  # deny list


@pytest.mark.parametrize(("router_kw", "error"), [
    ({"status": 401}, AuthenticationError),
    ({"status": 503}, ProviderUnavailableError),
    ({"require_token": "another-token"}, AuthenticationError),
])  # fmt: skip
def test_http_errors(router_kw: dict[str, Any], error: type[Exception]) -> None:
    p = provider(McpRouter(**router_kw))
    with pytest.raises(error):
        run(p.get_quotes((ref("AAPL"),)))
    assert p.get_provider_health().state is not ProviderState.OK


def test_json_rpc_and_tool_errors() -> None:
    router = McpRouter()
    router.error = {"code": -32002, "message": "synthetic failure"}
    with pytest.raises(DataFormatError, match="-32002"):
        run(provider(router).get_quotes((ref("AAPL"),)))

    def tool_error(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        result = ({"protocolVersion": "x"} if body["method"] == "initialize"
                  else {"content": [], "isError": True})  # fmt: skip
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    p = rf.RockFlowProvider(
        settings(),
        token_provider=token,
        transport=httpx.MockTransport(tool_error),
        clock=lambda: NOW,
    )
    with pytest.raises(DataFormatError, match="tool reported an error"):
        run(p.get_quotes((ref("AAPL"),)))


def test_streamable_http_sse_response_and_session_id() -> None:
    seen_sessions: list[str | None] = []

    def sse(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen_sessions.append(req.headers.get("mcp-session-id"))
        result: Any = ({"protocolVersion": "x"} if body["method"] == "initialize" else
                       {"content": [{"type": "text", "text": json.dumps(TICK)}]})  # fmt: skip
        event = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result})
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream", "mcp-session-id": "zz-session-1"},
            content=f"event: message\ndata: {event}\n\n".encode(),
        )

    p = rf.RockFlowProvider(
        settings(), token_provider=token, transport=httpx.MockTransport(sse), clock=lambda: NOW
    )
    (o,) = run(p.get_quotes((ref("AAPL"),))).observations
    assert o.quote.last_price == Decimal("190.25")
    assert seen_sessions == [None, "zz-session-1"]  # session id propagated after initialize


def test_missing_price_is_reported_not_invented() -> None:
    p = provider(McpRouter(results={"get_latest_tick": {"symbol": "AAPL"}}))
    batch = run(p.get_quotes((ref("AAPL"),)))
    assert batch.observations == () and "no price" in batch.unavailable[0]


def test_naive_iso_time_is_flagged() -> None:
    tick = dict(TICK, timestamp=datetime(2026, 11, 20, 15).isoformat())  # noqa: DTZ001
    (o,) = run(provider(McpRouter(results={"get_latest_tick": tick})).get_quotes(
        (ref("AAPL"),))).observations  # fmt: skip
    assert o.timestamp_basis is TimestampBasis.VENDOR_NAIVE_ASSUMED_UTC


# ---- review 2026-12-04: argument / response validation ----------------------------------------


@pytest.mark.parametrize(("tool", "args"), [
    ("get_quote", {"symbol": "AAPL; create_order"}),
    ("get_quote", {"symbol": ""}),
    ("get_quote", {"symbol": "AAPL", "side": "BUY"}),  # extra argument
    ("get_quote", {}),  # missing argument
    ("search_ticker", {"query": "a\nb"}),
    ("get_chart", {"symbol": "AAPL", "interval": "1s", "start": "2026-01-01", "end": "2026-01-02"}),
    ("get_chart", {"symbol": "AAPL", "interval": "1d", "start": "2026-02-01", "end": "2026-01-01"}),
    ("get_option_chain", {"symbol": "AAPL", "expiry": "2026-13-40"}),
])  # fmt: skip
def test_malformed_arguments_are_refused_before_any_request(
    tool: str, args: dict[str, Any]
) -> None:
    router = McpRouter()
    gateway = rf.ReadOnlyToolGateway(rf.McpHttpClient(
        "https://mcp.example.invalid", token, transport=httpx.MockTransport(router)))  # fmt: skip
    with pytest.raises(rf.ForbiddenToolError, match="nothing was sent"):
        run(gateway._call(tool, args))
    assert router.requests == [] and gateway.refused == [tool]


def test_every_whitelisted_tool_has_argument_rules() -> None:
    assert set(rf.ARGUMENT_RULES) == rf.READ_ONLY_TOOLS


def test_a_response_to_another_request_is_rejected() -> None:
    def wrong_id(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 999, "result": {}})

    client = rf.McpHttpClient("https://mcp.example.invalid", token,
                              transport=httpx.MockTransport(wrong_id), sleep=no_wait)  # fmt: skip
    with pytest.raises(DataFormatError, match="does not answer this request"):
        run(client.initialize())
