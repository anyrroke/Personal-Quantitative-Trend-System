"""Provider interfaces. The only contract between vendor adapters and the rest of the platform.

An adapter (one module per vendor under this package) subclasses `Provider` plus one
capability interface per thing it can do, and declares what it supports in a
`ProviderDescriptor`. Adapters:

* receive vendor symbols already resolved by the registry (`SymbolRef`) - they never query
  the database or the instrument registry;
* return normalized pydantic models (pqp.core.models) grouped with the raw payload they
  came from (`RawBatch`), so lineage raw -> normalized is preserved;
* translate every vendor failure into pqp.market_data.providers.errors;
* do no cross-source logic, no priority decisions, no persistence.

All I/O methods are async. Adapters around blocking SDKs run them in a worker thread.
"""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any, ClassVar, Generic, Protocol, TypeVar, runtime_checkable

from pydantic import Field, model_validator

from pqp.core.config import Settings
from pqp.core.enums import (
    AssetType,
    DataCategory,
    Interval,
    MarketSession,
    PriceAdjustment,
    ProviderState,
    StatementType,
    VerificationStatus,
)
from pqp.core.models import (
    Bar,
    CorporateAction,
    DomainModel,
    Filing,
    FinancialFact,
    FundamentalMetric,
    MacroObservation,
    OrderBook,
    Quote,
    SourcedData,
    Trade,
)
from pqp.core.models.base import SourceCode, UtcDatetime
from pqp.core.models.pit import MacroSeriesInfo, MacroVintageValue, XbrlFact
from pqp.market_data.providers.errors import DataFormatError


class Capability(StrEnum):
    QUOTE_SNAPSHOT = "QUOTE_SNAPSHOT"
    QUOTE_STREAM = "QUOTE_STREAM"  # quotes / trades / depth pushed over a connection
    HISTORICAL_BARS = "HISTORICAL_BARS"
    CORPORATE_ACTIONS = "CORPORATE_ACTIONS"
    FUNDAMENTALS = "FUNDAMENTALS"  # vendor metrics: market cap, shares, ratios
    FINANCIAL_STATEMENTS = "FINANCIAL_STATEMENTS"  # reported statement line items
    FILINGS = "FILINGS"
    MACRO_SERIES = "MACRO_SERIES"


# Which ref.source_priority category governs each capability. FINANCIAL_STATEMENTS shares
# FUNDAMENTAL until migration 0004 adds a dedicated category (see architecture doc).
CAPABILITY_CATEGORY: Mapping[Capability, DataCategory] = {
    Capability.QUOTE_SNAPSHOT: DataCategory.QUOTE,
    Capability.QUOTE_STREAM: DataCategory.QUOTE,
    Capability.HISTORICAL_BARS: DataCategory.BAR,
    Capability.CORPORATE_ACTIONS: DataCategory.CORPORATE_ACTION,
    Capability.FUNDAMENTALS: DataCategory.FUNDAMENTAL,
    Capability.FINANCIAL_STATEMENTS: DataCategory.FUNDAMENTAL,
    Capability.FILINGS: DataCategory.FILING,
    Capability.MACRO_SERIES: DataCategory.MACRO,
}


class Latency(StrEnum):
    REALTIME = "REALTIME"
    DELAYED = "DELAYED"  # typically 15 minutes
    END_OF_DAY = "END_OF_DAY"
    UNKNOWN = "UNKNOWN"  # not verified yet


# ---- capability declaration ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CapabilitySpec:
    """What one provider can do for one capability, as documented by the vendor.

    `max_history` maps an interval to the oldest data reachable (None = unlimited /
    unknown). Declarations are claims; Provider.verify() checks them against the real API.
    """

    capability: Capability
    asset_types: frozenset[AssetType]
    intervals: frozenset[Interval] = frozenset()
    latency: Latency = Latency.UNKNOWN
    max_history: Mapping[Interval, timedelta | None] = field(default_factory=dict)
    extended_hours: bool = False
    # Price bases the vendor actually delivers (bars). NONE = unadjusted.
    adjustments: frozenset[PriceAdjustment] = frozenset({PriceAdjustment.NONE})
    notes: str = ""

    def supports(
        self, asset_type: AssetType | None = None, interval: Interval | None = None
    ) -> bool:
        if asset_type is not None and asset_type not in self.asset_types:
            return False
        return interval is None or interval in self.intervals


