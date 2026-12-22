"""Interactive Brokers market data adapter - READ ONLY (Phase 3C).

One provider, two interchangeable connection backends behind `IbkrBackend`:

* `IbkrTwsBackend` - TWS / IB Gateway socket API through the `ib_async` SDK (optional extra
  `ibkr`, NOT installed in this environment: connect() raises SdkNotInstalledError until the
  dependency is approved). Connects with readonly=True; no order API is ever called.
* `IbkrWebApiBackend` - Client Portal Web API through a locally running, already
  authenticated gateway (login is a manual browser step; this code never logs in). HTTP via
  the shared JsonHttpClient (limiter on every attempt).

Why both: TWS / Gateway gives streaming, history and the market-data-type switch with a
stable socket; the Web API needs no SDK but depends on a browser-authenticated session that
expires. The business layer sees only `IbkrProvider` (MarketDataSource) - switching backend
is configuration (settings.ib_backend).

Official facts used (docs checked 2026-11-21, see docs/audits/phase-3c/api-reference.md):
* reqMarketDataType: 1 live, 2 frozen, 3 delayed (15-20 min), 4 delayed frozen.
* Web API snapshot field 6509 (market data availability), first char: R realtime,
  D delayed, Z frozen, Y frozen delayed, N not subscribed.
* Web API: global 10 requests/s, snapshot 10 req/s, history max 5 concurrent, max 1000 points.
* TWS historical pacing: no identical request within 15 s, < 6 requests for the same
  contract/exchange/tick type within 2 s, <= 60 requests per 10 minutes, <= 50 open requests.
"""

from __future__ import annotations

import asyncio
import math
import time as _time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

import httpx

from pqp.calendar import get_calendar
from pqp.core.config import Settings
from pqp.core.enums import AssetType, Interval, PriceAdjustment, ProviderState, VerificationStatus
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
    AuthenticationError,
    DataFormatError,
    NotSupportedError,
    PermissionDeniedError,
    ProviderError,
    ProviderUnavailableError,
    RateLimitedError,
    SdkNotInstalledError,
    SymbolNotFoundError,
)
from pqp.market_data.resilience import HealthTracker

CODE = "ibkr"
MARKET_DATA_TYPES: Mapping[int, FeedType] = {
    1: FeedType.REALTIME, 2: FeedType.FROZEN, 3: FeedType.DELAYED, 4: FeedType.DELAYED_FROZEN,
}  # fmt: skip
AVAILABILITY: Mapping[str, FeedType] = {
    "R": FeedType.REALTIME, "D": FeedType.DELAYED, "Z": FeedType.FROZEN,
    "Y": FeedType.DELAYED_FROZEN,
}  # fmt: skip
INTERVALS = frozenset({Interval.M1, Interval.M5, Interval.M15, Interval.H1, Interval.D1,
                       Interval.W1, Interval.MO1})  # fmt: skip
IDENTICAL_REQUEST_GAP_S = 15.0
HISTORY_PACING = RateLimit(calls=60, per_seconds=600)
WHAT_TO_SHOW: Mapping[PriceAdjustment, str] = {
    PriceAdjustment.NONE: "TRADES", PriceAdjustment.SPLIT_DIVIDEND: "ADJUSTED_LAST",
}  # fmt: skip
# TWS error codes (official message codes)
CONNECTIVITY_LOST, CONNECTIVITY_RESTORED_DATA_LOST, CONNECTIVITY_RESTORED = 1100, 1101, 1102
PACING_VIOLATION, NO_SECURITY_DEFINITION, NOT_SUBSCRIBED = 162, 200, 354
DELAYED_DISPLAYED = 10167


def map_tws_error(code: int, message: str) -> ProviderError:
    """TWS error message code -> unified provider error (never includes credentials)."""
    text = f"TWS {code}: {message[:200]}"
    if code == PACING_VIOLATION:
        return RateLimitedError(CODE, text)
    if code == NOT_SUBSCRIBED:
        return PermissionDeniedError(CODE, text)
    if code == NO_SECURITY_DEFINITION:
        return SymbolNotFoundError(CODE, text)
    if code in (CONNECTIVITY_LOST, CONNECTIVITY_RESTORED_DATA_LOST, 502, 504):
        return ProviderUnavailableError(CODE, text)
    return DataFormatError(CODE, text)


