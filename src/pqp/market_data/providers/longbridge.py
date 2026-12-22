"""Longbridge (长桥) OpenAPI market data adapter - READ ONLY (Phase 3C).

* Uses the official Python SDK `longport` (QuoteContext only). The SDK is imported lazily;
  this module never references the trade context, orders, assets or funding APIs.
* Auth: App Key / App Secret / Access Token (Config.from_apikey). OAuth 2.0 (Config.from_oauth)
  needs an interactive browser flow and is not wired (no OAuth flow is started here).
* Quote API limits (official docs, rate-limit section): <= 10 calls per second, <= 5
  concurrent requests; <= 500 symbols per quote request; <= 1000 candlesticks per request.
  Enforced here with the shared RateLimiter + a concurrency gate (the SDK also throttles).
* Feed type: the quote response carries no realtime/delayed flag; the level depends on the
  account's quote package. Unless configured per market (`feeds`), quotes are UNKNOWN - never
  presented as real time. Entitlement is likewise UNKNOWN until verify() proves it.
* Time: SDK timestamps are datetimes. Aware -> UTC. Naive -> the machine's LOCAL time (the SDK
  converts the event time to the local zone; live check 2026-12-22 on a UTC+4 machine: the
  US session's 5m bars came back stamped 18:30-01:00, i.e. 14:30-21:00 UTC + 4 h), basis
  VENDOR_NAIVE_LOCAL. Daily+ bars keep their session-date label (session_date_of).
  Daily+ bars are dated by session and re-anchored to the session's regular open (CLAUDE.md
  4.3); intraday bars are classified as start- or end-stamped against the exchange calendar.
* Blocking SDK calls run in a worker thread; every call passes the limiter (and retries,
  when a RetryPolicy is given, re-acquire it).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from functools import partial
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from pqp.calendar import get_calendar
from pqp.core.config import Settings
from pqp.core.enums import (
    AssetType,
    Interval,
    PriceAdjustment,
    ProviderState,
    VerificationStatus,
)
from pqp.core.errors import MissingCredentialsError
from pqp.core.models import Bar, Quote
from pqp.market_data.providers.base import (
    MARKET_CALENDARS,
    BarSeries,
    BarsRequest,
    Capability,
    CapabilitySpec,
    ConnectionEvent,
    ConnectionState,
    Entitlement,
    FeedType,
    Latency,
    MarketDataSource,
    MarketStatus,
    ProviderDescriptor,
    ProviderHealth,
    QuoteBatch,
    QuoteObservation,
    QuoteStreamProvider,
    RawEnvelope,
    StreamMessage,
    SymbolRef,
    TimestampBasis,
    calendar_market_status,
    classify_bar_stamping,
    session_date_of,
)
from pqp.market_data.providers.config import RateLimit, RetryPolicy
from pqp.market_data.providers.errors import (
    AuthenticationError,
    DataFormatError,
    NotSupportedError,
    PermissionDeniedError,
    ProviderError,
    ProviderUnavailableError,
    RateLimitedError,
)
from pqp.market_data.resilience import HealthTracker, RateLimiter, call_with_retry

CODE = "longbridge"
NEW_YORK = ZoneInfo("America/New_York")
MAX_SYMBOLS_PER_QUOTE = 500
MAX_CANDLES = 1000
MAX_CONCURRENT = 5
MARKET_CURRENCY: Mapping[str, str] = {"US": "USD", "HK": "HKD", "SH": "CNY", "SZ": "CNY",
                                      "SG": "SGD"}  # fmt: skip
# Interval -> SDK Period attribute name; adjustment -> SDK AdjustType attribute name.
PERIODS: Mapping[Interval, str] = {
    Interval.M1: "Min_1", Interval.M5: "Min_5", Interval.M15: "Min_15", Interval.H1: "Min_60",
    Interval.D1: "Day", Interval.W1: "Week", Interval.MO1: "Month",
}  # fmt: skip
ADJUSTMENTS: Mapping[PriceAdjustment, str] = {
    PriceAdjustment.NONE: "NoAdjust",
    PriceAdjustment.SPLIT_DIVIDEND: "ForwardAdjust",  # forward-adjusted (vendor definition)
}
# SDK attributes this adapter may touch (static test): quote side only.
SDK_ATTRIBUTES = frozenset({"Config", "QuoteContext", "Period", "AdjustType", "TradeSessions",
                            "OpenApiException", "SubType"})  # fmt: skip
MAX_SUBSCRIPTIONS = 500  # one long connection per account, <= 500 symbols (official docs)
STREAM_QUEUE = 10_000
# Documented error codes (quote API): 301606 reduce request frequency, 301607 too many symbols.
RATE_LIMIT_CODES = frozenset({301606})
REQUEST_TOO_LARGE_CODES = frozenset({301607})


class QuoteApi(Protocol):
    """The subset of longport.openapi.QuoteContext used here (fakes implement it in tests)."""

    def quote(self, symbols: list[str]) -> list[Any]: ...

    def history_candlesticks_by_date(self, symbol: str, period: Any, adjust_type: Any,
                                     start: date | None, end: date | None,
                                     trade_sessions: Any = ...) -> list[Any]: ...  # fmt: skip

    def set_on_quote(self, callback: Callable[[str, Any], None]) -> None: ...

    def subscribe(self, symbols: list[str], sub_types: list[Any]) -> None: ...

    def unsubscribe(self, symbols: list[str], sub_types: list[Any]) -> None: ...

    def option_chain_expiry_date_list(self, symbol: str) -> list[Any]: ...

    def option_chain_info_by_date(self, symbol: str, expiry_date: date) -> list[Any]: ...

    def option_quote(self, symbols: list[str]) -> list[Any]: ...

    def option_volume_daily(self, symbol: str, timestamp: int = 0, count: int = 30) -> Any: ...


ApiFactory = Callable[[Settings], tuple[QuoteApi, Any]]


def _sdk_quote_context(settings: Settings) -> tuple[QuoteApi, Any]:
    """Real QuoteContext from API-key credentials (SDK imported only here)."""
    missing = settings.missing("longport_app_key", "longport_app_secret", "longport_access_token")
    if missing:
        raise MissingCredentialsError("Longbridge", missing)
    import longport.openapi as sdk  # vendor SDK, lazy

    assert settings.longport_app_key and settings.longport_app_secret
    assert settings.longport_access_token
    config = sdk.Config.from_apikey(
        settings.longport_app_key.get_secret_value(),
        settings.longport_app_secret.get_secret_value(),
        settings.longport_access_token.get_secret_value(),
        enable_print_quote_packages=False,
    )
    return sdk.QuoteContext(config), sdk


def market_of(vendor_symbol: str) -> str:
    """'AAPL.US' -> 'US'. Longbridge symbols are ticker.region."""
    ticker, sep, region = vendor_symbol.rpartition(".")
    if not sep or not ticker or not region.isalpha():
        raise ValueError(f"not a Longbridge symbol (ticker.REGION): {vendor_symbol!r}")
    return region.upper()


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        out = Decimal(str(value))
    except InvalidOperation:
        return None
    return out if out.is_finite() else None


def _utc(value: Any) -> tuple[datetime, TimestampBasis]:
    if isinstance(value, (int, float)):  # epoch seconds (HTTP API form)
        return datetime.fromtimestamp(int(value), UTC), TimestampBasis.VENDOR_AWARE
    if not isinstance(value, datetime):
        raise DataFormatError(CODE, f"timestamp of unexpected type {type(value).__name__}")
    if value.tzinfo is None or value.utcoffset() is None:
        return value.astimezone(UTC), TimestampBasis.VENDOR_NAIVE_LOCAL  # naive = local zone
    return value.astimezone(UTC), TimestampBasis.VENDOR_AWARE


def _plain(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (Decimal, datetime, date)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return str(value)


def _fields(obj: Any, names: Sequence[str]) -> dict[str, Any]:
    return {n: _plain(getattr(obj, n, None)) for n in names}


QUOTE_FIELDS = ("symbol", "last_done", "prev_close", "open", "high", "low", "timestamp",
                "volume", "turnover", "trade_status")  # fmt: skip
OPTION_QUOTE_FIELDS = ("symbol", "underlying_symbol", "expiry_date", "strike_price",
                       "direction", "contract_type", "contract_multiplier", "last_done",
                       "prev_close", "volume", "turnover", "open_interest", "implied_volatility",
                       "historical_volatility", "timestamp", "trade_status")  # fmt: skip
OPTION_DAILY_FIELDS = ("date", "call_volume", "put_volume", "total_volume", "call_open_interest",
                       "put_open_interest", "total_open_interest", "pc_vol", "pc_oi")  # fmt: skip
CANDLE_FIELDS = ("open", "high", "low", "close", "volume", "turnover", "timestamp",
                 "trade_session")  # fmt: skip


def map_error(exc: BaseException) -> ProviderError:
    """SDK / transport exception -> unified provider error (messages never carry secrets)."""
    if isinstance(exc, ProviderError):
        return exc
    code = getattr(exc, "code", None)
    text = f"{type(exc).__name__}{f' {code}' if code is not None else ''}"
    message = str(getattr(exc, "message", "") or "").lower()
    if code in RATE_LIMIT_CODES:
        return RateLimitedError(CODE, f"{text}: request frequency limit")
    if code in REQUEST_TOO_LARGE_CODES:
        return DataFormatError(CODE, f"{text}: too many symbols in one request")
    if "token" in message or "unauthorized" in message or "auth" in message:
        return AuthenticationError(CODE, f"{text}: authentication rejected")
    if "permission" in message or "no quote access" in message:
        return PermissionDeniedError(CODE, f"{text}: no quote permission")
    if isinstance(exc, (OSError, TimeoutError, ConnectionError)):
        return ProviderUnavailableError(CODE, f"{text}: connection problem")
    return ProviderUnavailableError(CODE, f"{text}: vendor error")


class LongbridgeProvider(MarketDataSource, QuoteStreamProvider):
    descriptor = ProviderDescriptor(
        code=CODE,
        display_name="Longbridge OpenAPI (quote, read-only)",
        capabilities=(
            CapabilitySpec(
                Capability.QUOTE_SNAPSHOT,
                asset_types=frozenset({AssetType.STOCK, AssetType.ETF, AssetType.INDEX}),
                latency=Latency.UNKNOWN,
                notes="feed level depends on the account quote package (not in the response)",
            ),
            CapabilitySpec(
                Capability.QUOTE_STREAM,
                asset_types=frozenset({AssetType.STOCK, AssetType.ETF, AssetType.INDEX}),
                latency=Latency.UNKNOWN,
                notes="Quote WebSocket (SubType.Quote), <= 500 symbols per account",
            ),
            CapabilitySpec(
                Capability.HISTORICAL_BARS,
                asset_types=frozenset({AssetType.STOCK, AssetType.ETF, AssetType.INDEX}),
                intervals=frozenset(PERIODS),
                latency=Latency.UNKNOWN,
                extended_hours=True,
                adjustments=frozenset(ADJUSTMENTS),
                notes="history_candlesticks_by_date, max 1000 bars per request",
            ),
        ),
        credentials=("longport_app_key", "longport_app_secret", "longport_access_token"),
        sdk_module="longport",
    )

    def __init__(
        self,
        settings: Settings,
        *,
        api_factory: ApiFactory = _sdk_quote_context,
        rate_limiter: RateLimiter | None = None,
        limits: Sequence[RateLimit] = (),
        retry: RetryPolicy | None = None,
        feeds: Mapping[str, FeedType] | None = None,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], Any] = asyncio.sleep,
        timeout_s: float = 30.0,
    ) -> None:
        super().__init__(settings)
        self._factory = api_factory
        self._api: QuoteApi | None = None
        self._sdk: Any = None
        self._limiter = rate_limiter or (RateLimiter(limits) if limits else None)
        self._retry = retry or RetryPolicy(max_attempts=1)
        self._feeds = dict(feeds or {})
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep
        self._timeout = timeout_s
        self._gate: asyncio.Semaphore | None = None
        self.health = HealthTracker(CODE)
        self._queue: asyncio.Queue[StreamMessage] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subscribed: dict[str, set[int]] = {}
        self.dropped = 0  # stream messages dropped because the consumer fell behind

    def now(self) -> datetime:
        return self._clock()

    # ---- plumbing ----------------------------------------------------------------------------

    def _context(self) -> tuple[QuoteApi, Any]:
        if self._api is None:
            self._api, self._sdk = self._factory(self.settings)
        return self._api, self._sdk

    async def _call(self, fn: Callable[[], Any]) -> Any:
        if self._gate is None:
            self._gate = asyncio.Semaphore(MAX_CONCURRENT)

        async def once() -> Any:
            async with self._gate:  # type: ignore[union-attr]
                try:
                    return await asyncio.wait_for(asyncio.to_thread(fn), self._timeout)
                except BaseException as exc:
                    if isinstance(exc, asyncio.CancelledError):
                        raise
                    raise map_error(exc) from None

        try:
            result = await call_with_retry(once, self._retry, self._limiter,
                                           sleep=self._sleep)  # fmt: skip
        except ProviderError as exc:
            self.health.failure(self.now(), exc)
            raise
        self.health.success(self.now())
        return result

    def _raw(self, endpoint: str, params: dict[str, Any], payload: Any) -> RawEnvelope:
        return RawEnvelope(source=CODE, endpoint=endpoint, request_params=params,
                           received_at=self.now(), payload_json=payload)  # fmt: skip

    # ---- quotes ------------------------------------------------------------------------------

    async def get_quotes(self, symbols: tuple[SymbolRef, ...]) -> QuoteBatch:
        try:
            api, _ = self._context()
        except ProviderError as exc:
            self.health.failure(self.now(), exc)
            raise
        by_symbol: dict[str, list[SymbolRef]] = {}
        for s in symbols:
            market_of(s.vendor_symbol)  # validates the format before any call
            by_symbol.setdefault(s.vendor_symbol, []).append(s)
        names = list(by_symbol)
        observations: list[QuoteObservation] = []
        raws: list[RawEnvelope] = []
        seen: set[str] = set()
        for i in range(0, len(names), MAX_SYMBOLS_PER_QUOTE):
            chunk = names[i : i + MAX_SYMBOLS_PER_QUOTE]
            rows = await self._call(partial(api.quote, chunk))
            received = self.now()
            payload = [_fields(r, QUOTE_FIELDS) for r in rows]
            raws.append(self._raw("quote", {"symbols": chunk}, {"quotes": payload}))
            for row, native in zip(rows, payload, strict=True):
                sym = str(getattr(row, "symbol", ""))
                if sym not in by_symbol:
                    continue
                seen.add(sym)
                for ref in by_symbol[sym]:
                    observations.append(self._observation(ref, row, native, received))
        missing = tuple(f"{n}: not returned by quote" for n in names if n not in seen)
        return QuoteBatch(tuple(observations), tuple(raws), missing)

    def _observation(self, ref: SymbolRef, row: Any, native: dict[str, Any],
                     received: datetime) -> QuoteObservation:  # fmt: skip
        ts, basis = _utc(getattr(row, "timestamp", None))
        last, prev = _dec(getattr(row, "last_done", None)), _dec(getattr(row, "prev_close", None))
        change = last - prev if last is not None and prev is not None else None
        pct = change / prev * 100 if change is not None and prev else None
        quote = Quote(source=CODE, source_ts=ts, received_at=received,
                      instrument_id=ref.instrument_id, last_price=last,
                      open=_dec(getattr(row, "open", None)), high=_dec(getattr(row, "high", None)),
                      low=_dec(getattr(row, "low", None)), prev_close=prev,
                      volume=_dec(getattr(row, "volume", None)),
                      turnover=_dec(getattr(row, "turnover", None)), change=change,
                      change_pct=pct)  # fmt: skip
        market = market_of(ref.vendor_symbol)
        return QuoteObservation(quote, ref.vendor_symbol, MARKET_CURRENCY.get(market), market,
                                self._feeds.get(market, FeedType.UNKNOWN), Entitlement.UNKNOWN,
                                basis, native)  # fmt: skip

    # ---- bars --------------------------------------------------------------------------------

    async def get_historical_bars(self, request: BarsRequest) -> BarSeries:
        if request.interval not in PERIODS:
            raise NotSupportedError(CODE, f"interval {request.interval} not offered")
        if request.adjustment not in ADJUSTMENTS:
            raise NotSupportedError(
                CODE, f"adjustment {request.adjustment} not offered (none / forward-adjusted)"
            )
        ref = request.symbol
        market = market_of(ref.vendor_symbol)
        try:
            api, sdk = self._context()
        except ProviderError as exc:
            self.health.failure(self.now(), exc)
            raise
        period = getattr(sdk.Period, PERIODS[request.interval])
        adjust = getattr(sdk.AdjustType, ADJUSTMENTS[request.adjustment])
        sessions = sdk.TradeSessions.All if request.extended_hours else sdk.TradeSessions.Intraday
        start_d, end_d = request.start.date(), request.end.date()
        rows = await self._call(lambda: api.history_candlesticks_by_date(
            ref.vendor_symbol, period, adjust, start_d, end_d, sessions))  # fmt: skip
        received = self.now()
        payload = [_fields(r, CANDLE_FIELDS) for r in rows]
        params = {"symbol": ref.vendor_symbol, "period": PERIODS[request.interval],
                  "adjust_type": ADJUSTMENTS[request.adjustment], "start": str(start_d),
                  "end": str(end_d), "extended": request.extended_hours}  # fmt: skip
        raw = self._raw("history_candlesticks_by_date", params, {"candlesticks": payload})
        bars, basis, rule = self._bars(request, rows, market, received)
        unavailable: list[str] = []
        if len(rows) >= MAX_CANDLES:
            unavailable.append(f"{ref.vendor_symbol}: {len(rows)} bars returned (vendor cap "
                               f"{MAX_CANDLES}); range may be truncated")  # fmt: skip
        return BarSeries(CODE, ref.instrument_id, ref.vendor_symbol, request.interval,
                         request.adjustment, MARKET_CURRENCY.get(market), FeedType.HISTORICAL,
                         basis, rule, tuple(bars), (raw,), tuple(unavailable))  # fmt: skip

    def _bars(self, request: BarsRequest, rows: Sequence[Any], market: str,
              received: datetime) -> tuple[list[Bar], TimestampBasis, str]:  # fmt: skip
        stamps = [_utc(getattr(r, "timestamp", None)) for r in rows]
        basis = (TimestampBasis.VENDOR_NAIVE_LOCAL
                 if any(b is TimestampBasis.VENDOR_NAIVE_LOCAL for _, b in stamps)
                 else TimestampBasis.VENDOR_AWARE)  # fmt: skip
        calendar_code = MARKET_CALENDARS.get(market)
        cal = get_calendar(calendar_code) if calendar_code else None
        starts: list[datetime | None]
        if not request.interval.is_intraday:
            if cal is None:
                raise NotSupportedError(CODE, f"no calendar for market {market}: daily bars "
                                              "cannot be anchored to the session open")  # fmt: skip
            # the vendor stamps a daily+ bar with its session date (time part ignored)
            starts = []
            for row in rows:
                day = session_date_of(getattr(row, "timestamp", None), cal)
                starts.append(cal.period_bar_start(request.interval, day) if day else None)
            basis, rule = (TimestampBasis.VENDOR_SESSION_DATE,
                           "daily+: vendor session date -> calendar regular open")  # fmt: skip
        else:
            shift, rule = classify_bar_stamping(
                request.interval, [ts for ts, _ in stamps], cal, request.extended_hours
            )
            starts = [ts - shift for ts, _ in stamps]
        bars = []
        for row, start in zip(rows, starts, strict=True):
            if start is None or not (request.start <= start < request.end):
                continue
            bars.append(Bar(source=CODE, source_ts=start, received_at=received,
                            instrument_id=request.symbol.instrument_id,
                            interval=request.interval, bar_start_ts=start,
                            adjustment=request.adjustment,
                            open=_dec(getattr(row, "open", None)),
                            high=_dec(getattr(row, "high", None)),
                            low=_dec(getattr(row, "low", None)),
                            close=_dec(getattr(row, "close", None)),
                            volume=_dec(getattr(row, "volume", None)),
                            turnover=_dec(getattr(row, "turnover", None))))  # fmt: skip
        return bars, basis, rule

    # ---- quote stream (WebSocket push) -------------------------------------------------------

    async def connect(self) -> None:
        """Open the quote push channel; re-subscribes everything known (reconnect path)."""
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue(STREAM_QUEUE)
        self._emit(ConnectionEvent(source=CODE, state=ConnectionState.CONNECTING, at=self.now()))
        try:
            api, sdk = self._context()
            api.set_on_quote(self._on_quote)
            if self._subscribed:
                symbols = list(self._subscribed)
                await self._call(lambda: api.subscribe(symbols, [sdk.SubType.Quote]))
        except ProviderError as exc:
            self.health.failure(self.now(), exc)
            self.health.connected = False
            self._emit(ConnectionEvent(source=CODE, state=ConnectionState.DISCONNECTED,
                                       at=self.now(), reason=str(exc)))  # fmt: skip
            raise
        self.health.connected = True
        self._emit(ConnectionEvent(source=CODE, state=ConnectionState.CONNECTED, at=self.now()))

    async def subscribe(self, symbols: tuple[SymbolRef, ...]) -> None:
        new = {s.vendor_symbol for s in symbols} - set(self._subscribed)
        if len(self._subscribed) + len(new) > MAX_SUBSCRIPTIONS:
            raise NotSupportedError(CODE, f"subscription cap {MAX_SUBSCRIPTIONS} symbols exceeded")
        for s in symbols:
            market_of(s.vendor_symbol)
            self._subscribed.setdefault(s.vendor_symbol, set()).add(s.instrument_id)
        if new:
            api, sdk = self._context()
            names = sorted(new)
            await self._call(lambda: api.subscribe(names, [sdk.SubType.Quote]))

    async def unsubscribe(self, symbols: tuple[SymbolRef, ...]) -> None:
        names = sorted({s.vendor_symbol for s in symbols} & set(self._subscribed))
        for n in names:
            self._subscribed.pop(n, None)
        if names:
            api, sdk = self._context()
            await self._call(lambda: api.unsubscribe(names, [sdk.SubType.Quote]))

    async def messages(self) -> AsyncIterator[StreamMessage]:
        if self._queue is None:
            raise ProviderUnavailableError(CODE, "stream not connected (call connect first)")
        while True:
            yield await self._queue.get()

    def disconnected(self, reason: str) -> None:
        """Called by the stream supervisor when the push channel is lost."""
        self.health.connected = False
        self._emit(ConnectionEvent(source=CODE, state=ConnectionState.DISCONNECTED,
                                   at=self.now(), reason=reason))  # fmt: skip

    def _emit(self, msg: StreamMessage) -> None:
        if self._queue is None:
            return
        if self._queue.full():  # lossy for quotes: drop the oldest, never block the SDK
            self._queue.get_nowait()
            self.dropped += 1
        self._queue.put_nowait(msg)

    def _on_quote(self, symbol: str, push: Any) -> None:
        """SDK callback - runs on an SDK thread; hands over to the event loop thread-safely."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        received = self.now()
        for instrument_id in tuple(self._subscribed.get(symbol, ())):
            try:
                ts, _ = _utc(getattr(push, "timestamp", None))
                quote = Quote(source=CODE, source_ts=ts, received_at=received,
                              instrument_id=instrument_id,
                              last_price=_dec(getattr(push, "last_done", None)),
                              open=_dec(getattr(push, "open", None)),
                              high=_dec(getattr(push, "high", None)),
                              low=_dec(getattr(push, "low", None)),
                              volume=_dec(getattr(push, "volume", None)),
                              turnover=_dec(getattr(push, "turnover", None)))  # fmt: skip
            except (DataFormatError, ValueError):
                continue  # malformed push: skipped (counted by the quality layer upstream)
            loop.call_soon_threadsafe(self._emit, quote)

    # ---- status / health ---------------------------------------------------------------------

    async def get_market_status(self, market: str) -> MarketStatus:
        return calendar_market_status(CODE, market, self.now())

    def get_provider_health(self) -> ProviderHealth:
        return self.health.snapshot(self.now(), (Capability.QUOTE_SNAPSHOT,
                                                 Capability.HISTORICAL_BARS))  # fmt: skip

    # ---- options (US OPRA needs the account's option quote permission; 2026-12-19) ----------
    # SDK (longport 4.3.7) QuoteContext: option_chain_expiry_date_list, option_chain_info_by_date,
    # option_quote, option_volume, option_volume_daily. option_quote carries IV, historical
    # volatility, open interest and volume - NO bid / ask and NO Greeks (computed elsewhere,
    # labelled MODEL_COMPUTED). A permission error is a PermissionDeniedError
    # (shown as OPTIONS_PERMISSION_REQUIRED); nothing is invented without access.

    async def option_expiries(self, symbol: str) -> list[date]:
        api, _ = self._context()
        rows = await self._call(lambda: api.option_chain_expiry_date_list(symbol))
        days = [d if isinstance(d, date) else date.fromisoformat(str(d)[:10]) for d in rows]
        # the vendor list still carries expiries that have passed (seen 2026-12-22): an expiry
        # is live through its exchange date (US options: New York)
        today = self.now().astimezone(NEW_YORK).date()
        return sorted(d for d in days if d >= today)

    async def option_strikes(self, symbol: str, expiry: date) -> list[dict[str, Any]]:
        api, _ = self._context()
        rows = await self._call(lambda: api.option_chain_info_by_date(symbol, expiry))
        return [{"strike": _plain(getattr(r, "price", None)),
                 "call_symbol": getattr(r, "call_symbol", None),
                 "put_symbol": getattr(r, "put_symbol", None),
                 "standard": getattr(r, "standard", None)} for r in rows]  # fmt: skip

    async def option_quotes(self, symbols: Sequence[str], batch: int = 100) -> list[dict[str, Any]]:
        api, _ = self._context()
        out: list[dict[str, Any]] = []
        for i in range(0, len(symbols), batch):
            chunk = list(symbols[i : i + batch])
            rows = await self._call(lambda c=chunk: api.option_quote(c))  # type: ignore[misc]
            out += [_fields(r, OPTION_QUOTE_FIELDS) for r in rows]
        return out

    async def option_volume_daily(self, symbol: str, count: int = 60) -> list[dict[str, Any]]:
        api, _ = self._context()
        res = await self._call(lambda: api.option_volume_daily(symbol, 0, count))
        stats = getattr(res, "stats", res) or []
        return [_fields(r, OPTION_DAILY_FIELDS) for r in stats]

    async def verify(self) -> ProviderHealth:
        """Real minimal calls (one quote, one daily bar range). Nothing is sent without the
        three credentials."""
        checked = self.now()
        missing = self.settings.missing(*self.descriptor.credentials)
        if missing:
            return ProviderHealth(source=CODE, checked_at=checked,
                                  state=ProviderState.MISSING_CREDENTIALS,
                                  message=f"set {', '.join(missing)}")  # fmt: skip
        ref = SymbolRef(
            instrument_id=0,
            vendor_symbol="AAPL.US",
            asset_type=AssetType.STOCK,
            verification=VerificationStatus.UNVERIFIED,
        )
        states: dict[Capability, ProviderState] = {}
        details: dict[str, Any] = {}
        try:
            batch = await self.get_quotes((ref,))
            states[Capability.QUOTE_SNAPSHOT] = (ProviderState.OK if batch.observations
                                                 else ProviderState.ERROR)  # fmt: skip
            end = datetime.combine(checked.date(), time(), UTC)
            series = await self.get_historical_bars(
                BarsRequest(
                    symbol=ref, interval=Interval.D1, start=end - timedelta(days=10), end=end
                )
            )
            states[Capability.HISTORICAL_BARS] = (ProviderState.OK if series.bars
                                                  else ProviderState.ERROR)  # fmt: skip
            details["bars"] = len(series.bars)
        except ProviderError as exc:
            for cap in (Capability.QUOTE_SNAPSHOT, Capability.HISTORICAL_BARS):
                states.setdefault(cap, exc.state)
            details["error"] = str(exc)
        overall = (ProviderState.OK if all(s is ProviderState.OK for s in states.values())
                   else next(s for s in states.values() if s is not ProviderState.OK))  # fmt: skip
        return ProviderHealth(source=CODE, checked_at=checked, state=overall,
                              capabilities=states, details=details,
                              message=None if overall is ProviderState.OK
                              else str(details)[:500])  # fmt: skip


__all__ = ["CODE", "LongbridgeProvider", "map_error", "market_of"]
