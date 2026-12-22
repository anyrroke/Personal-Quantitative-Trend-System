"""Bounded per-provider event queue with explicit backpressure (Phase 3D-2).

Every event keeps provider, symbol, event time, received time, type, the raw value, the
normalized record and its quality state. Each provider has its OWN queue (no mixing of
sources) and ONE consumer, so events of a symbol are processed in arrival order; an event
whose event time goes backwards is flagged (never silently reordered).

Overload policy (never silent - every action is counted with its reason):
* market data (quote snapshot / stream): if a pending event of the SAME symbol exists, it is
  CONFLATED (replaced by the newer one: only the latest unprocessed quote of a symbol is
  kept); otherwise the OLDEST pending market event is DROPPED. The producer never blocks.
* lossless events (bars, status, quality, recovery): the producer waits up to
  `put_timeout_s`; then the event is REJECTED and `QueueFullError` raised to the producer.
Shutdown: `drain()` processes what it can within a deadline; whatever is left is moved to
`unprocessed` with reason "shutdown" - recorded, not lost.
"""

from __future__ import annotations

import asyncio
import itertools
import time
from collections import Counter, OrderedDict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Any

from pqp.core.enums import QualityStatus


async def cancel_and_wait(task: asyncio.Task[Any] | None, timeout_s: float = 5.0) -> bool:
    """Cancel `task` and wait until it is really finished, re-cancelling if a cancellation
    was swallowed (Python 3.11 wait_for race). Never swallows the CALLER's cancellation.
    Returns True when the task is done."""
    if task is None or task.done():
        return True
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while not task.done() and loop.time() < deadline:
        task.cancel()
        await asyncio.wait({task}, timeout=0.05)
    if task.done() and not task.cancelled():
        task.exception()  # retrieve, so it is not reported as "never retrieved"
    return task.done()


class EventType(StrEnum):
    QUOTE_SNAPSHOT = "QUOTE_SNAPSHOT"
    QUOTE_STREAM = "QUOTE_STREAM"
    BAR = "BAR"
    STATUS = "STATUS"
    RECOVERY = "RECOVERY"


LOSSY_TYPES = frozenset({EventType.QUOTE_SNAPSHOT, EventType.QUOTE_STREAM})


class DropReason(StrEnum):
    CONFLATED_SAME_SYMBOL = "CONFLATED_SAME_SYMBOL"
    DROPPED_OLDEST = "DROPPED_OLDEST"
    REJECTED_FULL = "REJECTED_FULL"
    SHUTDOWN_UNPROCESSED = "SHUTDOWN_UNPROCESSED"
    HANDLER_ERROR = "HANDLER_ERROR"


@dataclass(frozen=True, slots=True)
class IngestEvent:
    provider: str
    symbol: str  # vendor symbol (never merged across providers)
    instrument_id: int | None
    event_type: EventType
    event_time: datetime | None  # vendor event time; None = unknown (never "now")
    received_at: datetime
    raw: Any  # raw value / raw reference as delivered by this provider
    normalized: Any  # Quote / Bar / ConnectionEvent / ...
    timestamp_basis: str | None = None
    feed: str | None = None
    quality: QualityStatus = QualityStatus.UNCHECKED
    flags: tuple[str, ...] = ()  # e.g. OUT_OF_ORDER, DUPLICATE, STALE, AFTER_RECOVERY
    seq: int = 0  # per-queue arrival sequence (set on put)
    enqueued_mono: float = 0.0


class QueueFullError(RuntimeError):
    """A lossless event could not be queued within the timeout (it was NOT queued)."""


@dataclass
class QueueStats:
    capacity: int
    put: int = 0
    consumed: int = 0
    overloads: int = 0
    reasons: Counter[str] = field(default_factory=Counter)
    out_of_order: int = 0
    duplicates: int = 0
    handler_errors: int = 0
    consumer_restarts: int = 0
    wait_total_s: float = 0.0
    wait_max_s: float = 0.0
    consume_times: deque[float] = field(default_factory=lambda: deque(maxlen=1000))


Handler = Callable[[IngestEvent], Awaitable[None]]


