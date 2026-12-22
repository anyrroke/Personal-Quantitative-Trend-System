"""Yahoo Finance adapter (via the unofficial `yfinance` library).

Price basis, verified against real data (NVDA 10:1 split, 2024-06-10):
* Yahoo "Open/High/Low/Close/Volume" are already SPLIT-adjusted -> stored as SPLIT.
* Yahoo "Adj Close" is split + dividend adjusted -> stored as SPLIT_DIVIDEND (close only).
* Yahoo delivers no unadjusted (NONE) prices for stocks/ETFs; requesting NONE for them
  raises NotSupportedError. Index levels are not adjusted -> stored as NONE.

The yfinance SDK is imported lazily so this module (and its descriptor) loads without it.
"""

import asyncio
import contextlib
import json
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

import pandas as pd

from pqp.calendar import ExchangeCalendar, get_calendar
from pqp.core.config import Settings
from pqp.core.enums import (
    AssetType,
    CorporateActionType,
    Interval,
    PriceAdjustment,
    ProviderState,
    VerificationStatus,
)
from pqp.core.financial_inputs import Consensus
from pqp.core.models import Bar, CorporateAction, Quote
from pqp.market_data.providers.base import (
    BarSeries,
    BarsRequest,
    Capability,
    CapabilitySpec,
    CorporateActionsProvider,
    CorporateActionsRequest,
    Entitlement,
    FeedType,
    FetchResult,
    HistoricalBarsProvider,
    Latency,
    MarketDataSource,
    MarketStatus,
    ProviderDescriptor,
    ProviderHealth,
    QuoteBatch,
    QuoteObservation,
    RawBatch,
    RawEnvelope,
    SymbolRef,
    TimestampBasis,
    calendar_market_status,
)
from pqp.market_data.providers.errors import (
    DataFormatError,
    NotSupportedError,
    ProviderError,
    ProviderUnavailableError,
    RateLimitedError,
    SymbolNotFoundError,
)
from pqp.market_data.resilience import HealthTracker

CODE = "yfinance"
ALL_TYPES = frozenset({AssetType.STOCK, AssetType.ETF, AssetType.INDEX})
YF_INTERVAL = {
    Interval.M1: "1m",
    Interval.M5: "5m",
    Interval.M15: "15m",
    Interval.H1: "1h",
    Interval.D1: "1d",
    Interval.W1: "1wk",
    Interval.MO1: "1mo",
}
# How far back Yahoo serves intraday data, and the largest span per request.
MAX_HISTORY = {
    Interval.M1: timedelta(days=30),
    Interval.M5: timedelta(days=60),
    Interval.M15: timedelta(days=60),
    Interval.H1: timedelta(days=730),
}
MAX_SPAN = {
    Interval.M1: timedelta(days=7),
    Interval.M5: timedelta(days=59),
    Interval.M15: timedelta(days=59),
    Interval.H1: timedelta(days=729),
}
# Safety margin so a request never starts exactly at Yahoo's limit and gets rejected.
HISTORY_MARGIN = timedelta(days=1)
PRICE_COLUMNS = ("Open", "High", "Low", "Close")
PRICE_PLACES = Decimal("0.000001")


class TickerLike(Protocol):
    def history(self, **kwargs: Any) -> pd.DataFrame: ...


TickerFactory = Callable[[str], TickerLike]


def _default_ticker_factory(symbol: str) -> TickerLike:
    import yfinance as yf

    yf.config.debug.hide_exceptions = False  # raise instead of printing and returning empty
    ticker: TickerLike = yf.Ticker(symbol)
    return ticker


def _decimal(value: Any, places: Decimal | None = PRICE_PLACES) -> Decimal | None:
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    d = Decimal(repr(f))
    return d.quantize(places) if places is not None else d


def _jsonable(value: Any) -> Any:
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if isinstance(value, pd.Timestamp | datetime):
        return value.isoformat()
    return value


def frame_to_payload(frame: pd.DataFrame) -> dict[str, Any]:
    """Lossless JSON form of what yfinance returned (index kept as ISO timestamps)."""
    return {
        "columns": [str(c) for c in frame.columns],
        "index": [_jsonable(ts) for ts in frame.index],
        "data": [[_jsonable(v) for v in row] for row in frame.itertuples(index=False, name=None)],
    }