@dataclass(frozen=True, slots=True)
class ProviderDescriptor:
    code: str  # == ref.data_sources.code
    display_name: str
    capabilities: tuple[CapabilitySpec, ...]
    credentials: tuple[str, ...] = ()  # Settings field names; values never live here
    sdk_module: str | None = None  # optional extra that must be importable

    def spec(self, capability: Capability) -> CapabilitySpec | None:
        return next((c for c in self.capabilities if c.capability is capability), None)

    def supports(
        self,
        capability: Capability,
        asset_type: AssetType | None = None,
        interval: Interval | None = None,
    ) -> bool:
        spec = self.spec(capability)
        return spec is not None and spec.supports(asset_type, interval)


# ---- requests ------------------------------------------------------------------------------


class SymbolRef(DomainModel):
    """An instrument as one vendor names it, resolved from ref.symbol_mappings."""

    instrument_id: int
    vendor_symbol: str = Field(min_length=1, max_length=64)
    asset_type: AssetType
    verification: VerificationStatus
    attributes: dict[str, Any] = Field(default_factory=dict)  # e.g. IBKR sec_type


class BarsRequest(DomainModel):
    symbol: SymbolRef
    interval: Interval
    start: UtcDatetime
    end: UtcDatetime  # exclusive
    adjustment: PriceAdjustment = PriceAdjustment.NONE
    # Extra bases to return if the same vendor response contains them (no extra calls),
    # e.g. Yahoo's "Adj Close" (SPLIT_DIVIDEND) next to split-adjusted OHLCV (SPLIT).
    also_adjustments: tuple[PriceAdjustment, ...] = ()
    extended_hours: bool = False

    @model_validator(mode="after")
    def _ordered(self) -> "BarsRequest":
        if self.end <= self.start:
            raise ValueError("end must be after start")
        return self

    @property
    def adjustments(self) -> frozenset[PriceAdjustment]:
        return frozenset({self.adjustment, *self.also_adjustments})


class QuotesRequest(DomainModel):
    symbols: tuple[SymbolRef, ...] = Field(min_length=1)


class CorporateActionsRequest(DomainModel):
    symbol: SymbolRef
    start: date
    end: date


class FundamentalsRequest(DomainModel):
    symbol: SymbolRef
    metrics: tuple[str, ...] = ()  # empty = everything the vendor offers


class StatementsRequest(DomainModel):
    symbol: SymbolRef
    statements: tuple[StatementType, ...] = (
        StatementType.INCOME,
        StatementType.BALANCE,
        StatementType.CASHFLOW,
    )
    quarterly: bool = True
    since: date | None = None


class FilingsRequest(DomainModel):
    symbol: SymbolRef  # for SEC, vendor_symbol is the CIK
    form_types: tuple[str, ...] = ()
    since: date | None = None


class MacroRequest(DomainModel):
    source_series_id: str = Field(min_length=1, max_length=64)
    start: date | None = None
    end: date | None = None
    vintages: bool = False  # all historical vintages (point-in-time) vs latest only


# ---- results and lineage -------------------------------------------------------------------


class RawEnvelope(DomainModel):
    """Exactly what the vendor returned, ready for raw.payloads (append-only)."""

    source: SourceCode
    endpoint: str = Field(min_length=1, max_length=128)
    request_params: dict[str, Any] = Field(default_factory=dict)
    received_at: UtcDatetime
    http_status: int | None = None
    content_type: str | None = None
    payload_json: dict[str, Any] | list[Any] | None = None
    payload_text: str | None = None

    @model_validator(mode="after")
    def _has_payload(self) -> "RawEnvelope":
        if self.payload_json is None and self.payload_text is None:
            raise ValueError("raw envelope needs payload_json or payload_text")
        return self


T = TypeVar("T", bound=SourcedData)


class RawBatch(DomainModel, Generic[T]):
    """Normalized records together with the single raw payload they were parsed from."""

    raw: RawEnvelope
    records: tuple[T, ...]