class ProviderEventQueue:
    def __init__(self, provider: str, capacity: int = 1000, *, put_timeout_s: float = 1.0,
                 monotonic: Callable[[], float] = time.monotonic,
                 dead_letter_limit: int = 10_000) -> None:  # fmt: skip
        if capacity < 1:
            raise ValueError("capacity must be >= 1")
        self.provider = provider
        self.capacity = capacity
        self._put_timeout = put_timeout_s
        self._mono = monotonic
        self._items: OrderedDict[int, IngestEvent] = OrderedDict()  # seq -> event, FIFO
        self._pending_by_symbol: dict[tuple[str, EventType], int] = {}
        self._seq = itertools.count(1)
        self._not_empty = asyncio.Event()
        self._not_full = asyncio.Event()
        self._not_full.set()
        self._last_time: dict[str, datetime] = {}
        self._seen: set[tuple[str, datetime, str]] = set()
        self.stats = QueueStats(capacity)
        self.unprocessed: deque[tuple[IngestEvent, DropReason, str]] = deque(
            maxlen=dead_letter_limit)  # fmt: skip
        self._consumer: asyncio.Task[None] | None = None
        self._handler: Handler | None = None
        self._stopping = False

    # ---- producer side ------------------------------------------------------------------------

    def __len__(self) -> int:
        return len(self._items)

    def _record(self, event: IngestEvent, reason: DropReason, detail: str) -> None:
        self.stats.reasons[reason.value] += 1
        self.unprocessed.append((event, reason, detail))

    def _append(self, event: IngestEvent) -> IngestEvent:
        if event.provider != self.provider:
            raise ValueError(f"event of {event.provider!r} offered to {self.provider!r} queue")
        stamped = replace(event, seq=next(self._seq), enqueued_mono=self._mono())
        self._items[stamped.seq] = stamped
        if stamped.event_type in LOSSY_TYPES:
            self._pending_by_symbol[(stamped.symbol, stamped.event_type)] = stamped.seq
        self.stats.put += 1
        self._not_empty.set()
        if len(self._items) >= self.capacity:
            self._not_full.clear()
        return stamped

    def offer(self, event: IngestEvent) -> IngestEvent:
        """Market data: never blocks. When full -> conflate same symbol, else drop oldest."""
        if event.event_type not in LOSSY_TYPES:
            raise ValueError("offer() is for market data; use put() for lossless events")
        if len(self._items) >= self.capacity:
            self.stats.overloads += 1
            key = (event.symbol, event.event_type)
            pending = self._pending_by_symbol.get(key)
            if pending is not None and pending in self._items:
                old = self._items.pop(pending)
                detail = f"replaced by a newer {event.event_type.value} of {event.symbol}"
                self._record(old, DropReason.CONFLATED_SAME_SYMBOL, detail)
            else:
                victim_seq = next((s for s, e in self._items.items()
                                   if e.event_type in LOSSY_TYPES), None)  # fmt: skip
                if victim_seq is None:  # only lossless events queued: the new one is dropped
                    self._record(
                        event,
                        DropReason.DROPPED_OLDEST,
                        "queue full of lossless events; incoming market event dropped",
                    )
                    return event
                old = self._items.pop(victim_seq)
                self._pending_by_symbol.pop((old.symbol, old.event_type), None)
                self._record(old, DropReason.DROPPED_OLDEST, "queue full: oldest market event")
        return self._append(event)

    async def put(self, event: IngestEvent) -> IngestEvent:
        """Lossless events: wait for room up to put_timeout_s, then reject (raise)."""
        if event.event_type in LOSSY_TYPES:
            return self.offer(event)
        deadline = self._mono() + self._put_timeout
        while len(self._items) >= self.capacity:
            remaining = deadline - self._mono()
            if remaining <= 0:
                self.stats.overloads += 1
                self._record(event, DropReason.REJECTED_FULL, "lossless event: queue full")
                raise QueueFullError(f"{self.provider}: queue full ({self.capacity})")
            try:
                await asyncio.wait_for(self._not_full.wait(), remaining)
            except TimeoutError:
                continue
        return self._append(event)

    # ---- consumer side ------------------------------------------------------------------------

    async def get(self) -> IngestEvent:
        while not self._items:
            self._not_empty.clear()
            await self._not_empty.wait()
        _, event = self._items.popitem(last=False)
        if self._pending_by_symbol.get((event.symbol, event.event_type)) == event.seq:
            del self._pending_by_symbol[(event.symbol, event.event_type)]
        if len(self._items) < self.capacity:
            self._not_full.set()
        wait = max(0.0, self._mono() - event.enqueued_mono)
        self.stats.wait_total_s += wait
        self.stats.wait_max_s = max(self.stats.wait_max_s, wait)
        return self._sequence_flags(event)

    def _sequence_flags(self, event: IngestEvent) -> IngestEvent:
        """Out-of-order / duplicate detection per symbol (flags only, never reordering)."""
        if event.event_type not in LOSSY_TYPES or event.event_time is None:
            return event
        flags = list(event.flags)
        last = self._last_time.get(event.symbol)
        if last is not None and event.event_time < last:
            flags.append("OUT_OF_ORDER")
            self.stats.out_of_order += 1
        else:
            self._last_time[event.symbol] = event.event_time
        key = (event.symbol, event.event_time, str(getattr(event.normalized, "last_price", "")))
        if key in self._seen:
            flags.append("DUPLICATE")
            self.stats.duplicates += 1
        else:
            self._seen.add(key)
            if len(self._seen) > 50_000:
                self._seen.clear()
        return replace(event, flags=tuple(flags)) if len(flags) != len(event.flags) else event

    def start_consumer(self, handler: Handler) -> None:
        """One consumer per queue (ordering). A handler error is recorded and the consumer
        continues; if the consumer task itself dies, `ensure_consumer` restarts it."""
        if self._consumer is not None and not self._consumer.done():
            raise RuntimeError(f"{self.provider}: consumer already running")
        self._handler = handler
        self._stopping = False
        self._consumer = asyncio.get_running_loop().create_task(
            self._consume(), name=f"consume:{self.provider}"
        )

    def ensure_consumer(self) -> bool:
        """Restart a crashed consumer. Returns True if a restart happened."""
        if self._handler is None or self._stopping:
            return False
        if self._consumer is None or self._consumer.done():
            self.stats.consumer_restarts += 1
            self._consumer = asyncio.get_running_loop().create_task(
                self._consume(), name=f"consume:{self.provider}")  # fmt: skip
            return True
        return False

    @property
    def consumer_running(self) -> bool:
        return self._consumer is not None and not self._consumer.done()

    async def _consume(self) -> None:
        assert self._handler is not None
        while True:
            event = await self.get()
            try:
                await self._handler(event)
            except asyncio.CancelledError:
                self._record(event, DropReason.SHUTDOWN_UNPROCESSED, "cancelled mid-handling")
                raise
            except Exception as exc:
                self.stats.handler_errors += 1
                self._record(event, DropReason.HANDLER_ERROR, f"{type(exc).__name__}: {exc}"[:200])
            self.stats.consumed += 1
            self.stats.consume_times.append(self._mono())

    async def stop_consumer(self) -> None:
        self._stopping = True
        await cancel_and_wait(self._consumer)
        self._consumer = None

    async def drain(self, timeout_s: float) -> int:
        """Graceful shutdown: let the consumer finish what it can, then record the rest."""
        deadline = self._mono() + timeout_s
        while self._items and self.consumer_running and self._mono() < deadline:
            await asyncio.sleep(0.005)
        await self.stop_consumer()
        left = 0
        while self._items:
            _, event = self._items.popitem(last=False)
            self._record(event, DropReason.SHUTDOWN_UNPROCESSED, "not consumed before shutdown")
            left += 1
        self._pending_by_symbol.clear()
        self._not_full.set()
        return left

    def consume_rate(self, window_s: float = 60.0) -> float:
        """Events consumed per second over the last `window_s` (computed on read)."""
        now = self._mono()
        recent = [t for t in self.stats.consume_times if now - t <= window_s]
        return len(recent) / window_s if window_s > 0 else 0.0

    def snapshot(self) -> dict[str, Any]:
        s = self.stats
        return {
            "provider": self.provider, "length": len(self._items), "capacity": self.capacity,
            "utilization": round(len(self._items) / self.capacity, 4), "put": s.put,
            "consumed": s.consumed, "overloads": s.overloads, "reasons": dict(s.reasons),
            "out_of_order": s.out_of_order, "duplicates": s.duplicates,
            "handler_errors": s.handler_errors, "consumer_restarts": s.consumer_restarts,
            "wait_avg_s": round(s.wait_total_s / s.consumed, 6) if s.consumed else None,
            "wait_max_s": round(s.wait_max_s, 6), "consume_rate_per_s": self.consume_rate(),
            "consumer_running": self.consumer_running, "unprocessed": len(self.unprocessed),
        }  # fmt: skip
