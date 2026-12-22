"""Phase 3D-2: bounded per-provider event queue and backpressure (SYNTHETIC)."""

import asyncio
from datetime import timedelta

import pytest

from pqp.market_data.realtime.bus import InMemoryEventBus
from pqp.market_data.realtime.events import MarketEvent, Topic
from pqp.market_data.realtime.queue import (
    DropReason,
    EventType,
    IngestEvent,
    ProviderEventQueue,
    QueueFullError,
)
from tests.unit.p3d.helpers import T0, quote_event, until


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def bar_event(provider: str, i: int) -> IngestEvent:
    return IngestEvent(provider, "AAPL", 1, EventType.BAR, T0 + timedelta(minutes=i), T0,
                       {"i": i}, {"i": i})  # fmt: skip


def test_capacity_is_enforced_and_never_exceeded() -> None:
    async def go() -> ProviderEventQueue:
        q = ProviderEventQueue("lb", capacity=5)
        for i in range(50):  # high-rate input: 50 symbols into 5 slots
            q.offer(quote_event("lb", f"S{i}", T0 + timedelta(seconds=i)))
            assert len(q) <= 5
        return q

    q = run(go())
    assert len(q) == 5 and q.stats.overloads == 45
    assert q.stats.reasons[DropReason.DROPPED_OLDEST.value] == 45
    assert len(q.unprocessed) == 45  # every dropped event is recorded with its reason
    assert {e.symbol for e, _, _ in q.unprocessed} == {f"S{i}" for i in range(45)}


def test_same_symbol_is_conflated_not_silently_lost() -> None:
    async def go() -> ProviderEventQueue:
        q = ProviderEventQueue("lb", capacity=2)
        q.offer(quote_event("lb", "AAPL", T0, "1"))
        q.offer(quote_event("lb", "MSFT", T0, "2"))
        q.offer(quote_event("lb", "AAPL", T0 + timedelta(seconds=1), "3"))  # full -> conflate
        return q

    q = run(go())
    assert q.stats.reasons[DropReason.CONFLATED_SAME_SYMBOL.value] == 1
    replaced, reason, detail = q.unprocessed[0]
    assert replaced.raw == {"p": "1"} and reason is DropReason.CONFLATED_SAME_SYMBOL
    assert "newer" in detail

    async def order() -> list[str]:
        return [(await q.get()).symbol for _ in range(2)]

    assert run(order()) == ["MSFT", "AAPL"]


def test_lossless_events_backpressure_then_reject() -> None:
    async def go() -> tuple[ProviderEventQueue, float]:
        q = ProviderEventQueue("ib", capacity=2, put_timeout_s=0.05)
        await q.put(bar_event("ib", 0))
        await q.put(bar_event("ib", 1))

        async def consume_later() -> None:
            await asyncio.sleep(0.01)
            await q.get()

        task = asyncio.create_task(consume_later())
        await q.put(bar_event("ib", 2))  # waits until the consumer frees a slot
        await task
        with pytest.raises(QueueFullError):
            await q.put(bar_event("ib", 3))  # nobody consumes -> rejected after timeout
        return q, 0.0

    q, _ = run(go())
    assert q.stats.reasons[DropReason.REJECTED_FULL.value] == 1 and len(q) == 2


def test_market_events_never_evict_lossless_ones() -> None:
    async def go() -> ProviderEventQueue:
        q = ProviderEventQueue("ib", capacity=1)
        await q.put(bar_event("ib", 0))
        q.offer(quote_event("ib", "AAPL", T0))
        return q

    q = run(go())
    assert len(q) == 1 and q.unprocessed[0][0].event_type is EventType.QUOTE_STREAM


def test_providers_are_isolated() -> None:
    q = ProviderEventQueue("lb", capacity=3)
    with pytest.raises(ValueError, match="offered to"):
        q.offer(quote_event("ib", "AAPL", T0))


def test_out_of_order_and_duplicates_are_flagged_not_reordered() -> None:
    async def go() -> list[IngestEvent]:
        q = ProviderEventQueue("lb", capacity=10)
        q.offer(quote_event("lb", "AAPL", T0 + timedelta(seconds=2), "2"))
        q.offer(quote_event("lb", "MSFT", T0, "1"))
        q.offer(quote_event("lb", "AAPL", T0 + timedelta(seconds=1), "1"))  # older -> flagged
        q.offer(quote_event("lb", "MSFT", T0, "1"))  # exact repeat -> duplicate
        return [await q.get() for _ in range(4)]

    events = run(go())
    assert [e.symbol for e in events] == ["AAPL", "MSFT", "AAPL", "MSFT"]  # arrival order kept
    assert "OUT_OF_ORDER" in events[2].flags and "DUPLICATE" in events[3].flags
    assert events[0].flags == () and events[1].flags == ()