class FetchResult(DomainModel, Generic[T]):
    batches: tuple[RawBatch[T], ...] = ()
    # Request ranges the vendor could not serve (e.g. beyond max history), never silently
    # dropped: the ingestion layer records them as MISSING data-quality events.
    unavailable: tuple[str, ...] = ()

    @property
    def records(self) -> tuple[T, ...]:
        return tuple(r for b in self.batches for r in b.records)


class ProviderHealth(DomainModel):
    """Outcome of a real verify() call; persisted to dq.provider_status per capability."""

    source: SourceCode
    checked_at: UtcDatetime
    state: ProviderState
    capabilities: dict[Capability, ProviderState] = Field(default_factory=dict)
    latency_ms: int | None = None
    message: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


# ---- stream messages ----------------------------------------------------------------------


class ConnectionState(StrEnum):
    CONNECTING = "CONNECTING"
    CONNECTED = "CONNECTED"
    DISCONNECTED = "DISCONNECTED"


class ConnectionEvent(DomainModel):
    source: SourceCode
    state: ConnectionState
    at: UtcDatetime
    reason: str | None = None


StreamMessage = Quote | Trade | OrderBook | ConnectionEvent


# ---- interfaces ---------------------------------------------------------------------------


class Provider(ABC):
    """Base for every adapter. Construction must not do network I/O."""

    descriptor: ClassVar[ProviderDescriptor]

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @property
    def code(self) -> str:
        return self.descriptor.code

    @abstractmethod
    async def verify(self) -> ProviderHealth:
        """Make real, minimal API calls proving credentials, permissions and each declared
        capability. Must never report OK without a successful call."""

    async def aclose(self) -> None:  # noqa: B027 - optional hook
        """Release connections. Called on graceful shutdown."""

    def now(self) -> datetime:
        return datetime.now(UTC)

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        descriptor = cls.__dict__.get("descriptor")
        if descriptor is None:
            return  # abstract capability interfaces / intermediate bases
        declared = {c.capability for c in descriptor.capabilities}
        implemented = implemented_capabilities(cls)
        if declared != implemented:
            raise TypeError(
                f"{cls.__name__}: declared capabilities {sorted(declared)} do not match "
                f"implemented interfaces {sorted(implemented)}"
            )


class QuoteSnapshotProvider(Provider):
    @abstractmethod
    async def fetch_quotes(self, request: QuotesRequest) -> FetchResult[Quote]: ...


class QuoteStreamProvider(Provider):
    """Push connection. Reconnects are driven by the stream supervisor (realtime package),
    not by the adapter: it only connects, (un)subscribes and yields messages, emitting a
    ConnectionEvent whenever the link state changes."""

    @abstractmethod
    async def connect(self) -> None: ...

    @abstractmethod
    async def subscribe(self, symbols: tuple[SymbolRef, ...]) -> None: ...

    @abstractmethod
    async def unsubscribe(self, symbols: tuple[SymbolRef, ...]) -> None: ...

    @abstractmethod
    def messages(self) -> AsyncIterator[StreamMessage]: ...


class HistoricalBarsProvider(Provider):
    @abstractmethod
    async def fetch_bars(self, request: BarsRequest) -> FetchResult[Bar]: ...


class CorporateActionsProvider(Provider):
    @abstractmethod
    async def fetch_corporate_actions(
        self, request: CorporateActionsRequest
    ) -> FetchResult[CorporateAction]: ...


class FundamentalsProvider(Provider):
    @abstractmethod
    async def fetch_fundamentals(
        self, request: FundamentalsRequest
    ) -> FetchResult[FundamentalMetric]: ...


class FinancialStatementsProvider(Provider):
    @abstractmethod
    async def fetch_statements(self, request: StatementsRequest) -> FetchResult[FinancialFact]: ...


class FilingsProvider(Provider):
    @abstractmethod
    async def fetch_filings(self, request: FilingsRequest) -> FetchResult[Filing]: ...


class MacroDataProvider(Provider):
    @abstractmethod
    async def fetch_macro(self, request: MacroRequest) -> FetchResult[MacroObservation]: ...


