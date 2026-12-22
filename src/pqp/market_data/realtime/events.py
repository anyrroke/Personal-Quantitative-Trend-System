"""Event bus contract between producers (collectors) and consumers (persistence, quality,
later the WebSocket gateway).

Phase 3C implements an in-process bus (asyncio queues). Replacing it with Redis pub/sub
for the cloud deployment must not change producers or consumers - only the bus.

Delivery policy (implementations must honour it):
* QUOTE / TRADE / BOOK topics are lossy under backpressure: a slow subscriber drops the
  oldest message and the drop is counted, so the collector is never blocked.
* STATUS / QUALITY topics are lossless (bounded queue, producer awaits).
"""

from collections.abc import AsyncIterator
from enum import StrEnum
from typing import Protocol

from pqp.core.models import DomainModel, OrderBook, Quote, Trade
from pqp.core.models.base import UtcDatetime
from pqp.market_data.providers.base import ConnectionEvent, ProviderHealth


class Topic(StrEnum):
    QUOTE = "QUOTE"
    TRADE = "TRADE"
    BOOK = "BOOK"
    STATUS = "STATUS"  # provider connection / health changes
    QUALITY = "QUALITY"  # data-quality issues raised in real time


LOSSY_TOPICS = frozenset({Topic.QUOTE, Topic.TRADE, Topic.BOOK})


class MarketEvent(DomainModel):
    topic: Topic
    published_at: UtcDatetime
    payload: Quote | Trade | OrderBook | ConnectionEvent | ProviderHealth


class EventBus(Protocol):
    async def publish(self, event: MarketEvent) -> None: ...

    def subscribe(self, *topics: Topic, max_queue: int = 1000) -> AsyncIterator[MarketEvent]: ...

    async def close(self) -> None: ...


# ---- provider health events (Phase 3D-R1, 2026-12-12) ----------------------------------------


class HealthEventKind(StrEnum):
    CONNECTED = "CONNECTED"
    DISCONNECTED = "DISCONNECTED"
    RECONNECTED = "RECONNECTED"
    FAILED = "FAILED"  # reconnect attempts exhausted
    STOPPED = "STOPPED"  # deliberate stop (shutdown / restart): not a failure


class HealthEvent(DomainModel):
    """A connection-level fact about one provider. `seq` is strictly increasing per
    (provider, origin): a repeated or older seq is ignored by the consumer, so a duplicate or
    late event can never fake a recovery. `at` is when PQP observed it (receipt time)."""

    provider: str
    origin: str  # which producer instance (e.g. "stream#<id>") - seq is per origin
    seq: int
    kind: HealthEventKind
    at: UtcDatetime
    detail: str = ""


class HealthEventSink(Protocol):
    def publish_health(self, event: HealthEvent) -> bool: ...
