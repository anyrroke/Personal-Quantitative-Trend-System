"""RockFlow MCP market data adapter - READ-ONLY GATEWAY, real connection NOT authorized.

RockFlow is not a market data API: it is an MCP server (JSON-RPC 2.0 over HTTP, endpoint
https://mcp.rockflow.ai, OAuth 2.1) whose 19 tools include quotes AND accounts, orders,
trading and currency exchange. Per the official MCP page there is NO read-only scope: a
token authorizes every tool. Consequences implemented here:

* The adapter talks to the server only through `ReadOnlyToolGateway`, which refuses - before
  any network I/O - every tool outside READ_ONLY_TOOLS (deny by default; unknown tools are
  refused too). The provider layer never receives the raw MCP client or a generic call.
* This is a CLIENT-SIDE restriction. It does not make the token read-only on the server: a
  leaked token still trades. Therefore no token is read from settings / environment, no
  OAuth flow exists in this code base, and a real connection requires an explicitly injected
  token provider in a separately approved, isolated process (see the Phase 3C assessment).
* Tool payload shapes are not documented publicly: results are parsed tolerantly, the native
  JSON is kept verbatim (vendor_fields / raw envelopes), and the feed type stays UNKNOWN.
* RockFlow is not a row of ref.data_sources (adding one needs a migration), so it is not in
  config/providers.yaml and cannot be enabled through ProviderRegistry in Phase 3C.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from pqp.calendar import get_calendar
from pqp.core.config import Settings
from pqp.core.enums import AssetType, Interval, PriceAdjustment, ProviderState, VerificationStatus
from pqp.core.errors import MissingCredentialsError
from pqp.core.models import Bar, Quote
from pqp.market_data.http_client import JsonHttpClient, RateLimiter, Sleep
from pqp.market_data.providers.base import (
    MARKET_CALENDARS,
    BarSeries,
    BarsRequest,
    Capability,
    CapabilitySpec,
    Entitlement,
    FeedType,
    Latency,
    MarketDataSource,
    MarketStatus,
    ProviderDescriptor,
    ProviderHealth,
    QuoteBatch,
    QuoteObservation,
    RawEnvelope,
    SymbolRef,
    TimestampBasis,
    calendar_market_status,
    classify_bar_stamping,
    session_date_of,
)
from pqp.market_data.providers.config import RateLimit, RetryPolicy
from pqp.market_data.providers.errors import (
    DataFormatError,
    NotSupportedError,
    PermissionDeniedError,
    ProviderError,
)
from pqp.market_data.resilience import HealthTracker

CODE = "rockflow"
PROTOCOL_VERSION = "2025-06-18"
ACCEPT = "application/json, text/event-stream"  # MCP streamable HTTP
# Market data tools from the official tool list (Quotes 4 + Options 3). get_better_buys is a
# short-put suggestion (a trading idea), so it is NOT treated as market data.
READ_ONLY_TOOLS = frozenset({
    "search_ticker", "get_latest_tick", "get_quote", "get_chart",
    "get_option_expiry_dates", "get_option_chain", "get_option_quote",
})  # fmt: skip
# Everything else the official page lists; refused here (and anything not on either list).
FORBIDDEN_TOOLS = frozenset({
    "create_order", "cancel_order", "exchange_currency",            # trading / money movement
    "get_positions", "get_assets", "get_orders", "get_order",        # account data
    "get_watchlist", "get_tradable_quantity", "get_profile", "get_exchange_rate",
    "get_better_buys",
})  # fmt: skip
MARKET_CURRENCY: Mapping[str, str] = {"US": "USD", "HK": "HKD"}
CHART_INTERVALS: Mapping[Interval, str] = {  # UNVERIFIED argument values (no public schema)
    Interval.M1: "1m", Interval.M5: "5m", Interval.M15: "15m", Interval.H1: "1h",
    Interval.D1: "1d", Interval.W1: "1w", Interval.MO1: "1M",
}  # fmt: skip

TokenProvider = Callable[[], Awaitable[str | None]]

# Argument validation (review 2026-12-04), checked with the whitelist BEFORE any I/O: every
# whitelisted tool has a fixed argument set; unknown / missing / malformed arguments are refused.
_SYMBOL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-]{0,31}")
_CONTRACT = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:\-]{0,63}")
_QUERY = re.compile(r"[^\x00-\x1f\x7f]{1,64}")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _iso_date(v: object) -> bool:
    if not (isinstance(v, str) and _ISO_DATE.fullmatch(v)):
        return False
    try:
        date.fromisoformat(v)
    except ValueError:
        return False
    return True


def _matches(rx: re.Pattern[str]) -> Callable[[object], bool]:
    return lambda v: isinstance(v, str) and rx.fullmatch(v) is not None


ARGUMENT_RULES: Mapping[str, Mapping[str, Callable[[object], bool]]] = {
    "search_ticker": {"query": _matches(_QUERY)},
    "get_latest_tick": {"symbol": _matches(_SYMBOL)},
    "get_quote": {"symbol": _matches(_SYMBOL)},
    "get_chart": {"symbol": _matches(_SYMBOL),
                  "interval": lambda v: v in set(CHART_INTERVALS.values()),
                  "start": _iso_date, "end": _iso_date},
    "get_option_expiry_dates": {"symbol": _matches(_SYMBOL)},
    "get_option_chain": {"symbol": _matches(_SYMBOL), "expiry": _iso_date},
    "get_option_quote": {"symbol": _matches(_CONTRACT)},
}  # fmt: skip


def check_arguments(name: str, arguments: Mapping[str, Any]) -> None:
    rules = ARGUMENT_RULES[name]
    if set(arguments) != set(rules):
        raise ForbiddenToolError(CODE, f"tool {name!r}: arguments must be exactly "
                                       f"{sorted(rules)}; nothing was sent")  # fmt: skip
    bad = sorted(k for k, ok in rules.items() if not ok(arguments[k]))
    if bad:
        raise ForbiddenToolError(CODE, f"tool {name!r}: invalid argument(s) {bad}; "
                                       "nothing was sent")  # fmt: skip
    if name == "get_chart" and arguments["start"] > arguments["end"]:
        raise ForbiddenToolError(CODE, "tool 'get_chart': start after end; nothing was sent")


class ForbiddenToolError(PermissionDeniedError):
    """A tool outside the read-only whitelist was requested; nothing was sent."""


async def _not_authorized() -> str | None:
    raise MissingCredentialsError("RockFlow MCP (real connection not authorized in Phase 3C)",
                                  ["<isolated token provider - requires approval>"])  # fmt: skip


class McpHttpClient:
    """Minimal MCP client: initialize / tools/list / tools/call over HTTP POST (JSON-RPC 2.0).
    Holds the bearer token only in memory per request; it is never logged or enveloped."""

    def __init__(self, url: str, token_provider: TokenProvider, *,
                 transport: httpx.AsyncBaseTransport | None = None,
                 limiter: RateLimiter | None = None, retry: RetryPolicy | None = None,
                 timeout_s: float = 30.0, clock: Callable[[], datetime] | None = None,
                 sleep: Sleep = asyncio.sleep) -> None:  # fmt: skip
        self.url = url
        self._token = token_provider
        self._http = JsonHttpClient(CODE, transport=transport, limiter=limiter, retry=retry,
                                    timeout_s=timeout_s, clock=clock, sleep=sleep,
                                    headers={"Accept": ACCEPT})  # fmt: skip
        self._ids = itertools.count(1)
        self.session_id: str | None = None
        self.initialized = False

    async def _rpc(self, method: str, params: dict[str, Any]) -> tuple[Any, RawEnvelope]:
        token = await self._token()
        if not token:
            raise MissingCredentialsError("RockFlow MCP", ["<isolated token provider>"])
        headers = {"Authorization": f"Bearer {token}", "MCP-Protocol-Version": PROTOCOL_VERSION}
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        body = {"jsonrpc": "2.0", "id": next(self._ids), "method": method, "params": params}
        payload, raw = await self._http.post_json(self.url, method, body, headers=headers)
        sid = self._http.last_headers.get("mcp-session-id")
        if sid:
            self.session_id = sid
        if not isinstance(payload, dict):
            raise DataFormatError(CODE, f"{method}: response is not a JSON-RPC object")
        if payload.get("jsonrpc") != "2.0" or payload.get("id") != body["id"]:
            raise DataFormatError(CODE, f"{method}: response does not answer this request")
        if "error" in payload:
            err = payload["error"] if isinstance(payload["error"], dict) else {}
            raise DataFormatError(CODE, f"{method}: JSON-RPC error {err.get('code')}: "
                                        f"{str(err.get('message'))[:200]}")  # fmt: skip
        return payload.get("result"), raw

    async def initialize(self) -> dict[str, Any]:
        result, _ = await self._rpc("initialize", {
            "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": {"name": "pqp-readonly-gateway", "version": "0.1"}})  # fmt: skip
        self.initialized = True
        return result if isinstance(result, dict) else {}

    async def list_tools(self) -> list[str]:
        result, _ = await self._rpc("tools/list", {})
        tools = result.get("tools", []) if isinstance(result, dict) else []
        return [str(t.get("name")) for t in tools if isinstance(t, dict)]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[Any, RawEnvelope]:
        result, raw = await self._rpc("tools/call", {"name": name, "arguments": arguments})
        if not isinstance(result, dict):
            raise DataFormatError(CODE, f"{name}: tool result is not an object")
        if result.get("isError"):
            raise DataFormatError(CODE, f"{name}: tool reported an error")
        if "structuredContent" in result:
            return result["structuredContent"], raw
        texts = [c.get("text") for c in result.get("content", [])
                 if isinstance(c, dict) and c.get("type") == "text"]  # fmt: skip
        if not texts or not isinstance(texts[0], str):
            return None, raw
        try:
            return json.loads(texts[0], parse_float=Decimal), raw
        except ValueError:
            return {"text": texts[0]}, raw


class ReadOnlyToolGateway:
    """The ONLY path from PQP to RockFlow. Deny-by-default whitelist checked before I/O."""

    def __init__(self, client: McpHttpClient) -> None:
        self.__client = client  # name-mangled: not reachable as a public attribute
        self.refused: list[str] = []

    async def _call(self, name: str, arguments: dict[str, Any]) -> tuple[Any, RawEnvelope]:
        if name not in READ_ONLY_TOOLS:
            self.refused.append(name)
            raise ForbiddenToolError(CODE, f"tool {name!r} is not on the read-only whitelist; "
                                           "nothing was sent")  # fmt: skip
        try:
            check_arguments(name, arguments)
        except ForbiddenToolError:
            self.refused.append(name)
            raise
        if not self.__client.initialized:
            await self.__client.initialize()
        return await self.__client.call_tool(name, arguments)

    async def audit_tools(self) -> dict[str, list[str]]:
        """Classify what the server offers. Anything not whitelisted stays unreachable."""
        if not self.__client.initialized:
            await self.__client.initialize()
        names = await self.__client.list_tools()
        return {
            "allowed": sorted(n for n in names if n in READ_ONLY_TOOLS),
            "forbidden": sorted(n for n in names if n in FORBIDDEN_TOOLS),
            "unknown_refused": sorted(n for n in names
                                      if n not in READ_ONLY_TOOLS | FORBIDDEN_TOOLS),
        }  # fmt: skip

    async def search_ticker(self, query: str) -> tuple[Any, RawEnvelope]:
        return await self._call("search_ticker", {"query": query})

    async def latest_tick(self, symbol: str) -> tuple[Any, RawEnvelope]:
        return await self._call("get_latest_tick", {"symbol": symbol})

    async def quote(self, symbol: str) -> tuple[Any, RawEnvelope]:
        return await self._call("get_quote", {"symbol": symbol})

    async def chart(self, symbol: str, interval: str, start: date,
                    end: date) -> tuple[Any, RawEnvelope]:  # fmt: skip
        return await self._call("get_chart", {"symbol": symbol, "interval": interval,
                                              "start": start.isoformat(),
                                              "end": end.isoformat()})  # fmt: skip

    async def option_expiry_dates(self, symbol: str) -> tuple[Any, RawEnvelope]:
        return await self._call("get_option_expiry_dates", {"symbol": symbol})

    async def option_chain(self, symbol: str, expiry: str) -> tuple[Any, RawEnvelope]:
        return await self._call("get_option_chain", {"symbol": symbol, "expiry": expiry})

    async def option_quote(self, contract: str) -> tuple[Any, RawEnvelope]:
        return await self._call("get_option_quote", {"symbol": contract})


# ---- tolerant parsing --------------------------------------------------------------------------


def _pick(d: Mapping[str, Any], *names: str) -> Any:
    for n in names:
        if n in d and d[n] not in (None, ""):
            return d[n]
    return None


def _dec(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        out = Decimal(str(value))
    except InvalidOperation:
        return None
    return out if out.is_finite() else None


def _ts(value: Any) -> tuple[datetime | None, TimestampBasis]:
    if value is None:
        return None, TimestampBasis.RECEIVED
    if isinstance(value, (int, float, Decimal)):
        n = float(value)
        return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, UTC), TimestampBasis.VENDOR_AWARE
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise DataFormatError(CODE, f"bad timestamp {value!r}") from None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC), TimestampBasis.VENDOR_NAIVE_ASSUMED_UTC
    return parsed.astimezone(UTC), TimestampBasis.VENDOR_AWARE


def _unwrap(payload: Any, *keys: str) -> Any:
    if isinstance(payload, dict):
        for k in keys:
            if k in payload:
                return payload[k]
    return payload


class RockFlowProvider(MarketDataSource):
    descriptor = ProviderDescriptor(
        code=CODE,
        display_name="RockFlow MCP (read-only whitelist; real connection not authorized)",
        capabilities=(
            CapabilitySpec(
                Capability.QUOTE_SNAPSHOT,
                asset_types=frozenset({AssetType.STOCK, AssetType.ETF}),
                latency=Latency.UNKNOWN,
                notes="US / HK; get_latest_tick, get_quote",
            ),
            CapabilitySpec(
                Capability.HISTORICAL_BARS,
                asset_types=frozenset({AssetType.STOCK, AssetType.ETF}),
                intervals=frozenset(CHART_INTERVALS),
                latency=Latency.UNKNOWN,
                max_history={i: None for i in CHART_INTERVALS},
                notes="get_chart, up to 5 years (official page); adjustment basis undocumented",
            ),
        ),
        credentials=(),  # deliberately none: a RockFlow token must not live in Settings
    )

    def __init__(self, settings: Settings, *, gateway: ReadOnlyToolGateway | None = None,
                 token_provider: TokenProvider = _not_authorized,
                 transport: httpx.AsyncBaseTransport | None = None,
                 rate_limiter: RateLimiter | None = None, limits: Sequence[RateLimit] = (),
                 retry: RetryPolicy | None = None, clock: Callable[[], datetime] | None = None,
                 sleep: Sleep = asyncio.sleep) -> None:  # fmt: skip
        super().__init__(settings)
        self._clock = clock or (lambda: datetime.now(UTC))
        limiter = rate_limiter or (RateLimiter(limits) if limits else None)
        self._gateway = gateway or ReadOnlyToolGateway(McpHttpClient(
            settings.rockflow_mcp_url, token_provider, transport=transport, limiter=limiter,
            retry=retry, clock=self._clock, sleep=sleep))  # fmt: skip
        self.health = HealthTracker(CODE)

    def now(self) -> datetime:
        return self._clock()

    async def _guard(self, call: Awaitable[tuple[Any, RawEnvelope]]) -> tuple[Any, RawEnvelope]:
        try:
            out = await call
        except (ProviderError, MissingCredentialsError) as exc:
            self.health.failure(self.now(), exc)
            raise
        self.health.success(self.now())
        return out

    @staticmethod
    def _market(ref: SymbolRef) -> str:
        return str(ref.attributes.get("market", "US")).upper()

    # ---- quotes ------------------------------------------------------------------------------

    async def get_quotes(self, symbols: tuple[SymbolRef, ...]) -> QuoteBatch:
        observations: list[QuoteObservation] = []
        raws: list[RawEnvelope] = []
        missing: list[str] = []
        for ref in symbols:
            payload, raw = await self._guard(self._gateway.latest_tick(ref.vendor_symbol))
            raws.append(raw)
            row = _unwrap(payload, "data", "tick", "quote")
            if not isinstance(row, dict) or _pick(row, "price", "last", "lastPrice",
                                                  "last_price") is None:  # fmt: skip
                missing.append(f"{ref.vendor_symbol}: no price in get_latest_tick result")
                continue
            observations.append(self._observation(ref, row))
        return QuoteBatch(tuple(observations), tuple(raws), tuple(missing))

    def _observation(self, ref: SymbolRef, row: dict[str, Any]) -> QuoteObservation:
        received = self.now()
        ts, basis = _ts(_pick(row, "timestamp", "time", "ts", "updated_at"))
        if ts is None:
            ts = received
        last = _dec(_pick(row, "price", "last", "lastPrice", "last_price"))
        prev = _dec(_pick(row, "prevClose", "prev_close", "preClose", "previous_close"))
        change = last - prev if last is not None and prev is not None else None
        quote = Quote(source=CODE, source_ts=ts, received_at=received,
                      instrument_id=ref.instrument_id, last_price=last,
                      open=_dec(_pick(row, "open")), high=_dec(_pick(row, "high")),
                      low=_dec(_pick(row, "low")), prev_close=prev,
                      bid=_dec(_pick(row, "bid", "bidPrice")),
                      ask=_dec(_pick(row, "ask", "askPrice")),
                      volume=_dec(_pick(row, "volume")), change=change)  # fmt: skip
        market = self._market(ref)
        currency = _pick(row, "currency") or MARKET_CURRENCY.get(market)
        return QuoteObservation(quote, ref.vendor_symbol, currency,
                                _pick(row, "exchange", "market") or market, FeedType.UNKNOWN,
                                Entitlement.UNKNOWN, basis, dict(row))  # fmt: skip

    # ---- bars --------------------------------------------------------------------------------

    async def get_historical_bars(self, request: BarsRequest) -> BarSeries:
        if request.interval not in CHART_INTERVALS:
            raise NotSupportedError(CODE, f"interval {request.interval} not offered")
        if request.adjustment is not PriceAdjustment.NONE:
            raise NotSupportedError(CODE, "get_chart adjustment basis is undocumented; only "
                                          "requests for unadjusted data are accepted")  # fmt: skip
        ref = request.symbol
        market = self._market(ref)
        payload, raw = await self._guard(self._gateway.chart(
            ref.vendor_symbol, CHART_INTERVALS[request.interval], request.start.date(),
            request.end.date()))  # fmt: skip
        rows = _unwrap(payload, "data", "candles", "bars", "items")
        if not isinstance(rows, list):
            raise DataFormatError(CODE, "get_chart result holds no candle list")
        code = MARKET_CALENDARS.get(market)
        cal = get_calendar(code) if code else None
        received = self.now()
        parsed = [(r, *_ts(_pick(r, "t", "time", "timestamp", "date"))) for r in rows
                  if isinstance(r, dict)]  # fmt: skip
        basis = (TimestampBasis.VENDOR_NAIVE_ASSUMED_UTC
                 if any(b is TimestampBasis.VENDOR_NAIVE_ASSUMED_UTC for _, _, b in parsed)
                 else TimestampBasis.VENDOR_AWARE)  # fmt: skip
        if request.interval.is_intraday:
            known = [t for _, t, _ in parsed if t is not None]
            shift, rule = classify_bar_stamping(request.interval, known, cal,
                                                request.extended_hours)  # fmt: skip
            starts = [t - shift if t else None for _, t, _ in parsed]
        else:
            if cal is None:
                raise NotSupportedError(CODE, f"no calendar for market {market}")
            starts = []
            for r, _, _ in parsed:
                day = session_date_of(_pick(r, "t", "time", "timestamp", "date"), cal)
                starts.append(cal.period_bar_start(request.interval, day) if day else None)
            basis = TimestampBasis.VENDOR_SESSION_DATE
            rule = "daily+: vendor time -> session date -> calendar regular open"
        bars = []
        for (r, _, _), start in zip(parsed, starts, strict=True):
            if start is None or not (request.start <= start < request.end):
                continue
            bars.append(Bar(source=CODE, source_ts=start, received_at=received,
                            instrument_id=ref.instrument_id, interval=request.interval,
                            bar_start_ts=start, open=_dec(_pick(r, "o", "open")),
                            high=_dec(_pick(r, "h", "high")), low=_dec(_pick(r, "l", "low")),
                            close=_dec(_pick(r, "c", "close")),
                            volume=_dec(_pick(r, "v", "volume"))))  # fmt: skip
        return BarSeries(CODE, ref.instrument_id, ref.vendor_symbol, request.interval,
                         PriceAdjustment.NONE, MARKET_CURRENCY.get(market), FeedType.HISTORICAL,
                         basis, rule, tuple(bars), (raw,))  # fmt: skip

    # ---- options (raw, for Phase 5 Options Intelligence; not normalized yet) ----------------

    async def get_option_chain(self, ref: SymbolRef, expiry: str) -> tuple[Any, RawEnvelope]:
        return await self._guard(self._gateway.option_chain(ref.vendor_symbol, expiry))

    # ---- status / health ---------------------------------------------------------------------

    async def get_market_status(self, market: str) -> MarketStatus:
        return calendar_market_status(CODE, market, self.now())

    def get_provider_health(self) -> ProviderHealth:
        return self.health.snapshot(self.now(), (Capability.QUOTE_SNAPSHOT,
                                                 Capability.HISTORICAL_BARS))  # fmt: skip

    async def verify(self) -> ProviderHealth:
        """Phase 3C: never calls the real server without an approved isolated token
        provider - with the default provider this reports MISSING_CREDENTIALS, sending nothing."""
        ref = SymbolRef(
            instrument_id=0,
            vendor_symbol="AAPL",
            asset_type=AssetType.STOCK,
            verification=VerificationStatus.UNVERIFIED,
        )
        try:
            batch = await self.get_quotes((ref,))
        except (ProviderError, MissingCredentialsError) as exc:
            state = (exc.state if isinstance(exc, ProviderError)
                     else ProviderState.MISSING_CREDENTIALS)  # fmt: skip
            return ProviderHealth(source=CODE, checked_at=self.now(), state=state,
                                  message=str(exc)[:300])  # fmt: skip
        ok = ProviderState.OK if batch.observations else ProviderState.ERROR
        return ProviderHealth(source=CODE, checked_at=self.now(), state=ok,
                              capabilities={Capability.QUOTE_SNAPSHOT: ok})  # fmt: skip


__all__ = ["CODE", "FORBIDDEN_TOOLS", "READ_ONLY_TOOLS", "ForbiddenToolError",
           "McpHttpClient", "ReadOnlyToolGateway", "RockFlowProvider"]  # fmt: skip
