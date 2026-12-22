"""SYNTHETIC fakes for Phase 3D: a programmable market data source and a fake push stream.
No network, no vendor SDK, no credentials; every price and time is ARTIFICIAL test data."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from pqp.core.enums import Interval, PriceAdjustment
from pqp.core.models import Bar, Quote
from pqp.market_data.providers.base import (
    BarSeries,
    BarsRequest,
    ConnectionEvent,
    ConnectionState,
    Entitlement,
    FeedType,
    QuoteBatch,
    QuoteObservation,
    RawEnvelope,
    SymbolRef,
    TimestampBasis,
)
from pqp.market_data.providers.errors import ProviderUnavailableError
from pqp.market_data.resilience import HealthTracker, RateLimiter

CENT = Decimal("0.01")


class Clock:
    """Mutable wall clock for tests (UTC)."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 11, 20, 15, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw: float) -> None:
        self.now += timedelta(**kw)


@dataclass
class FakeSource:
    """Duck-typed MarketDataSource: deterministic quotes, programmable failures."""

    code: str
    clock: Clock
    feed: FeedType = FeedType.REALTIME
    lag: timedelta = timedelta(seconds=1)
    fail_next: int = 0  # the next N calls raise ProviderUnavailableError
    down: bool = False  # every call fails until healed
    limiter: RateLimiter | None = None
    calls: int = 0
    bar_calls: int = 0
    price: Decimal = Decimal("100")
    missing: tuple[str, ...] = ()
    no_event_time: bool = False
    frozen_time: datetime | None = None  # always return this event time (stale / repeated)
    health: HealthTracker = field(init=False)

    def __post_init__(self) -> None:
        self.health = HealthTracker(self.code)

    async def _gate(self) -> None:
        if self.limiter is not None:
            await self.limiter.acquire()
        self.calls += 1
        if self.down or self.fail_next > 0:
            self.fail_next = max(0, self.fail_next - 1)
            err = ProviderUnavailableError(self.code, "synthetic outage")
            self.health.failure(self.clock(), err)
            raise err
        self.health.success(self.clock())

    async def get_quotes(self, symbols: tuple[SymbolRef, ...]) -> QuoteBatch:
        await self._gate()
        received = self.clock()
        observations = []
        for ref in symbols:
            if ref.vendor_symbol in self.missing:
                continue
            ts = self.frozen_time or (received - self.lag)
            basis = TimestampBasis.VENDOR_AWARE
            if self.no_event_time:
                ts, basis = received, TimestampBasis.RECEIVED
            q = Quote(source=self.code, source_ts=ts, received_at=received,
                      instrument_id=ref.instrument_id, last_price=self.price,
                      bid=self.price - CENT, ask=self.price + CENT)  # fmt: skip
            observations.append(QuoteObservation(q, ref.vendor_symbol, "USD", "XNAS", self.feed,
                                                 Entitlement.UNKNOWN, basis,
                                                 {"last": str(self.price)}))  # fmt: skip
        raw = RawEnvelope(source=self.code, endpoint="quote", received_at=received,
                          payload_json={"n": len(observations)})  # fmt: skip
        missing = tuple(f"{m}: not returned" for m in self.missing
                        if any(r.vendor_symbol == m for r in symbols))  # fmt: skip
        return QuoteBatch(tuple(observations), (raw,), missing)

    async def get_historical_bars(self, request: BarsRequest) -> BarSeries:
        await self._gate()
        self.bar_calls += 1
        start = request.start
        bars = tuple(Bar(source=self.code, source_ts=start + timedelta(minutes=i),
                         received_at=self.clock(), instrument_id=request.symbol.instrument_id,
                         interval=Interval.M1, bar_start_ts=start + timedelta(minutes=i),
                         open=self.price, high=self.price, low=self.price, close=self.price,
                         volume=Decimal(100)) for i in range(3))  # fmt: skip
        raw = RawEnvelope(source=self.code, endpoint="bars", received_at=self.clock(),
                          payload_json={"n": 3})  # fmt: skip
        return BarSeries(self.code, request.symbol.instrument_id, request.symbol.vendor_symbol,
                         Interval.M1, PriceAdjustment.NONE, "USD", FeedType.HISTORICAL,
                         TimestampBasis.VENDOR_AWARE, "fake", bars, (raw,))  # fmt: skip

    def get_provider_health(self) -> Any:
        return self.health.snapshot(self.clock())


@dataclass
class FakeStream:
    """QuoteStreamProvider-shaped fake push channel controlled by the test."""

    code: str
    clock: Clock
    connect_failures: int = 0  # the next N connects raise ConnectionError
    connect_hangs: bool = False  # connect never returns (timeout path)
    connects: int = 0
    subscribe_calls: list[tuple[str, ...]] = field(default_factory=list)
    unsubscribe_calls: list[tuple[str, ...]] = field(default_factory=list)
    _queue: asyncio.Queue[Any] | None = None

    async def connect(self) -> None:
        self.connects += 1
        if self.connect_hangs:
            await asyncio.sleep(3600)
        if self.connect_failures > 0:
            self.connect_failures -= 1
            raise ConnectionError("synthetic connect failure")
        self._queue = asyncio.Queue()

    async def subscribe(self, symbols: tuple[SymbolRef, ...]) -> None:
        self.subscribe_calls.append(tuple(s.vendor_symbol for s in symbols))

    async def unsubscribe(self, symbols: tuple[SymbolRef, ...]) -> None:
        self.unsubscribe_calls.append(tuple(s.vendor_symbol for s in symbols))

    async def messages(self) -> AsyncIterator[Any]:
        assert self._queue is not None
        while True:
            item = await self._queue.get()
            if isinstance(item, Exception):
                raise item
            yield item

    def push(self, instrument_id: int, price: str, lag_s: float = 1.0) -> None:
        assert self._queue is not None
        now = self.clock()
        self._queue.put_nowait(Quote(source=self.code, source_ts=now - timedelta(seconds=lag_s),
                                     received_at=now, instrument_id=instrument_id,
                                     last_price=Decimal(price)))  # fmt: skip

    def drop(self, reason: str = "synthetic drop") -> None:
        assert self._queue is not None
        self._queue.put_nowait(ConnectionEvent(source=self.code,
                                               state=ConnectionState.DISCONNECTED,
                                               at=self.clock(), reason=reason))  # fmt: skip

    def error(self) -> None:
        assert self._queue is not None
        self._queue.put_nowait(ConnectionError("synthetic socket reset"))