# ---- point-in-time ingestion contracts (P2 R2) ---------------------------------------------
# What PitIngestionService needs from a source. Structural (Protocol), so the service depends
# on this contract only - never on an adapter class, HTTP, retry or rate-limit code.


@dataclass(frozen=True, slots=True)
class XbrlCompanyFacts:
    """Everything one company's ingestion needs, fetched as a unit (all pages included)."""

    cik: str
    entity_name: str | None
    fiscal_year_end: str | None  # "MMDD" from the submissions; None if not reported
    facts: "FetchResult[XbrlFact]"


@runtime_checkable
class XbrlFactsSource(Protocol):
    @property
    def code(self) -> str: ...

    async def fetch_xbrl_company(self, cik: str) -> XbrlCompanyFacts: ...


@runtime_checkable
class MacroVintageSource(Protocol):
    @property
    def code(self) -> str: ...

    async def fetch_series_info(self, series_id: str) -> tuple[MacroSeriesInfo, RawEnvelope]: ...

    async def fetch_vintages(self, request: MacroRequest) -> "FetchResult[MacroVintageValue]": ...


# ---- broker market data contract (Phase 3C) ------------------------------------------------
# One read-only contract for Longbridge, IBKR and RockFlow. The normalized Quote / Bar models
# map 1:1 to md tables and stay unchanged; what a broker feed adds (feed type, entitlement,
# currency, how the event time was obtained, the vendor's native fields) travels next to them.


class FeedType(StrEnum):
    """What kind of price the vendor delivered (never inferred from latency alone)."""

    REALTIME = "REALTIME"
    DELAYED = "DELAYED"  # typically 15-20 minutes
    FROZEN = "FROZEN"  # last value recorded at the close, served while the market is shut
    DELAYED_FROZEN = "DELAYED_FROZEN"
    HISTORICAL = "HISTORICAL"  # bars from a history endpoint
    UNKNOWN = "UNKNOWN"  # the vendor does not say; must not be treated as real time


class Entitlement(StrEnum):
    GRANTED = "GRANTED"
    DELAYED_ONLY = "DELAYED_ONLY"
    NOT_ENTITLED = "NOT_ENTITLED"
    UNKNOWN = "UNKNOWN"


class TimestampBasis(StrEnum):
    """How `source_ts` was obtained - the receive time is never passed off as event time."""

    VENDOR_AWARE = "VENDOR_AWARE"  # vendor event time with an explicit zone / epoch
    VENDOR_NAIVE_ASSUMED_UTC = "VENDOR_NAIVE_ASSUMED_UTC"  # naive vendor time read as UTC
    # naive vendor time in this machine's local zone (an SDK that converts to local time;
    # Longbridge, live-checked 2026-12-22: bars 4 h late on a UTC+4 machine when read as UTC)
    VENDOR_NAIVE_LOCAL = "VENDOR_NAIVE_LOCAL"
    VENDOR_SESSION_DATE = "VENDOR_SESSION_DATE"  # daily+ bar dated by session; start = open
    RECEIVED = "RECEIVED"  # no vendor event time: source_ts == received_at, latency unknown


@dataclass(frozen=True, slots=True)
class QuoteObservation:
    quote: Quote
    vendor_symbol: str
    currency: str | None
    exchange: str | None  # vendor's exchange / market code as delivered
    feed: FeedType
    entitlement: Entitlement
    timestamp_basis: TimestampBasis
    vendor_fields: Mapping[str, Any] = field(default_factory=dict)  # native, never merged

    @property
    def latency(self) -> timedelta | None:
        if self.timestamp_basis is TimestampBasis.RECEIVED:
            return None
        return self.quote.latency


@dataclass(frozen=True, slots=True)
class QuoteBatch:
    observations: tuple[QuoteObservation, ...]
    raw: tuple["RawEnvelope", ...]
    unavailable: tuple[str, ...] = ()  # symbols / fields the vendor could not serve