def test_slow_consumer_crash_recovery_and_restart() -> None:
    seen: list[str] = []

    async def go() -> ProviderEventQueue:
        q = ProviderEventQueue("lb", capacity=100)

        async def handler(e: IngestEvent) -> None:
            await asyncio.sleep(0.001)  # slower than the producer
            if e.symbol == "BOOM":
                raise RuntimeError("synthetic handler bug")
            seen.append(e.symbol)

        q.start_consumer(handler)
        for i in range(10):
            q.offer(quote_event("lb", "BOOM" if i == 3 else f"S{i}", T0))
        await until(lambda: q.stats.consumed == 10)
        with pytest.raises(RuntimeError, match="already running"):
            q.start_consumer(handler)
        await q.stop_consumer()  # stop ...
        q.offer(quote_event("lb", "LATE", T0))
        q.start_consumer(handler)  # ... and start again
        await until(lambda: "LATE" in seen)
        q._consumer.cancel()  # simulate the consumer task dying
        await asyncio.sleep(0.01)
        assert q.ensure_consumer() and q.consumer_running
        await q.stop_consumer()
        return q

    q = run(go())
    assert q.stats.handler_errors == 1 and len(seen) == 10  # 9 good + LATE
    assert any(r is DropReason.HANDLER_ERROR for _, r, _ in q.unprocessed)
    assert q.stats.consumer_restarts == 1


def test_graceful_shutdown_records_unconsumed_events() -> None:
    async def go() -> tuple[ProviderEventQueue, int]:
        q = ProviderEventQueue("lb", capacity=100)

        async def slow(_: IngestEvent) -> None:
            await asyncio.sleep(0.05)

        q.start_consumer(slow)
        for i in range(20):
            q.offer(quote_event("lb", f"S{i}", T0))
        left = await q.drain(timeout_s=0.05)
        return q, left

    q, left = run(go())
    assert left > 0 and len(q) == 0
    shutdown = [x for x in q.unprocessed if x[1] is DropReason.SHUTDOWN_UNPROCESSED]
    assert len(shutdown) >= left  # left in queue + the one cancelled mid-handling
    assert q.snapshot()["unprocessed"] == len(q.unprocessed)


def test_multi_provider_concurrent_push() -> None:
    async def go() -> dict[str, list[str]]:
        queues = {p: ProviderEventQueue(p, capacity=50) for p in ("lb", "ib")}
        got: dict[str, list[str]] = {p: [] for p in queues}
        for p, q in queues.items():

            async def handler(e: IngestEvent, p: str = p) -> None:
                got[p].append(f"{e.provider}:{e.raw['p']}")

            q.start_consumer(handler)

        async def producer(p: str) -> None:
            for i in range(30):
                queues[p].offer(quote_event(p, "AAPL", T0 + timedelta(seconds=i), str(i)))
                await asyncio.sleep(0)

        await asyncio.gather(producer("lb"), producer("ib"))
        await until(lambda: all(len(v) == 30 for v in got.values()))
        for q in queues.values():
            await q.stop_consumer()
        return got

    got = run(go())
    assert got["lb"] == [f"lb:{i}" for i in range(30)]  # per-symbol order kept
    assert all(v.startswith("ib:") for v in got["ib"])  # never mixed across providers


def test_event_bus_contract_lossy_and_lossless() -> None:
    from pqp.core.enums import ProviderState
    from pqp.market_data.providers.base import ProviderHealth

    async def go() -> tuple[list[int], int]:
        bus = InMemoryEventBus()
        quotes = bus.subscribe(Topic.QUOTE, max_queue=2)
        status = bus.subscribe(Topic.STATUS, max_queue=10)
        q = quote_event("lb", "AAPL", T0).normalized.quote
        for _ in range(5):
            await bus.publish(MarketEvent(topic=Topic.QUOTE, published_at=T0, payload=q))
        health = ProviderHealth(source="lb", checked_at=T0, state=ProviderState.OK)
        await bus.publish(MarketEvent(topic=Topic.STATUS, published_at=T0, payload=health))
        first_status = await status.__anext__()
        dropped = bus.dropped()
        await bus.close()
        received = [e async for e in quotes]
        return dropped, len(received) + (1 if first_status else 0)

    dropped, n = run(go())
    assert dropped[0] == 3  # 5 quotes into 2 slots: 3 counted drops, none silent
    assert n == 3  # 2 quotes delivered + the lossless status event