class IbkrBackend(Protocol):
    """Connection method. Snapshots / bars come back as plain dicts (see the two backends)."""

    name: str

    async def connect(self) -> None: ...

    async def disconnect(self) -> None: ...

    def is_connected(self) -> bool: ...

    async def resolve(self, vendor_symbol: str, attributes: dict[str, Any]) -> dict[str, Any]: ...

    async def snapshot(self, conids: list[int]) -> list[dict[str, Any]]: ...

    async def history(self, conid: int, bar: str, start: datetime, end: datetime,
                      outside_rth: bool, what: str) -> list[dict[str, Any]]: ...  # fmt: skip


# ---- value helpers ------------------------------------------------------------------------------


def _dec(value: Any) -> Decimal | None:
    """Web API values are strings, sometimes prefixed (C = prior close, H = halted) or with
    K/M/B suffixes (volume). NaN / empty -> None."""
    if value is None:
        return None
    if isinstance(value, (int, Decimal)):
        out = Decimal(value)
    elif isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        out = Decimal(repr(value))
    else:
        text = str(value).strip().replace(",", "")
        while text and text[0].isalpha():
            text = text[1:]
        scale = Decimal(1)
        if text and text[-1] in "KMB":
            scale = {"K": Decimal(1_000), "M": Decimal(1_000_000),
                     "B": Decimal(1_000_000_000)}[text[-1]]  # fmt: skip
            text = text[:-1]
        try:
            out = Decimal(text) * scale
        except InvalidOperation:
            return None
    return out if out.is_finite() else None


def _ts(value: Any) -> tuple[datetime | None, TimestampBasis]:
    """epoch ms / s, aware or naive datetime -> UTC."""
    if value is None or value == "":
        return None, TimestampBasis.RECEIVED
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=UTC), TimestampBasis.VENDOR_NAIVE_ASSUMED_UTC
        return value.astimezone(UTC), TimestampBasis.VENDOR_AWARE
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise DataFormatError(CODE, f"bad timestamp {value!r}") from None
    seconds = number / 1000 if number > 1e11 else number  # ms vs s
    return datetime.fromtimestamp(seconds, UTC), TimestampBasis.VENDOR_AWARE


def feed_of(row: Mapping[str, Any], requested: int) -> tuple[FeedType, Entitlement]:
    availability = str(row.get("availability") or "")
    if availability:
        first = availability[0]
        if first == "N":
            return FeedType.UNKNOWN, Entitlement.NOT_ENTITLED
        feed = AVAILABILITY.get(first, FeedType.UNKNOWN)
    else:
        md_type = row.get("md_type")
        feed = MARKET_DATA_TYPES.get(int(md_type), FeedType.UNKNOWN) if md_type else (
            FeedType.UNKNOWN)  # fmt: skip
    if feed is FeedType.REALTIME:
        return feed, Entitlement.GRANTED
    if requested == 1 and feed in (FeedType.DELAYED, FeedType.DELAYED_FROZEN):
        return feed, Entitlement.DELAYED_ONLY  # asked for live, got delayed
    return feed, Entitlement.UNKNOWN


# ---- the provider -------------------------------------------------------------------------------


