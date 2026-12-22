"""Event publisher for the WebSocket gateway (WP9-2).

`InProcessEventPublisher` is the development implementation: IN-PROCESS and NON-PERSISTENT
(not Redis). It follows the delivery policy of `pqp.market_data.realtime.bus.InMemoryEventBus`
(bounded per-subscriber queues, oldest dropped for a slow subscriber, drops counted) but uses
string topics (`quotes:<id>`, `risk_alerts`, `watchlist:<id>`): the Phase 3C bus is typed to
its fixed market-data topics and payload models. Nothing here starts market-data collection or
connects to anything external; events only arrive when some in-process producer publishes.

`publish` is thread-safe (it hands the event to each subscriber's event loop).
"""

from __future__ import annotations

import asyncio
import re
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

IN_PROCESS_NON_PERSISTENT = "IN_PROCESS_NON_PERSISTENT"
_TOPIC = re.compile(r"^(?:risk_alerts|quotes:[1-9][0-9]{0,17}|watchlist:[A-Za-z0-9_-]{1,64})$")


def parse_topic(topic: object) -> str | None:
    """The topic if it is one of the contract topics, else None (UNKNOWN_TOPIC)."""
    return topic if isinstance(topic, str) and _TOPIC.match(topic) else None


@dataclass(frozen=True, slots=True)
class Event:
    topic: str
    data: Any
    ts: datetime


class Subscription(Protocol):
    @property
    def topics(self) -> frozenset[str]: ...
    def add(self, topics: frozenset[str]) -> None: ...
    def remove(self, topics: frozenset[str]) -> None: ...
    async def next(self) -> Event: ...
    def close(self) -> None: ...


class EventPublisher(Protocol):
    kind: str

    def subscribe(self, max_queue: int = 1000) -> Subscription: ...
    def publish(self, topic: str, data: Any) -> int: ...


class _Sub:
    def __init__(self, owner: InProcessEventPublisher, max_queue: int) -> None:
        self._owner = owner
        self._loop = asyncio.get_running_loop()
        self._queue: asyncio.Queue[Event] = asyncio.Queue(max_queue)
        self._topics: frozenset[str] = frozenset()
        self.dropped = 0

    @property
    def topics(self) -> frozenset[str]:
        return self._topics

    def add(self, topics: frozenset[str]) -> None:
        self._topics = self._topics | topics

    def remove(self, topics: frozenset[str]) -> None:
        self._topics = self._topics - topics

    def offer(self, event: Event) -> None:
        self._loop.call_soon_threadsafe(self._offer, event)

    def _offer(self, event: Event) -> None:  # runs in the subscriber's loop
        if event.topic not in self._topics:
            return
        if self._queue.full():  # lossy for a slow consumer: drop the oldest, count it
            self._queue.get_nowait()
            self.dropped += 1
        self._queue.put_nowait(event)

    async def next(self) -> Event:
        return await self._queue.get()

    def close(self) -> None:
        self._owner._remove(self)


class InProcessEventPublisher:
    kind = IN_PROCESS_NON_PERSISTENT

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: list[_Sub] = []
        self.published = 0

    def subscribe(self, max_queue: int = 1000) -> _Sub:
        """Must be called from inside a running event loop (the WebSocket handler)."""
        sub = _Sub(self, max_queue)
        with self._lock:
            self._subs.append(sub)
        return sub

    def _remove(self, sub: _Sub) -> None:
        with self._lock:
            if sub in self._subs:
                self._subs.remove(sub)

    def publish(self, topic: str, data: Any) -> int:
        """Deliver to current subscribers; returns how many connections were offered it."""
        if parse_topic(topic) is None:
            raise ValueError(f"unknown topic {topic!r}")
        event = Event(topic, data, datetime.now(UTC))
        with self._lock:
            subs = [s for s in self._subs if topic in s.topics]
            self.published += 1
        for s in subs:
            s.offer(event)
        return len(subs)

    def subscribers(self) -> int:
        with self._lock:
            return len(self._subs)
