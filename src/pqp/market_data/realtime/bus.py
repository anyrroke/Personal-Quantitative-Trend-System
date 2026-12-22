"""In-process implementation of the realtime EventBus contract (realtime/events.py).

Delivery policy exactly as the contract states: QUOTE / TRADE / BOOK are lossy for a slow
subscriber (oldest dropped, the drop counted per subscriber); STATUS / QUALITY are lossless
(bounded queue, the publisher waits). Distribution only - ingestion ordering and overload
accounting live in ProviderEventQueue. Swappable for Redis pub/sub later (same contract).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from pqp.market_data.realtime.events import LOSSY_TOPICS, MarketEvent, Topic


@dataclass
class _Subscriber:
    topics: frozenset[Topic]
    queue: asyncio.Queue[MarketEvent | None]  # maxsize = capacity + 1 (slot for end marker)
    capacity: int
    dropped: int = 0

    def full(self) -> bool:
        return self.queue.qsize() >= self.capacity


@dataclass
class InMemoryEventBus:
    _subs: list[_Subscriber] = field(default_factory=list)
    _closed: bool = False
    published: int = 0

    async def publish(self, event: MarketEvent) -> None:
        if self._closed:
            raise RuntimeError("event bus closed")
        self.published += 1
        for sub in list(self._subs):
            if event.topic not in sub.topics:
                continue
            if event.topic in LOSSY_TOPICS:
                if sub.full():
                    sub.queue.get_nowait()
                    sub.dropped += 1
                sub.queue.put_nowait(event)
            else:
                while sub.full():  # lossless: back-pressure on the publisher
                    await asyncio.sleep(0.001)
                sub.queue.put_nowait(event)

    def subscribe(self, *topics: Topic, max_queue: int = 1000) -> AsyncIterator[MarketEvent]:
        sub = _Subscriber(frozenset(topics), asyncio.Queue(max_queue + 1), max_queue)
        self._subs.append(sub)
        return self._iterate(sub)

    async def _iterate(self, sub: _Subscriber) -> AsyncIterator[MarketEvent]:
        try:
            while True:
                item = await sub.queue.get()
                if item is None:
                    return
                yield item
        finally:
            if sub in self._subs:
                self._subs.remove(sub)

    def dropped(self) -> list[int]:
        return [s.dropped for s in self._subs]

    async def close(self) -> None:
        """End every subscription after what is already queued (nothing is dropped)."""
        self._closed = True
        for sub in self._subs:
            sub.queue.put_nowait(None)  # the reserved slot: never displaces data