def map_error(exc: BaseException, symbol: str) -> ProviderError:
    """Translate yfinance / HTTP-client failures into the provider error taxonomy."""
    name = type(exc).__name__
    text = str(exc)
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if name == "YFRateLimitError" or status == 429 or "429" in text or "Too Many Requests" in text:
        return RateLimitedError(CODE, f"{symbol}: {text or name}")
    if status == 404 or " 404" in text or name in ("YFTickerMissingError", "YFTzMissingError"):
        return SymbolNotFoundError(CODE, f"{symbol}: {text or name}")
    if name == "YFInvalidPeriodError":
        return NotSupportedError(CODE, f"{symbol}: {text}")
    if isinstance(exc, TimeoutError | ConnectionError | OSError) or name in (
        "Timeout",
        "ConnectionError",
        "RequestException",
        "HTTPError",
        "CurlError",
    ):
        return ProviderUnavailableError(CODE, f"{symbol}: {name}: {text}")
    return DataFormatError(CODE, f"{symbol}: unexpected {name}: {text}")


class YahooFinanceProvider(HistoricalBarsProvider, CorporateActionsProvider):
    descriptor = ProviderDescriptor(
        code=CODE,
        display_name="Yahoo Finance (yfinance)",
        capabilities=(
            CapabilitySpec(
                Capability.HISTORICAL_BARS,
                asset_types=ALL_TYPES,
                intervals=frozenset(YF_INTERVAL),
                latency=Latency.DELAYED,
                max_history={
                    **MAX_HISTORY,
                    Interval.D1: None,
                    Interval.W1: None,
                    Interval.MO1: None,
                },
                extended_hours=True,
                adjustments=frozenset(
                    {PriceAdjustment.NONE, PriceAdjustment.SPLIT, PriceAdjustment.SPLIT_DIVIDEND}
                ),
                notes="OHLCV split-adjusted; Adj Close split+dividend adjusted; "
                "NONE for indices only",
            ),
            CapabilitySpec(
                Capability.CORPORATE_ACTIONS,
                asset_types=frozenset({AssetType.STOCK, AssetType.ETF}),
                latency=Latency.END_OF_DAY,
                notes="Splits and cash dividends; dividend amounts are split-adjusted",
            ),
        ),
        sdk_module="yfinance",
    )

    def __init__(
        self,
        settings: Settings,
        *,
        ticker_factory: TickerFactory | None = None,
        calendar: ExchangeCalendar | None = None,
        timeout_s: float = 30.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        super().__init__(settings)
        self._ticker = ticker_factory or _default_ticker_factory
        self._calendar = calendar or get_calendar()
        self._timeout_s = timeout_s
        self._clock = clock or (lambda: datetime.now(UTC))

    def now(self) -> datetime:
        return self._clock()

    # ---- low level ------------------------------------------------------------------------

    async def _history(self, symbol: str, **params: Any) -> tuple[pd.DataFrame, RawEnvelope]:
        def call() -> pd.DataFrame:
            return self._ticker(symbol).history(timeout=self._timeout_s, **params)

        try:
            frame = await asyncio.to_thread(call)
        except Exception as exc:
            raise map_error(exc, symbol) from exc
        if not isinstance(frame, pd.DataFrame):
            raise DataFormatError(CODE, f"{symbol}: history() returned {type(frame).__name__}")
        received_at = self.now()
        request_params = {
            "symbol": symbol,
            **{
                k: (v.isoformat() if isinstance(v, datetime | date) else v)
                for k, v in params.items()
            },
        }
        raw = RawEnvelope(
            source=CODE,
            endpoint="Ticker.history",
            request_params=request_params,
            received_at=received_at,
            content_type="application/json; yfinance DataFrame (orient=split)",
            payload_json=frame_to_payload(frame),
        )
        return frame, raw

    # ---- bars ------------------------------------------------------------------------------

    def _windows(self, request: BarsRequest) -> tuple[list[tuple[datetime, datetime]], list[str]]:
        """Split the request into Yahoo-sized chunks; report what is beyond Yahoo's history."""
        start, end = request.start, min(request.end, self.now() + timedelta(days=1))
        unavailable: list[str] = []
        limit = MAX_HISTORY.get(request.interval)
        if limit is not None:
            earliest = self.now() - limit + HISTORY_MARGIN
            if start < earliest:
                unavailable.append(
                    f"{request.interval} before {earliest.isoformat()} is beyond Yahoo's "
                    f"{limit.days}-day intraday history (requested from {start.isoformat()})"
                )
                start = earliest
        if end <= start:
            return [], unavailable
        span = MAX_SPAN.get(request.interval)
        if span is None:
            return [(start, end)], unavailable
        windows = []
        cursor = start
        while cursor < end:
            windows.append((cursor, min(cursor + span, end)))
            cursor += span
        return windows, unavailable

    def bar_start(self, interval: Interval, vendor_ts: datetime) -> datetime:
        """Map Yahoo's label to the platform bar convention (pqp.calendar)."""
        if interval.is_intraday:
            return vendor_ts.astimezone(UTC)  # Yahoo labels intraday bars by start time
        local_day = vendor_ts.astimezone(self._calendar.tz).date()
        start = self._calendar.period_bar_start(interval, local_day)
        # No session (vendor bar on a holiday): keep the vendor label; quality flags it.
        return start if start is not None else vendor_ts.astimezone(UTC)

    def bar_end(self, interval: Interval, bar_start: datetime) -> datetime | None:
        if interval.is_intraday:
            session = self._calendar.session(self._calendar.local_date(bar_start))
            end = bar_start + interval.duration
            if session is not None:
                end = min(end, session.extended_close)
            return end
        day = self._calendar.local_date(bar_start)
        if interval is Interval.D1:
            first = last = day
        elif interval is Interval.W1:
            first = day - timedelta(days=day.weekday())
            last = first + timedelta(days=6)
        else:
            first = day.replace(day=1)
            last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        sessions = self._calendar.sessions(first, last)
        return sessions[-1].regular_close if sessions else None

    def _rows_to_bars(
        self, frame: pd.DataFrame, request: BarsRequest, received_at: datetime
    ) -> tuple[list[Bar], int]:
        """Returns (bars, empty_rows). Rows with no price at all are Yahoo's placeholder for
        "no data in this slot": they are not bars, so they are omitted (they stay in the raw
        payload) and gap detection reports the slot as missing."""
        missing = [c for c in (*PRICE_COLUMNS, "Volume") if c not in frame.columns]
        if missing:
            raise DataFormatError(
                CODE, f"{request.symbol.vendor_symbol}: missing columns {missing}"
            )
        is_index = request.symbol.asset_type is AssetType.INDEX
        primary = request.adjustment
        bars: list[Bar] = []
        empty = 0
        for ts, row in zip(frame.index, frame.to_dict(orient="records"), strict=True):
            vendor_ts = pd.Timestamp(ts).to_pydatetime()
            if vendor_ts.tzinfo is None:
                raise DataFormatError(CODE, f"{request.symbol.vendor_symbol}: naive timestamp {ts}")
            start = self.bar_start(request.interval, vendor_ts)
            if not request.start <= start < request.end:
                continue  # outside the requested window (Yahoo pads weekly/monthly ranges)
            if all(_decimal(row[c]) is None for c in PRICE_COLUMNS):
                empty += 1
                continue
            end = self.bar_end(request.interval, start)
            common = {
                "instrument_id": request.symbol.instrument_id,
                "source": CODE,
                "source_ts": vendor_ts,
                "received_at": received_at,
                "interval": request.interval,
                "bar_start_ts": start,
                "session": self._calendar.session_of(start)
                if request.interval.is_intraday
                else None,
                "is_final": end is not None and end <= received_at,
            }
            bars.append(
                Bar(
                    **common,
                    adjustment=primary,
                    open=_decimal(row["Open"]),
                    high=_decimal(row["High"]),
                    low=_decimal(row["Low"]),
                    close=_decimal(row["Close"]),
                    volume=_decimal(row["Volume"], places=None),
                )
            )
            if (
                PriceAdjustment.SPLIT_DIVIDEND in request.also_adjustments
                and not is_index
                and "Adj Close" in frame.columns
            ):
                # Yahoo only provides the adjusted close; other fields stay empty.
                bars.append(
                    Bar(
                        **common,
                        adjustment=PriceAdjustment.SPLIT_DIVIDEND,
                        close=_decimal(row["Adj Close"]),
                    )
                )
        return bars, empty

    async def fetch_bars(self, request: BarsRequest) -> FetchResult[Bar]:
        if request.interval not in YF_INTERVAL:
            raise NotSupportedError(CODE, f"interval {request.interval} not supported")
        is_index = request.symbol.asset_type is AssetType.INDEX
        if is_index and request.adjustment is not PriceAdjustment.NONE:
            raise NotSupportedError(CODE, "index levels are unadjusted; request NONE")
        if not is_index and request.adjustment is not PriceAdjustment.SPLIT:
            raise NotSupportedError(
                CODE,
                f"Yahoo OHLCV for {request.symbol.asset_type} is split-adjusted; request SPLIT "
                "(SPLIT_DIVIDEND close via also_adjustments). Unadjusted prices are not available.",
            )
        windows, unavailable = self._windows(request)
        batches: list[RawBatch[Bar]] = []
        for start, end in windows:
            vendor_start: datetime | date = start
            vendor_end: datetime | date = end
            if not request.interval.is_intraday:
                # Yahoo reads daily+ bounds as exchange-local dates; widen by a day on each
                # side and filter exactly on bar_start_ts so no boundary session is lost.
                vendor_start = (start - timedelta(days=1)).date()
                vendor_end = (end + timedelta(days=1)).date()
            frame, raw = await self._history(
                request.symbol.vendor_symbol,
                start=vendor_start,
                end=vendor_end,
                interval=YF_INTERVAL[request.interval],
                auto_adjust=False,
                back_adjust=False,
                actions=False,
                prepost=request.extended_hours,
                repair=False,
                keepna=True,
            )
            if frame.empty:
                unavailable.append(f"no data returned for {start.isoformat()} - {end.isoformat()}")
            bars, empty = self._rows_to_bars(frame, request, raw.received_at)
            if empty:
                unavailable.append(
                    f"{empty} empty vendor row(s) (no prices) omitted between "
                    f"{start.isoformat()} and {end.isoformat()}; kept in raw payload"
                )
            batches.append(RawBatch(raw=raw, records=tuple(bars)))
        return FetchResult(batches=tuple(batches), unavailable=tuple(unavailable))

    # ---- corporate actions -------------------------------------------------------------------

    async def fetch_corporate_actions(
        self, request: CorporateActionsRequest
    ) -> FetchResult[CorporateAction]:
        if request.symbol.asset_type is AssetType.INDEX:
            raise NotSupportedError(CODE, "indices have no corporate actions")
        frame, raw = await self._history(
            request.symbol.vendor_symbol,
            start=request.start,
            end=request.end,
            interval="1d",
            auto_adjust=False,
            actions=True,
            repair=False,
        )
        actions: list[CorporateAction] = []
        for ts, row in zip(frame.index, frame.to_dict(orient="records"), strict=True):
            vendor_ts = pd.Timestamp(ts).to_pydatetime()
            ex_date = vendor_ts.astimezone(self._calendar.tz).date()
            split = _decimal(row.get("Stock Splits"), places=None)
            dividend = _decimal(row.get("Dividends"), places=None)
            base = {
                "instrument_id": request.symbol.instrument_id,
                "source": CODE,
                "source_ts": vendor_ts,
                "received_at": raw.received_at,
                "ex_date": ex_date,
            }
            if split is not None and split != 0:
                actions.append(
                    CorporateAction(
                        **base, action_type=CorporateActionType.SPLIT, split_ratio=split
                    )
                )
            if dividend is not None and dividend != 0:
                actions.append(
                    CorporateAction(
                        **base,
                        action_type=CorporateActionType.CASH_DIVIDEND,
                        cash_amount=dividend,
                        details={"amount_basis": "split_adjusted"},
                    )
                )
        return FetchResult(batches=(RawBatch(raw=raw, records=tuple(actions)),))

    # ---- health ------------------------------------------------------------------------------

    async def verify(self) -> ProviderHealth:
        """Real minimal calls: 5 daily bars and recent actions for SPY (a liquid ETF)."""
        checked_at = self.now()
        started = time.monotonic()
        states: dict[Capability, ProviderState] = {}
        details: dict[str, Any] = {}
        for capability, params in (
            (Capability.HISTORICAL_BARS, {"period": "5d", "interval": "1d", "auto_adjust": False}),
            (Capability.CORPORATE_ACTIONS, {"period": "1y", "interval": "1d", "actions": True}),
        ):
            try:
                frame, _ = await self._history("SPY", **params)
                ok = not frame.empty
                states[capability] = ProviderState.OK if ok else ProviderState.ERROR
                details[capability.value] = {"rows": len(frame)}
            except ProviderError as exc:
                states[capability] = exc.state
                details[capability.value] = {"error": str(exc)}
        latency_ms = round((time.monotonic() - started) * 1000)
        overall = (
            ProviderState.OK
            if all(s is ProviderState.OK for s in states.values())
            else next(s for s in states.values() if s is not ProviderState.OK)
        )
        return ProviderHealth(
            source=CODE,
            checked_at=checked_at,
            state=overall,
            capabilities=states,
            latency_ms=latency_ms if overall is ProviderState.OK else None,
            message=None if overall is ProviderState.OK else json.dumps(details)[:500],
            details=details,
        )


# ---- Phase 3C-R2 (2026-12-12): Yahoo as a read-only MarketDataSource ----------------------------
# Quote snapshots (fast_info: NO event time -> TimestampBasis.RECEIVED, feed UNKNOWN), historical
# bars delegated to YahooFinanceProvider above (same Phase 3B adjustment rules) and option chains
# (per-contract lastTradeDate = event time). Unofficial endpoints; no credential.
MARKET_CODE = "yahoo_market"


def _mdec(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


@dataclass(frozen=True)
class OptionQuote:
    contract: str
    underlying: str
    expiry: date
    right: str  # CALL / PUT
    strike: Decimal | None
    last: Decimal | None
    bid: Decimal | None
    ask: Decimal | None
    volume: Decimal | None
    open_interest: Decimal | None
    implied_volatility: Decimal | None
    last_trade_at: datetime | None  # event time of the last trade (aware) - None if unknown
    currency: str | None
    feed: FeedType = FeedType.UNKNOWN


@dataclass(frozen=True)
class OptionChain:
    underlying: str
    expiry: date
    received_at: datetime
    contracts: tuple[OptionQuote, ...]
    expirations_available: tuple[str, ...] = ()
    source: str = MARKET_CODE
    raw: RawEnvelope | None = field(default=None, repr=False)


class YahooMarketSource(MarketDataSource):
    descriptor = ProviderDescriptor(
        code=MARKET_CODE,
        display_name="Yahoo Finance via yfinance (quotes / bars / options; unofficial, no key)",
        capabilities=(
            CapabilitySpec(Capability.QUOTE_SNAPSHOT,
                           asset_types=frozenset({AssetType.STOCK, AssetType.ETF,
                                                  AssetType.INDEX}),
                           latency=Latency.UNKNOWN,
                           notes="fast_info: no event time (RECEIVED basis), feed UNKNOWN"),
            CapabilitySpec(Capability.HISTORICAL_BARS,
                           asset_types=frozenset({AssetType.STOCK, AssetType.ETF,
                                                  AssetType.INDEX}),
                           intervals=frozenset({Interval.M15, Interval.H1, Interval.D1,
                                                Interval.W1, Interval.MO1}),
                           latency=Latency.END_OF_DAY,
                           adjustments=frozenset({PriceAdjustment.NONE, PriceAdjustment.SPLIT}),
                           notes="delegates to the Phase 3B YahooFinanceProvider"),
        ),
        credentials=(),
        sdk_module="yfinance",
    )  # fmt: skip

    def __init__(self, settings: Settings, *, ticker_factory: TickerFactory | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        super().__init__(settings)
        self._ticker: TickerFactory = ticker_factory or _default_ticker_factory
        self._clock = clock or (lambda: datetime.now(UTC))
        self._bars = YahooFinanceProvider(settings, ticker_factory=self._ticker, clock=self._clock)
        self.health = HealthTracker(MARKET_CODE)

    def now(self) -> datetime:
        return self._clock()

    # ---- quotes ------------------------------------------------------------------------------

    def _fast(self, symbol: str) -> dict[str, Any]:
        t: Any = self._ticker(symbol)
        fi = t.fast_info
        return {k: fi.get(k) if hasattr(fi, "get") else getattr(fi, k, None)
                for k in ("lastPrice", "open", "dayHigh", "dayLow", "lastVolume",
                          "previousClose", "currency", "exchange")}  # fmt: skip

    async def get_quotes(self, symbols: tuple[SymbolRef, ...]) -> QuoteBatch:
        out, unavailable, native = [], [], {}
        for ref in symbols:
            try:
                f = await asyncio.to_thread(self._fast, ref.vendor_symbol)
            except Exception as exc:
                unavailable.append(f"{ref.vendor_symbol}: {type(exc).__name__}")
                continue
            last = _mdec(f.get("lastPrice"))
            if last is None:
                unavailable.append(f"{ref.vendor_symbol}: no last price")
                continue
            now = self.now()
            q = Quote(source=MARKET_CODE, source_ts=now, received_at=now,
                      instrument_id=ref.instrument_id,
                      last_price=last, open=_mdec(f.get("open")), high=_mdec(f.get("dayHigh")),
                      low=_mdec(f.get("dayLow")), volume=_mdec(f.get("lastVolume")),
                      prev_close=_mdec(f.get("previousClose")))  # fmt: skip
            native[ref.vendor_symbol] = {k: (str(v) if v is not None else None)
                                         for k, v in f.items()}  # fmt: skip
            out.append(QuoteObservation(q, ref.vendor_symbol, f.get("currency"),
                                        f.get("exchange"), FeedType.UNKNOWN, Entitlement.UNKNOWN,
                                        TimestampBasis.RECEIVED,
                                        native[ref.vendor_symbol]))  # fmt: skip
        if symbols and not out:
            err = ProviderUnavailableError(MARKET_CODE, "; ".join(unavailable)[:300])
            self.health.failure(self.now(), err)
            raise err
        self.health.success(self.now())
        raw = RawEnvelope(source=MARKET_CODE, endpoint="fast_info", received_at=self.now(),
                          request_params={"symbols": [r.vendor_symbol for r in symbols]},
                          payload_json=native)  # fmt: skip
        return QuoteBatch(tuple(out), (raw,), tuple(unavailable))

    # ---- bars (Phase 3B rules) ---------------------------------------------------------------

    async def get_historical_bars(self, request: BarsRequest) -> BarSeries:
        if request.symbol.asset_type is not AssetType.INDEX and (
                request.adjustment is PriceAdjustment.NONE):  # fmt: skip
            request = request.model_copy(update={"adjustment": PriceAdjustment.SPLIT})
        result = await self._bars.fetch_bars(request)
        intraday = request.interval.is_intraday  # R9: 15m / 1h (Yahoo: 60 / 730 days, delayed)
        basis = TimestampBasis.VENDOR_AWARE if intraday else TimestampBasis.VENDOR_SESSION_DATE
        rule = ("yahoo: intraday bars, vendor epoch start -> calendar session grid (Phase 3B); "
                "delayed, not real time" if intraday else
                "yahoo: daily+ bars dated by session -> regular open (Phase 3B)")  # fmt: skip
        return BarSeries(MARKET_CODE, request.symbol.instrument_id, request.symbol.vendor_symbol,
                         request.interval, request.adjustment, None, FeedType.HISTORICAL,
                         basis, rule,
                         result.records, tuple(b.raw for b in result.batches),
                         result.unavailable)  # fmt: skip

    async def get_corporate_actions(self, symbol: SymbolRef, start: date, end: date
                                    ) -> tuple[CorporateAction, ...]:  # fmt: skip
        """R9: splits / cash dividends (Yahoo gives ex-dates only - no declaration time)."""
        result = await self._bars.fetch_corporate_actions(
            CorporateActionsRequest(symbol=symbol, start=start, end=end)
        )
        return tuple(result.records)

    # ---- options -----------------------------------------------------------------------------

    def _chain(self, symbol: str, expiry: str | None) -> tuple[tuple[str, ...], str, Any]:
        t: Any = self._ticker(symbol)
        exps = tuple(t.options or ())
        if not exps:
            raise DataFormatError(MARKET_CODE, f"{symbol}: no option expirations")
        chosen = expiry or exps[0]
        return exps, chosen, t.option_chain(chosen)

    async def get_option_chain(self, symbol: str, expiry: str | None = None) -> OptionChain:
        exps, chosen, chain = await asyncio.to_thread(self._chain, symbol, expiry)
        received = self.now()
        contracts: list[OptionQuote] = []
        for right, frame in (("CALL", chain.calls), ("PUT", chain.puts)):
            for row in frame.to_dict("records"):
                ltd = row.get("lastTradeDate")
                when = ltd.to_pydatetime() if hasattr(ltd, "to_pydatetime") else None
                if when is not None and when.tzinfo is None:
                    when = None  # zone unknown: never guessed
                contracts.append(OptionQuote(
                    str(row.get("contractSymbol")), symbol, date.fromisoformat(chosen), right,
                    _mdec(row.get("strike")), _mdec(row.get("lastPrice")), _mdec(row.get("bid")),
                    _mdec(row.get("ask")), _mdec(row.get("volume")), _mdec(row.get("openInterest")),
                    _mdec(row.get("impliedVolatility")),
                    when.astimezone(UTC) if when else None, row.get("currency")))  # fmt: skip
        raw = RawEnvelope(source=MARKET_CODE, endpoint="option_chain", received_at=received,
                          request_params={"symbol": symbol, "expiry": chosen},
                          payload_json={"contracts": len(contracts)})  # fmt: skip
        return OptionChain(symbol, date.fromisoformat(chosen), received, tuple(contracts), exps,
                           raw=raw)  # fmt: skip

    # ---- status ------------------------------------------------------------------------------

    # ---- analyst consensus (street-v1) -----------------------------------------------------

    def _consensus(self, symbol: str) -> Consensus:
        t: Any = self._ticker(symbol)
        info = t.info or {}

        def f(v: Any) -> float | None:
            try:
                x = float(v)
            except (TypeError, ValueError):
                return None
            return x if x == x and x not in (float("inf"), float("-inf")) else None  # no NaN

        targets = getattr(t, "analyst_price_targets", None) or {}
        eps = getattr(t, "earnings_estimate", None)
        rev = getattr(t, "revenue_estimate", None)

        def cell(df: Any, row: str, col: str) -> float | None:
            try:
                return f(df.loc[row, col])
            except Exception:
                return None

        recs: list[tuple[str, int]] = []
        rs: Any = getattr(t, "recommendations_summary", None)
        try:
            first = rs.iloc[0]
            recs = [(k, int(first[k])) for k in ("strongBuy", "buy", "hold", "sell", "strongSell")]
        except Exception:
            recs = []
        n = cell(eps, "+1y", "numberOfAnalysts")
        return Consensus(
            source="yahoo", received_at=self._clock(),
            target_mean=f(targets.get("mean")), target_median=f(targets.get("median")),
            target_low=f(targets.get("low")), target_high=f(targets.get("high")),
            analysts=int(a) if (a := f(info.get("numberOfAnalystOpinions"))) else None,
            eps_current=cell(eps, "0y", "avg"), eps_next=cell(eps, "+1y", "avg"),
            eps_year_ago=cell(eps, "0y", "yearAgoEps"),
            eps_analysts=int(n) if n else None,
            revenue_current=cell(rev, "0y", "avg"), revenue_next=cell(rev, "+1y", "avg"),
            revenue_year_ago=cell(rev, "0y", "yearAgoRevenue"),
            recommendations=tuple(recs), forward_pe=f(info.get("forwardPE")),
            trailing_pe=f(info.get("trailingPE")), ev_to_ebitda=f(info.get("enterpriseToEbitda")),
        )  # fmt: skip

    async def analyst_consensus(self, symbol: str) -> Consensus:
        """Yahoo's published analyst consensus (targets, EPS / revenue estimates, P/E)."""
        return await asyncio.to_thread(self._consensus, symbol)

    async def trailing_pe(self, symbol: str) -> float | None:
        """Trailing P/E as Yahoo publishes it (ETFs: of the holdings)."""
        t: Any = self._ticker(symbol)
        info = await asyncio.to_thread(lambda: t.info or {})
        v = info.get("trailingPE")
        return float(v) if isinstance(v, (int, float)) and v == v else None

    async def get_market_status(self, market: str) -> MarketStatus:
        return calendar_market_status(MARKET_CODE, market, self.now())

    def get_provider_health(self) -> ProviderHealth:
        return self.health.snapshot(self.now(), (Capability.QUOTE_SNAPSHOT,
                                                 Capability.HISTORICAL_BARS))  # fmt: skip

    async def verify(self) -> ProviderHealth:
        ref = SymbolRef(
            instrument_id=0,
            vendor_symbol="SPY",
            asset_type=AssetType.ETF,
            verification=VerificationStatus.UNVERIFIED,
        )
        with contextlib.suppress(Exception):  # the outcome is recorded by the health tracker
            await self.get_quotes((ref,))
        return self.get_provider_health()