class IbkrProvider(MarketDataSource):
    descriptor = ProviderDescriptor(
        code=CODE,
        display_name="Interactive Brokers (TWS / IB Gateway or Web API, read-only)",
        capabilities=(
            CapabilitySpec(
                Capability.QUOTE_SNAPSHOT,
                asset_types=frozenset({AssetType.STOCK, AssetType.ETF, AssetType.INDEX}),
                latency=Latency.UNKNOWN,
                notes="feed type per row: live / frozen / delayed / delayed-frozen",
            ),
            CapabilitySpec(
                Capability.HISTORICAL_BARS,
                asset_types=frozenset({AssetType.STOCK, AssetType.ETF, AssetType.INDEX}),
                intervals=INTERVALS,
                latency=Latency.UNKNOWN,
                extended_hours=True,
                adjustments=frozenset({PriceAdjustment.NONE, PriceAdjustment.SPLIT_DIVIDEND}),
                notes="TWS: TRADES / ADJUSTED_LAST; Web API: unadjusted only",
            ),
        ),
        credentials=(),  # session lives in TWS / Gateway / Client Portal, not in this app
    )

    def __init__(
        self,
        settings: Settings,
        *,
        backend: IbkrBackend | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        rate_limiter: RateLimiter | None = None,
        limits: Sequence[RateLimit] = (),
        retry: RetryPolicy | None = None,
        reconnect_attempts: int = 3,
        clock: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] = _time.monotonic,
        sleep: Sleep = asyncio.sleep,
        timeout_s: float = 30.0,
        ib_factory: Callable[[], Any] | None = None,
    ) -> None:
        super().__init__(settings)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep
        self._monotonic = monotonic
        self._limiter = rate_limiter or (RateLimiter(limits) if limits else None)
        self._history_limiter = RateLimiter([HISTORY_PACING], clock=monotonic, sleep=sleep)
        self._retry = retry or RetryPolicy(max_attempts=1)
        self._reconnects = reconnect_attempts
        self._requested_type = settings.ib_market_data_type
        self.backend: IbkrBackend = backend or self._default_backend(
            settings, transport, timeout_s, ib_factory)  # fmt: skip
        self._contracts: dict[str, dict[str, Any]] = {}
        self._last_request: dict[tuple[Any, ...], float] = {}
        self.health = HealthTracker(CODE)

    def _default_backend(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None,
        timeout_s: float,
        ib_factory: Callable[[], Any] | None,
    ) -> IbkrBackend:
        if settings.ib_backend == "web":
            return IbkrWebApiBackend(settings.ib_web_api_url, transport=transport,
                                     limiter=self._limiter, timeout_s=timeout_s,
                                     clock=self._clock, sleep=self._sleep)  # fmt: skip
        if settings.ib_backend == "tws":
            return IbkrTwsBackend(settings.ib_host, settings.ib_port, settings.ib_client_id,
                                  market_data_type=settings.ib_market_data_type,
                                  ib_factory=ib_factory)  # fmt: skip
        raise NotSupportedError(CODE, f"unknown ib_backend {settings.ib_backend!r} (tws|web)")

    def now(self) -> datetime:
        return self._clock()

    # ---- connection + calls -----------------------------------------------------------------

    async def _ensure_connected(self) -> None:
        if self.backend.is_connected():
            return
        last: BaseException | None = None
        for attempt in range(1, self._reconnects + 1):
            try:
                await self.backend.connect()
                self.health.connected = True
                return
            except (SdkNotInstalledError, AuthenticationError):
                self.health.connected = False
                raise  # not transient: no point retrying
            except (ConnectionError, OSError, ProviderUnavailableError) as exc:
                last = exc
                self.health.connected = False
                if attempt < self._reconnects:
                    await self._sleep(self._retry.delay(attempt))
        raise ProviderUnavailableError(CODE, f"cannot connect via {self.backend.name}: "
                                             f"{type(last).__name__}")  # fmt: skip

    async def ensure_connected(self) -> None:
        """Connect now (idempotent). Callers that put a deadline on requests should run this
        shielded: a handshake cancelled half-way leaves the client id taken on the gateway."""
        await self._ensure_connected()

    async def _call(self, fn: Callable[[], Any], *, history: bool = False) -> Any:
        """Connect if needed; on a dropped connection reconnect and retry within the policy."""
        attempt = 0
        while True:
            attempt += 1
            try:
                await self._ensure_connected()
                if self._limiter is not None and self.backend.name == "tws":
                    await self._limiter.acquire()  # web backend acquires per HTTP attempt
                if history:
                    await self._history_limiter.acquire()
                result = await fn()
            except ConnectionError as exc:
                self.health.connected = False
                error: ProviderError = ProviderUnavailableError(
                    CODE, f"connection lost ({type(exc).__name__})")  # fmt: skip
            except ProviderError as exc:
                error = exc
            else:
                self.health.success(self.now())
                return result
            if not error.retryable or attempt >= max(self._retry.max_attempts, 2 if isinstance(
                    error, ProviderUnavailableError) else 1):  # fmt: skip
                self.health.failure(self.now(), error)
                raise error
            await self._sleep(self._retry.delay(attempt))

    async def _contract(self, ref: SymbolRef) -> dict[str, Any]:
        key = contract_key(ref.vendor_symbol, ref.attributes)  # an option is not its underlying
        if key not in self._contracts:
            info = await self._call(lambda: self.backend.resolve(ref.vendor_symbol,
                                                                 dict(ref.attributes)))  # fmt: skip
            if "conid" not in info:
                raise SymbolNotFoundError(CODE, f"no contract for {ref.vendor_symbol}")
            self._contracts[key] = info
        return self._contracts[key]

    async def search_symbols(self, pattern: str) -> list[dict[str, Any]]:
        """Contracts whose symbol or company name matches `pattern` (IBKR symbol search,
        read-only; no market data subscription needed). Backends without it raise."""
        fn = getattr(self.backend, "search", None)
        if fn is None:
            raise NotSupportedError(CODE, f"{self.backend.name}: no symbol search")
        return await self._call(lambda: fn(pattern))  # type: ignore[no-any-return]

    def _raw(self, endpoint: str, params: dict[str, Any], payload: Any) -> RawEnvelope:
        return RawEnvelope(source=CODE, endpoint=endpoint, request_params=params,
                           received_at=self.now(), payload_json=payload)  # fmt: skip

    # ---- quotes ------------------------------------------------------------------------------

    async def get_quotes(self, symbols: tuple[SymbolRef, ...]) -> QuoteBatch:
        contracts = {s.vendor_symbol: await self._contract(s) for s in symbols}
        conids = sorted({int(c["conid"]) for c in contracts.values()})
        rows = await self._call(lambda: self.backend.snapshot(conids))
        received = self.now()
        by_conid = {int(r["conid"]): r for r in rows}
        observations, missing = [], []
        for ref in symbols:
            contract = contracts[ref.vendor_symbol]
            row = by_conid.get(int(contract["conid"]))
            if row is None or all(row.get(k) is None for k in ("last", "bid", "ask")):
                missing.append(f"{ref.vendor_symbol}: no market data in snapshot")
                continue
            observations.append(self._observation(ref, contract, row, received))
        payload = {
            "backend": self.backend.name,
            "rows": [dict(r.get("native") or {}, conid=r["conid"]) for r in rows],
        }
        raw = self._raw("snapshot", {"conids": conids, "backend": self.backend.name}, payload)
        return QuoteBatch(tuple(observations), (raw,), tuple(missing))

    def _observation(self, ref: SymbolRef, contract: Mapping[str, Any], row: Mapping[str, Any],
                     received: datetime) -> QuoteObservation:  # fmt: skip
        ts, basis = _ts(row.get("ts"))
        if ts is None:
            ts = received  # no vendor event time: flagged RECEIVED, latency unknown
        feed, entitlement = feed_of(row, self._requested_type)
        last, prev = _dec(row.get("last")), _dec(row.get("prev_close"))
        change = last - prev if last is not None and prev is not None else None
        pct = change / prev * 100 if change is not None and prev else None
        quote = Quote(source=CODE, source_ts=ts, received_at=received,
                      instrument_id=ref.instrument_id, last_price=last,
                      open=_dec(row.get("open")), high=_dec(row.get("high")),
                      low=_dec(row.get("low")), prev_close=prev, bid=_dec(row.get("bid")),
                      bid_size=_dec(row.get("bid_size")), ask=_dec(row.get("ask")),
                      ask_size=_dec(row.get("ask_size")), volume=_dec(row.get("volume")),
                      change=change, change_pct=pct)  # fmt: skip
        return QuoteObservation(quote, ref.vendor_symbol, contract.get("currency"),
                                contract.get("exchange"), feed, entitlement, basis,
                                dict(row.get("native") or {}))  # fmt: skip

    # ---- bars --------------------------------------------------------------------------------

    async def get_historical_bars(self, request: BarsRequest) -> BarSeries:
        if request.interval not in INTERVALS:
            raise NotSupportedError(CODE, f"interval {request.interval} not offered")
        what = WHAT_TO_SHOW.get(request.adjustment)
        if what is None:
            raise NotSupportedError(CODE, f"adjustment {request.adjustment} not offered")
        ref = request.symbol
        contract = await self._contract(ref)
        conid = int(contract["conid"])
        key = (conid, request.interval, request.start, request.end, what,
               request.extended_hours)  # fmt: skip
        await self._no_identical_burst(key)
        rows = await self._call(lambda: self.backend.history(
            conid, request.interval.value, request.start, request.end,
            request.extended_hours, what), history=True)  # fmt: skip
        received = self.now()
        bars, basis, rule = self._bars(request, contract, rows, received)
        params = {"conid": conid, "interval": request.interval.value, "what": what,
                  "start": request.start.isoformat(), "end": request.end.isoformat(),
                  "outside_rth": request.extended_hours, "backend": self.backend.name}  # fmt: skip
        raw = self._raw("history", params, {"bars": [r.get("native") or {
            k: str(v) for k, v in r.items()} for r in rows]})  # fmt: skip
        unavailable = []
        if len(rows) >= 1000:
            unavailable.append(f"{ref.vendor_symbol}: 1000 points returned (vendor cap); range "
                               "may be truncated")  # fmt: skip
        return BarSeries(CODE, ref.instrument_id, ref.vendor_symbol, request.interval,
                         request.adjustment, contract.get("currency"), FeedType.HISTORICAL,
                         basis, rule, tuple(bars), (raw,), tuple(unavailable))  # fmt: skip

    async def _no_identical_burst(self, key: tuple[Any, ...]) -> None:
        """TWS pacing: never repeat an identical historical request within 15 seconds."""
        last = self._last_request.get(key)
        now = self._monotonic()
        if last is not None and now - last < IDENTICAL_REQUEST_GAP_S:
            await self._sleep(IDENTICAL_REQUEST_GAP_S - (now - last))
        self._last_request[key] = self._monotonic()

    def _bars(self, request: BarsRequest, contract: Mapping[str, Any],
              rows: Sequence[Mapping[str, Any]], received: datetime,
              ) -> tuple[list[Bar], TimestampBasis, str]:  # fmt: skip
        market = str(contract.get("market") or "US")
        code = MARKET_CALENDARS.get(market)
        cal = get_calendar(code) if code else None
        starts: list[datetime | None] = []
        basis = TimestampBasis.VENDOR_AWARE
        if not request.interval.is_intraday:
            if cal is None:
                raise NotSupportedError(CODE, f"no calendar for market {market}")
            for r in rows:
                day = session_date_of(r.get("t"), cal)
                starts.append(cal.period_bar_start(request.interval, day) if day else None)
            basis, rule = (TimestampBasis.VENDOR_SESSION_DATE,
                           "daily+: session date -> calendar regular open")  # fmt: skip
        else:
            stamps = []
            for r in rows:
                stamp, b = _ts(r.get("t"))
                if b is TimestampBasis.VENDOR_NAIVE_ASSUMED_UTC:
                    basis = b
                stamps.append(stamp)
            known = [s for s in stamps if s is not None]
            shift, rule = classify_bar_stamping(request.interval, known, cal,
                                                request.extended_hours)  # fmt: skip
            starts = [s - shift if s is not None else None for s in stamps]
        bars = []
        for r, start in zip(rows, starts, strict=True):
            if start is None or not (request.start <= start < request.end):
                continue
            bars.append(Bar(source=CODE, source_ts=start, received_at=received,
                            instrument_id=request.symbol.instrument_id,
                            interval=request.interval, bar_start_ts=start,
                            adjustment=request.adjustment, open=_dec(r.get("o")),
                            high=_dec(r.get("h")), low=_dec(r.get("l")), close=_dec(r.get("c")),
                            volume=_dec(r.get("v"))))  # fmt: skip
        return bars, basis, rule

    # ---- status / health / lifecycle -------------------------------------------------------

    async def option_definitions(self, ref: SymbolRef) -> list[dict[str, Any]]:
        """Listed expirations / strikes of the underlying's options (read-only; backends
        without the capability raise NotSupportedError). Option quotes / Greeks need an
        option market-data subscription and are not requested here."""
        fn = getattr(self.backend, "option_params", None)
        if fn is None:
            raise NotSupportedError(CODE, f"{self.backend.name}: no option definitions")
        info = await self._contract(ref)
        return await self._call(lambda: fn(int(info["conid"])))  # type: ignore[no-any-return]

    async def get_market_status(self, market: str) -> MarketStatus:
        return calendar_market_status(CODE, market, self.now())

    def get_provider_health(self) -> ProviderHealth:
        self.health.connected = self.backend.is_connected() if self.health.state else None
        return self.health.snapshot(self.now(), (Capability.QUOTE_SNAPSHOT,
                                                 Capability.HISTORICAL_BARS))  # fmt: skip

    async def aclose(self) -> None:
        await self.backend.disconnect()
        self.health.connected = False

    async def verify(self) -> ProviderHealth:
        """Real minimal calls through the configured backend (contract + snapshot)."""
        checked = self.now()
        ref = SymbolRef(instrument_id=0, vendor_symbol="AAPL", asset_type=AssetType.STOCK,
                        verification=VerificationStatus.UNVERIFIED)  # fmt: skip
        try:
            batch = await self.get_quotes((ref,))
        except ProviderError as exc:
            return ProviderHealth(source=CODE, checked_at=checked, state=exc.state,
                                  capabilities={Capability.QUOTE_SNAPSHOT: exc.state},
                                  message=str(exc)[:500])  # fmt: skip
        state = ProviderState.OK if batch.observations else ProviderState.ERROR
        details = {
            "backend": self.backend.name,
            "feed": batch.observations[0].feed.value if batch.observations else None,
        }
        return ProviderHealth(source=CODE, checked_at=checked, state=state,
                              capabilities={Capability.QUOTE_SNAPSHOT: state},
                              details=details)  # fmt: skip


