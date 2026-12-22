"""SYNTHETIC fakes for the Phase 3C broker adapters (Longbridge SDK, IBKR backends, RockFlow
MCP). Every price, symbol id and timestamp is ARTIFICIAL test data; nothing here talks to a
real vendor, holds a real credential or may be written to a production table."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import httpx

# ---- Longbridge (longport.openapi look-alike) ---------------------------------------------------


class _Enum:
    def __init__(self, *names: str) -> None:
        for n in names:
            setattr(self, n, f"{type(self).__name__}.{n}")


class Period(_Enum):
    pass


class AdjustType(_Enum):
    pass


class TradeSessions(_Enum):
    pass


class SubType(_Enum):
    pass


LONGPORT_SDK = SimpleNamespace(
    Period=Period("Min_1", "Min_5", "Min_15", "Min_60", "Day", "Week", "Month"),
    AdjustType=AdjustType("NoAdjust", "ForwardAdjust"),
    TradeSessions=TradeSessions("Intraday", "All"),
    SubType=SubType("Quote"),
)


class FakeOpenApiException(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def lb_quote(symbol: str, last: str, ts: datetime, prev: str = "100", **kw: Any) -> Any:
    base = dict(symbol=symbol, last_done=Decimal(last), prev_close=Decimal(prev),
                open=Decimal(prev), high=Decimal(last), low=Decimal(prev), timestamp=ts,
                volume=1000, turnover=Decimal("100000"), trade_status="Normal")  # fmt: skip
    base.update(kw)
    return SimpleNamespace(**base)


def lb_candle(ts: datetime, o: str, h: str, low: str, c: str, v: int = 100) -> Any:
    return SimpleNamespace(open=Decimal(o), high=Decimal(h), low=Decimal(low), close=Decimal(c),
                           volume=v, turnover=Decimal(v) * Decimal(c), timestamp=ts,
                           trade_session="Intraday")  # fmt: skip


@dataclass
class FakeQuoteContext:
    quotes: dict[str, Any] = field(default_factory=dict)
    candles: list[Any] = field(default_factory=list)
    errors: list[BaseException] = field(default_factory=list)  # raised by the next calls
    calls: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)
    on_quote: Callable[[str, Any], None] | None = None
    subscribed: set[str] = field(default_factory=set)

    def _maybe_fail(self) -> None:
        if self.errors:
            raise self.errors.pop(0)

    def quote(self, symbols: list[str]) -> list[Any]:
        self.calls.append(("quote", (tuple(symbols),)))
        self._maybe_fail()
        return [self.quotes[s] for s in symbols if s in self.quotes]

    def history_candlesticks_by_date(self, symbol: str, period: Any, adjust_type: Any,
                                     start: date | None, end: date | None,
                                     trade_sessions: Any = None) -> list[Any]:  # fmt: skip
        self.calls.append(("history", (symbol, period, adjust_type, start, end, trade_sessions)))
        self._maybe_fail()
        return list(self.candles)

    def set_on_quote(self, callback: Callable[[str, Any], None]) -> None:
        self.on_quote = callback

    def subscribe(self, symbols: list[str], sub_types: list[Any]) -> None:
        self.calls.append(("subscribe", (tuple(symbols), tuple(sub_types))))
        self._maybe_fail()
        self.subscribed |= set(symbols)

    def unsubscribe(self, symbols: list[str], sub_types: list[Any]) -> None:
        self.calls.append(("unsubscribe", (tuple(symbols),)))
        self.subscribed -= set(symbols)

    def push_from_thread(self, symbol: str, push: Any) -> None:
        """Deliver a push the way the SDK does: from a foreign thread."""
        assert self.on_quote is not None
        t = threading.Thread(target=self.on_quote, args=(symbol, push))
        t.start()
        t.join()


def longbridge_factory(ctx: FakeQuoteContext) -> Callable[[Any], tuple[Any, Any]]:
    return lambda _settings: (ctx, LONGPORT_SDK)


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


def naive(*a: int) -> datetime:
    """A zone-less datetime, the way some SDK builds return times (deliberately naive)."""
    return datetime(*a, tzinfo=UTC).replace(tzinfo=None)


# ---- IBKR -----------------------------------------------------------------------------------


@dataclass
class FakeIbkrBackend:
    """In-memory IbkrBackend: contracts, snapshots and bars; can drop the connection."""

    contracts: dict[str, dict[str, Any]] = field(default_factory=dict)
    snapshots: dict[int, dict[str, Any]] = field(default_factory=dict)
    bars: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    fail_next: list[BaseException] = field(default_factory=list)
    connected: bool = False
    connects: int = 0
    calls: list[str] = field(default_factory=list)
    name: str = "fake"

    async def connect(self) -> None:
        self.connects += 1
        if self.fail_next and isinstance(self.fail_next[0], ConnectionError):
            raise self.fail_next.pop(0)
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False

    def is_connected(self) -> bool:
        return self.connected

    def _check(self) -> None:
        if self.fail_next:
            exc = self.fail_next.pop(0)
            if isinstance(exc, ConnectionError):
                self.connected = False
            raise exc

    async def resolve(self, vendor_symbol: str, attributes: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(f"resolve:{vendor_symbol}")
        self._check()
        return dict(self.contracts[vendor_symbol])

    async def snapshot(self, conids: list[int]) -> list[dict[str, Any]]:
        self.calls.append(f"snapshot:{conids}")
        self._check()
        return [dict(self.snapshots[c], conid=c) for c in conids if c in self.snapshots]

    async def history(self, conid: int, bar: str, start: datetime, end: datetime,
                      outside_rth: bool, what: str) -> list[dict[str, Any]]:  # fmt: skip
        self.calls.append(f"history:{conid}:{bar}:{what}")
        self._check()
        return list(self.bars.get(conid, []))


# ---- RockFlow MCP (JSON-RPC over HTTP) ----------------------------------------------------------

ROCKFLOW_TOOLS = [
    "search_ticker",
    "get_latest_tick",
    "get_quote",
    "get_chart",
    "get_option_expiry_dates",
    "get_option_chain",
    "get_option_quote",
    "get_better_buys",
    "get_positions",
    "get_assets",
    "get_orders",
    "get_order",
    "get_watchlist",
    "get_tradable_quantity",
    "create_order",
    "cancel_order",
    "get_exchange_rate",
    "exchange_currency",
    "get_profile",
]  # fmt: skip  - the 19 tools listed in the official RockFlow MCP page


class McpRouter:
    """httpx.MockTransport handler speaking JSON-RPC 2.0 like an MCP HTTP endpoint."""

    def __init__(self, results: dict[str, Any] | None = None, status: int = 200,
                 require_token: str | None = "ZZ-test-token") -> None:  # fmt: skip
        self.results = results or {}
        self.status = status
        self.require_token = require_token
        self.requests: list[dict[str, Any]] = []
        self.tools = list(ROCKFLOW_TOOLS)
        self.error: dict[str, Any] | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        self.requests.append(body)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "synthetic"})
        if self.require_token and request.headers.get("authorization") != (
            f"Bearer {self.require_token}"
        ):
            return httpx.Response(401, json={"error": "unauthorized"})
        rid, method = body.get("id"), body.get("method")
        if self.error is not None:
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": rid, "error": self.error})
        if method == "initialize":
            result: Any = {"protocolVersion": "2025-06-18", "serverInfo": {"name": "zz-fake"},
                           "capabilities": {"tools": {}}}  # fmt: skip
        elif method == "tools/list":
            result = {"tools": [{"name": n, "description": "synthetic"} for n in self.tools]}
        elif method == "tools/call":
            name = body["params"]["name"]
            payload = self.results.get(name, {"synthetic": True})
            result = {"content": [{"type": "text", "text": json.dumps(payload)}],
                      "isError": False}  # fmt: skip
        else:
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {"code": -32601, "message": "no method"},
                },
            )
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": rid, "result": result})