@dataclass(frozen=True, slots=True)
class BarSeries:
    source: str
    instrument_id: int
    vendor_symbol: str
    interval: Interval
    adjustment: PriceAdjustment
    currency: str | None
    feed: FeedType
    timestamp_basis: TimestampBasis
    bar_time_rule: str  # how the vendor's bar time became bar_start_ts (documented per source)
    bars: tuple[Bar, ...]
    raw: tuple["RawEnvelope", ...]
    unavailable: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LatestPrice:
    source: str
    instrument_id: int
    vendor_symbol: str
    price: Decimal
    source_ts: datetime
    received_at: datetime
    feed: FeedType
    currency: str | None
    timestamp_basis: TimestampBasis


@dataclass(frozen=True, slots=True)
class MarketStatus:
    source: str
    market: str  # vendor-neutral market code: US, HK, CN, SG
    session: MarketSession | None  # None = unknown
    as_of: datetime
    basis: str  # "vendor" | "calendar" | "unknown"
    detail: str = ""


class MarketDataSource(QuoteSnapshotProvider, HistoricalBarsProvider):
    """Unified, READ-ONLY broker market data contract (Phase 3C).

    Implementations must never expose order, account, funding or currency-exchange
    operations. `fetch_quotes` / `fetch_bars` (the registry capabilities) are derived from
    the richer `get_*` methods so lineage (raw envelopes) is kept on both paths."""

    @abstractmethod
    async def get_quotes(self, symbols: tuple[SymbolRef, ...]) -> QuoteBatch: ...

    @abstractmethod
    async def get_historical_bars(self, request: BarsRequest) -> BarSeries: ...

    @abstractmethod
    async def get_market_status(self, market: str) -> MarketStatus: ...

    @abstractmethod
    def get_provider_health(self) -> ProviderHealth:
        """Current state WITHOUT network I/O (verify() is the one that calls the vendor)."""

    async def get_latest_price(self, symbol: SymbolRef) -> LatestPrice:
        batch = await self.get_quotes((symbol,))
        obs = next((o for o in batch.observations
                    if o.quote.instrument_id == symbol.instrument_id), None)  # fmt: skip
        if obs is None or obs.quote.last_price is None:
            raise DataFormatError(self.code, f"no last price for {symbol.vendor_symbol}")
        q, price = obs.quote, obs.quote.last_price
        return LatestPrice(self.code, symbol.instrument_id, symbol.vendor_symbol,
                           price, q.source_ts, q.received_at, obs.feed, obs.currency,
                           obs.timestamp_basis)  # fmt: skip

    async def fetch_quotes(self, request: QuotesRequest) -> "FetchResult[Quote]":
        batch = await self.get_quotes(request.symbols)
        quotes = tuple(o.quote for o in batch.observations)
        if not batch.raw:
            return FetchResult[Quote](batches=(), unavailable=batch.unavailable)
        batches = [RawBatch[Quote](raw=batch.raw[0], records=quotes)]
        batches += [RawBatch[Quote](raw=r, records=()) for r in batch.raw[1:]]
        return FetchResult[Quote](batches=tuple(batches), unavailable=batch.unavailable)

    async def fetch_bars(self, request: BarsRequest) -> "FetchResult[Bar]":
        series = await self.get_historical_bars(request)
        if not series.raw:
            return FetchResult[Bar](batches=(), unavailable=series.unavailable)
        batches = [RawBatch[Bar](raw=series.raw[0], records=series.bars)]
        batches += [RawBatch[Bar](raw=r, records=()) for r in series.raw[1:]]
        return FetchResult[Bar](batches=tuple(batches), unavailable=series.unavailable)


# Vendor-neutral market code -> pqp.calendar code. Markets with a lunch break (HK, CN) are
# not supported by the calendar layer yet (R-1.1): their status is reported as unknown.
MARKET_CALENDARS: Mapping[str, str] = {"US": "NYSE"}


def calendar_market_status(source: str, market: str, now: datetime) -> MarketStatus:
    """Market session from pqp.calendar (no vendor call). Unknown markets -> session None."""
    code = MARKET_CALENDARS.get(market.upper())
    if code is None:
        return MarketStatus(source, market.upper(), None, now, "unknown",
                            f"no calendar for market {market!r}")  # fmt: skip
    from pqp.calendar import get_calendar  # calendar layer, imported on use

    return MarketStatus(source, market.upper(), get_calendar(code).session_of(now), now,
                        "calendar", code)  # fmt: skip