# ---- Web API backend (Client Portal gateway) -----------------------------------------------------

SNAPSHOT_FIELDS = {"31": "last", "84": "bid", "85": "ask_size", "86": "ask", "88": "bid_size",
                   "7295": "open", "70": "high", "71": "low", "7741": "prev_close",
                   "87": "volume", "6509": "availability"}  # fmt: skip
WEB_BARS: Mapping[str, str] = {"1m": "1min", "5m": "5min", "15m": "15min", "1h": "1h",
                               "1d": "1d", "1w": "1w", "1mo": "1m"}  # fmt: skip


class IbkrWebApiBackend:
    name = "web"

    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None,
                 limiter: RateLimiter | None = None, timeout_s: float = 30.0,
                 clock: Callable[[], datetime] | None = None, sleep: Sleep = asyncio.sleep,
                 preflight_wait_s: float = 0.5) -> None:  # fmt: skip
        self.base = base_url.rstrip("/")
        self._http = JsonHttpClient(CODE, transport=transport, limiter=limiter,
                                    timeout_s=timeout_s, clock=clock, sleep=sleep)  # fmt: skip
        self._sleep = sleep
        self._preflight = preflight_wait_s
        self._connected = False
        self._history_gate = asyncio.Semaphore(5)  # documented: <= 5 concurrent history calls

    async def connect(self) -> None:
        status, _ = await self._http.get_json(f"{self.base}/iserver/auth/status", "auth/status")
        if not (isinstance(status, dict) and status.get("authenticated")):
            self._connected = False
            raise AuthenticationError(CODE, "Client Portal session not authenticated (log in "
                                            "through the local gateway first)")  # fmt: skip
        self._connected = bool(status.get("connected", True))
        if not self._connected:
            raise ProviderUnavailableError(CODE, "gateway authenticated but not connected")

    async def disconnect(self) -> None:
        self._connected = False

    def is_connected(self) -> bool:
        return self._connected

    async def resolve(self, vendor_symbol: str, attributes: dict[str, Any]) -> dict[str, Any]:
        if attributes.get("conid"):
            conid = int(attributes["conid"])
        else:
            url = f"{self.base}/iserver/secdef/search"
            found, _ = await self._http.get_json(url, "secdef/search", {"symbol": vendor_symbol})
            hits = [h for h in (found or []) if isinstance(h, dict) and h.get("conid")]
            if not hits:
                raise SymbolNotFoundError(CODE, f"no contract for {vendor_symbol}")
            conid = int(hits[0]["conid"])
        info, _ = await self._http.get_json(f"{self.base}/iserver/contract/{conid}/info",
                                            "contract/info")  # fmt: skip
        info = info if isinstance(info, dict) else {}
        return {"conid": conid, "symbol": info.get("symbol", vendor_symbol),
                "exchange": info.get("exchange"), "currency": info.get("currency"),
                "market": attributes.get("market", "US")}  # fmt: skip

    async def snapshot(self, conids: list[int]) -> list[dict[str, Any]]:
        params = {"conids": ",".join(map(str, conids)), "fields": ",".join(SNAPSHOT_FIELDS)}
        url = f"{self.base}/iserver/marketdata/snapshot"
        rows, _ = await self._http.get_json(url, "marketdata/snapshot", params)
        if self._needs_preflight(rows):  # first call only opens the subscription (documented)
            await self._sleep(self._preflight)
            rows, _ = await self._http.get_json(url, "marketdata/snapshot", params)
        return [self._row(r) for r in (rows or []) if isinstance(r, dict) and "conid" in r]

    @staticmethod
    def _needs_preflight(rows: Any) -> bool:
        return (
            isinstance(rows, list)
            and bool(rows)
            and all(isinstance(r, dict) and "31" not in r and "84" not in r for r in rows)
        )

    @staticmethod
    def _row(native: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {SNAPSHOT_FIELDS[k]: v for k, v in native.items()
                               if k in SNAPSHOT_FIELDS}  # fmt: skip
        out["conid"] = int(native["conid"])
        out["ts"] = native.get("_updated")
        out["native"] = {k: str(v) for k, v in native.items()}
        return out

    async def history(self, conid: int, bar: str, start: datetime, end: datetime,
                      outside_rth: bool, what: str) -> list[dict[str, Any]]:  # fmt: skip
        if what != "TRADES":
            raise NotSupportedError(CODE, "Web API history serves unadjusted trades only")
        days = max(1, math.ceil((end - start) / timedelta(days=1)))
        params = {"conid": conid, "bar": WEB_BARS[bar], "period": f"{days}d",
                  "startTime": end.astimezone(UTC).strftime("%Y%m%d-%H:%M:%S"),
                  "outsideRth": str(outside_rth).lower()}  # fmt: skip
        async with self._history_gate:
            data, _ = await self._http.get_json(f"{self.base}/iserver/marketdata/history",
                                                "marketdata/history", params)  # fmt: skip
        points = data.get("data", []) if isinstance(data, dict) else []
        return [dict(p, native={k: str(v) for k, v in p.items()}) for p in points
                if isinstance(p, dict)]  # fmt: skip


# ---- TWS / IB Gateway backend (ib_async, optional extra) -----------------------------------------

TWS_BARS: Mapping[str, str] = {"1m": "1 min", "5m": "5 mins", "15m": "15 mins", "1h": "1 hour",
                               "1d": "1 day", "1w": "1 week", "1mo": "1 month"}  # fmt: skip


def tws_duration(start: datetime, end: datetime) -> str:
    """TWS durationStr covering [start, end): seconds up to a day, then days / years."""
    seconds = max(1, math.ceil((end - start).total_seconds()))
    if seconds <= 86_400:
        return f"{seconds} S"
    days = math.ceil(seconds / 86_400)
    return f"{days} D" if days <= 365 else f"{math.ceil(days / 365)} Y"


def ticker_to_row(ticker: Any) -> dict[str, Any]:
    """ib_async Ticker -> backend row (NaN fields become None)."""
    contract = getattr(ticker, "contract", None)
    native = {k: str(getattr(ticker, k, None)) for k in (
        "last", "bid", "ask", "bidSize", "askSize", "open", "high", "low", "close",
        "volume", "time", "marketDataType")}  # fmt: skip

    def num(name: str) -> Any:
        v = getattr(ticker, name, None)
        if isinstance(v, float) and math.isnan(v):
            return None
        # TWS sends -1 for "no value" in price / size ticks (e.g. bid / ask of an index)
        return None if isinstance(v, (int, float)) and v == -1 else v

    return {"conid": int(getattr(contract, "conId", 0)), "last": num("last"),
            "bid": num("bid"), "ask": num("ask"), "bid_size": num("bidSize"),
            "ask_size": num("askSize"), "open": num("open"), "high": num("high"),
            "low": num("low"), "prev_close": num("close"), "volume": num("volume"),
            "ts": getattr(ticker, "time", None),
            "md_type": getattr(ticker, "marketDataType", None), "native": native}  # fmt: skip


def bar_to_row(bar: Any) -> dict[str, Any]:
    """ib_async BarData -> backend row. formatDate=2 gives aware UTC datetimes intraday and
    session dates for daily+ bars."""
    return {"t": getattr(bar, "date", None), "o": getattr(bar, "open", None),
            "h": getattr(bar, "high", None), "l": getattr(bar, "low", None),
            "c": getattr(bar, "close", None), "v": getattr(bar, "volume", None),
            "native": {k: str(getattr(bar, k, None)) for k in (
                "date", "open", "high", "low", "close", "volume")}}  # fmt: skip


class IbkrTwsBackend:
    name = "tws"
    # ib_async methods this backend may call (static test): market data and contracts only.
    IB_METHODS = frozenset({"connectAsync", "disconnect", "isConnected", "reqMarketDataType",
                            "qualifyContractsAsync", "reqTickersAsync",
                            "reqHistoricalDataAsync",
                            # option chain DEFINITIONS (expirations / strikes) - read-only
                            "reqSecDefOptParamsAsync",
                            # symbol / company-name search (contract descriptions only)
                            "reqMatchingSymbolsAsync"})  # fmt: skip

    def __init__(self, host: str, port: int, client_id: int, *, market_data_type: int = 1,
                 ib_factory: Callable[[], Any] | None = None,
                 contract_factory: Callable[[str, dict[str, Any]], Any] | None = None,
                 ) -> None:  # fmt: skip
        self.host, self.port, self.client_id = host, port, client_id
        self.market_data_type = market_data_type
        self._factory = ib_factory
        self._contract_factory = contract_factory
        self._ib: Any = None
        self._contracts: dict[int, Any] = {}

    def _new_ib(self) -> Any:
        if self._factory is not None:
            return self._factory()
        try:
            import ib_async  # vendor SDK, optional extra - lazy
        except ImportError:
            raise SdkNotInstalledError(CODE, "install the 'ibkr' extra (ib-async) - pending "
                                             "dependency approval") from None  # fmt: skip
        return ib_async.IB()

    async def connect(self) -> None:
        if self._ib is None:
            self._ib = self._new_ib()
        await self._ib.connectAsync(self.host, self.port, clientId=self.client_id,
                                    readonly=True)  # fmt: skip
        self._ib.reqMarketDataType(self.market_data_type)

    async def disconnect(self) -> None:
        if self._ib is not None:
            self._ib.disconnect()

    def is_connected(self) -> bool:
        return bool(self._ib is not None and self._ib.isConnected())

    async def resolve(self, vendor_symbol: str, attributes: dict[str, Any]) -> dict[str, Any]:
        contract = self._stock(vendor_symbol, attributes)
        qualified = await self._ib.qualifyContractsAsync(contract)
        if not qualified or not getattr(qualified[0], "conId", 0):
            raise SymbolNotFoundError(CODE, f"no contract for {vendor_symbol}")
        c = qualified[0]
        self._contracts[int(c.conId)] = c
        return {"conid": int(c.conId), "symbol": getattr(c, "symbol", vendor_symbol),
                "exchange": getattr(c, "primaryExchange", None) or getattr(c, "exchange", None),
                "currency": getattr(c, "currency", None),
                "market": attributes.get("market", "US")}  # fmt: skip

    def _stock(self, symbol: str, attributes: dict[str, Any]) -> Any:
        if self._contract_factory is not None:
            return self._contract_factory(symbol, attributes)
        import ib_async

        exchange, currency = attributes.get("exchange", "SMART"), attributes.get("currency", "USD")
        sec_type = str(attributes.get("sec_type", "STK")).upper()
        if sec_type == "OPT":
            return ib_async.Option(symbol, str(attributes["expiry"]), float(attributes["strike"]),
                                   str(attributes["right"]).upper()[:1], exchange,
                                   multiplier=str(attributes.get("multiplier", "100")),
                                   currency=currency)  # fmt: skip
        if sec_type == "IND":
            return ib_async.Index(symbol, attributes.get("exchange", "CBOE"), currency)
        return ib_async.Stock(symbol, exchange, currency)

    async def search(self, pattern: str) -> list[dict[str, Any]]:
        """reqMatchingSymbols: up to ~16 contract descriptions matching a symbol or name."""
        rows = await self._ib.reqMatchingSymbolsAsync(pattern) or []
        out = []
        for d in rows:
            c = getattr(d, "contract", None)
            if c is None:
                continue
            out.append({"conid": int(getattr(c, "conId", 0) or 0),
                        "symbol": getattr(c, "symbol", ""),
                        "sec_type": getattr(c, "secType", ""),
                        "exchange": (getattr(c, "primaryExchange", "")
                                     or getattr(c, "exchange", "")),
                        "currency": getattr(c, "currency", ""),
                        "description": getattr(c, "description", "") or "",
                        "derivatives": derivatives_of(d)})  # fmt: skip
        return out

    async def option_params(self, conid: int) -> list[dict[str, Any]]:
        """Option chain DEFINITIONS (expirations / strikes per exchange) for a resolved
        underlying: reqSecDefOptParams - no market data subscription needed, no quotes."""
        c = self._contracts[conid]
        rows = await self._ib.reqSecDefOptParamsAsync(
            getattr(c, "symbol", ""), "", getattr(c, "secType", "STK"), conid
        )
        return [
            {
                "exchange": getattr(r, "exchange", None),
                "trading_class": getattr(r, "tradingClass", None),
                "multiplier": getattr(r, "multiplier", None),
                "expirations": sorted(getattr(r, "expirations", []) or []),
                "strikes": sorted(getattr(r, "strikes", []) or []),
            }
            for r in rows
        ]

    async def snapshot(self, conids: list[int]) -> list[dict[str, Any]]:
        contracts = [self._contracts[c] for c in conids if c in self._contracts]
        tickers = await self._ib.reqTickersAsync(*contracts)
        return [ticker_to_row(t) for t in tickers]

    async def history(self, conid: int, bar: str, start: datetime, end: datetime,
                      outside_rth: bool, what: str) -> list[dict[str, Any]]:  # fmt: skip
        bars = await self._ib.reqHistoricalDataAsync(
            self._contracts[conid], endDateTime=end.astimezone(UTC),
            durationStr=tws_duration(start, end), barSizeSetting=TWS_BARS[bar],
            whatToShow=what, useRTH=not outside_rth, formatDate=2)  # fmt: skip
        return [bar_to_row(b) for b in bars]


def derivatives_of(description: Any) -> list[str]:
    return list(getattr(description, "derivativeSecTypes", None) or ())


def contract_key(symbol: str, attributes: Mapping[str, Any]) -> str:
    """Cache key: the vendor symbol plus what makes a derivative a different contract."""
    sec = str(attributes.get("sec_type", "STK")).upper()
    if sec == "OPT":
        return (f"{symbol}|OPT|{attributes.get('expiry')}|{attributes.get('strike')}|"
                f"{str(attributes.get('right', '')).upper()[:1]}")  # fmt: skip
    return symbol if sec == "STK" else f"{symbol}|{sec}"


__all__ = ["CODE", "IbkrProvider", "IbkrTwsBackend", "IbkrWebApiBackend", "contract_key",
           "feed_of", "map_tws_error"]  # fmt: skip