def session_date_of(raw: Any, cal: Any) -> date | None:
    """Session date of a vendor's daily+ bar stamp, without the classic one-day shift:
    a date, a date-only string, a zone-less datetime or an exact 00:00 UTC instant is a DATE
    label (taken as is); any other aware instant / epoch is converted to the exchange date."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        instant = raw
    elif isinstance(raw, date):
        return raw
    elif isinstance(raw, str) and len(raw.strip()) == 8 and raw.strip().isdigit():
        text = raw.strip()  # TWS daily bars: YYYYMMDD (checked before the epoch branch)
        return date(int(text[:4]), int(text[4:6]), int(text[6:]))
    elif isinstance(raw, (int, float, Decimal)) or (isinstance(raw, str) and raw.isdigit()):
        n = float(raw)
        instant = datetime.fromtimestamp(n / 1000 if n > 1e11 else n, UTC)
    else:
        text = str(raw).strip()
        if len(text) == 10:
            return date.fromisoformat(text)
        instant = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if instant.tzinfo is None or instant.utcoffset() is None:
        return instant.date()
    utc_instant = instant.astimezone(UTC)
    if utc_instant.time() == datetime.min.time():
        return utc_instant.date()  # midnight UTC = a date label, not an event time
    return cal.local_date(utc_instant)  # type: ignore[no-any-return]


def classify_bar_stamping(interval: Interval, stamps: Sequence[datetime], cal: Any,
                          extended: bool = False) -> tuple[timedelta, str]:  # fmt: skip
    """Are a vendor's intraday bar times bar STARTS or bar ENDS? Returns (shift to subtract,
    rule text). On a uniform grid both readings fit, so the evidence is the session boundary:
    a day's first bar AT the open (start), one interval after it with nothing at the open
    (end), or a bar stamped exactly at the close (end). No evidence -> AMBIGUOUS, read as
    start and say so (the rule text travels with the series)."""
    step = interval.duration
    if cal is None or not stamps:
        return timedelta(0), "intraday: vendor time taken as bar start (no calendar check)"
    by_day: dict[date, list[datetime]] = {}
    for t in stamps:
        by_day.setdefault(cal.local_date(t), []).append(t)
    start_votes = end_votes = 0
    for day, ts in by_day.items():
        session = cal.session(day)
        if session is None:
            continue
        opens = [session.regular_open]
        closes = [session.regular_close]
        if extended:
            opens += [x for x in (session.pre_open,) if x is not None]
            closes += [x for x in (session.post_close,) if x is not None]
        first, last = min(ts), max(ts)
        start_votes += first in opens
        end_votes += (first - step) in opens and not any(t in opens for t in ts)
        end_votes += last in closes
    if end_votes > start_votes:
        return step, "intraday: end-stamped vendor bars shifted back one interval"
    if start_votes > end_votes:
        return timedelta(0), "intraday: vendor time is the bar start (calendar-checked)"
    return timedelta(0), ("intraday: AMBIGUOUS (no session boundary in range); vendor time "
                          "taken as bar start - verify with a full session")  # fmt: skip


# Values are abstract interfaces (used with issubclass only).
CAPABILITY_INTERFACES: Mapping[Capability, type[Any]] = {
    Capability.QUOTE_SNAPSHOT: QuoteSnapshotProvider,
    Capability.QUOTE_STREAM: QuoteStreamProvider,
    Capability.HISTORICAL_BARS: HistoricalBarsProvider,
    Capability.CORPORATE_ACTIONS: CorporateActionsProvider,
    Capability.FUNDAMENTALS: FundamentalsProvider,
    Capability.FINANCIAL_STATEMENTS: FinancialStatementsProvider,
    Capability.FILINGS: FilingsProvider,
    Capability.MACRO_SERIES: MacroDataProvider,
}


def implemented_capabilities(cls: type[Provider]) -> set[Capability]:
    return {cap for cap, iface in CAPABILITY_INTERFACES.items() if issubclass(cls, iface)}
