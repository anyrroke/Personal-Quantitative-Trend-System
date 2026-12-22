"""Phase 3D-3: stream lifecycle - connect, heartbeat, reconnect, resubscribe (FAKE streams)."""

import asyncio
from datetime import datetime

import pytest

from pqp.core.models import Quote
from pqp.market_data.realtime.metrics import MetricsRegistry
from pqp.market_data.realtime.stream import (
    StreamPolicy,
    StreamRegistry,
    StreamState,
    StreamSupervisor,
)
from tests.fakes.streams import Clock, FakeStream
from tests.unit.p3d.helpers import ref, until

FAST = StreamPolicy(
    connect_timeout_s=0.05,
    heartbeat_timeout_s=0.1,
    no_data_timeout_s=0.05,
    max_reconnects=3,
    base_backoff_s=0.001,
    max_backoff_s=0.004,
    jitter=False,
)


def supervisor(
    stream: FakeStream,
    sink: list[Quote],
    metrics: MetricsRegistry,
    policy: StreamPolicy = FAST,
    hook=None,
) -> StreamSupervisor:  # type: ignore[no-untyped-def]
    async def collect(q: Quote) -> None:
        sink.append(q)

    return StreamSupervisor("longbridge", stream, collect, metrics, policy, on_recovered=hook,
                            clock=stream.clock)  # fmt: skip


def test_connect_subscribe_and_receive() -> None:
    clock, sink, metrics = Clock(), [], MetricsRegistry()
    stream = FakeStream("longbridge", clock)

    async def go() -> StreamSupervisor:
        sup = supervisor(stream, sink, metrics)
        await sup.subscribe((ref("AAPL.US", 1), ref("MSFT.US", 2)))
        sup.start()
        await until(lambda: sup.state is StreamState.CONNECTED)
        stream.push(1, "190")
        await until(lambda: len(sink) == 1)
        await sup.stop()
        return sup

    sup = run(go())
    assert stream.subscribe_calls == [("AAPL.US", "MSFT.US")] and sink[0].last_price == 190
    assert sup.state is StreamState.STOPPED
    assert metrics.provider("longbridge").connection == "STOPPED"


def test_duplicate_subscriptions_are_ignored() -> None:
    clock, sink, metrics = Clock(), [], MetricsRegistry()
    stream = FakeStream("longbridge", clock)

    async def go() -> tuple[tuple, tuple]:  # type: ignore[type-arg]
        sup = supervisor(stream, sink, metrics)
        sup.start()
        await until(lambda: sup.state is StreamState.CONNECTED)
        first = await sup.subscribe((ref("AAPL.US", 1),))
        again = await sup.subscribe((ref("AAPL.US", 1), ref("AAPL.US", 1)))
        await sup.unsubscribe((ref("AAPL.US", 1),))
        await sup.stop()
        return first, again

    first, again = run(go())
    assert len(first) == 1 and again == ()
    assert stream.subscribe_calls == [("AAPL.US",)]  # one live subscribe despite 3 requests
    assert stream.unsubscribe_calls == [("AAPL.US",)]


def test_disconnect_reconnects_resubscribes_and_backfills() -> None:
    clock, sink, metrics = Clock(), [], MetricsRegistry()
    stream = FakeStream("longbridge", clock)
    windows: list[tuple[datetime, datetime]] = []

    async def hook(start: datetime, end: datetime) -> None:
        windows.append((start, end))

    async def go() -> StreamSupervisor:
        sup = supervisor(stream, sink, metrics, hook=hook)
        await sup.subscribe((ref("AAPL.US", 1),))
        sup.start()
        await until(lambda: sup.state is StreamState.CONNECTED)
        clock.advance(seconds=10)
        stream.drop()
        await until(lambda: stream.connects == 2 and sup.state is StreamState.CONNECTED)
        clock.advance(seconds=5)
        stream.error()  # socket error path
        await until(lambda: stream.connects == 3 and sup.state is StreamState.CONNECTED)
        await sup.stop()
        return sup

    sup = run(go())
    assert stream.subscribe_calls == [("AAPL.US",)] * 3  # full set re-subscribed each time
    assert len(sup.recoveries) == 2 and len(windows) == 2
    assert all(r.backfill == "requested" for r in sup.recoveries)
    m = metrics.provider("longbridge")
    assert m.reconnects == 2 and m.recoveries == 2 and m.last_disconnect is not None


def test_heartbeat_timeout_triggers_reconnect() -> None:
    clock, sink, metrics = Clock(), [], MetricsRegistry()
    stream = FakeStream("longbridge", clock)

    async def go() -> None:
        sup = supervisor(stream, sink, metrics)
        sup.start()
        await until(lambda: stream.connects >= 2)  # silence -> heartbeat failure -> reconnect
        await sup.stop()

    run(go())
    assert metrics.provider("longbridge").heartbeat_failures >= 1


def test_connected_but_silent_is_alerted() -> None:
    clock, sink, metrics = Clock(), [], MetricsRegistry()
    stream = FakeStream("longbridge", clock)
    slow_heartbeat = StreamPolicy(connect_timeout_s=0.05, heartbeat_timeout_s=0.02,
                                  no_data_timeout_s=0.01, max_reconnects=3,
                                  base_backoff_s=0.001, jitter=False)  # fmt: skip

    async def go() -> None:
        sup = supervisor(stream, sink, metrics, slow_heartbeat)
        await sup.subscribe((ref("AAPL.US", 1),))
        sup.start()
        await until(lambda: sup.state is StreamState.CONNECTED)
        for _ in range(5):  # connection events keep the link "alive" but carry no quotes
            await asyncio.sleep(0.008)
            stream._queue.put_nowait(object())  # a non-quote heartbeat message
        await until(lambda: metrics.provider("longbridge").no_data_alerts >= 1)
        await sup.stop()

    run(go())
    assert metrics.provider("longbridge").no_data_alerts >= 1


def test_connect_timeout_and_reconnect_limit() -> None:
    clock, sink, metrics = Clock(), [], MetricsRegistry()
    stream = FakeStream("longbridge", clock, connect_hangs=True)

    async def go() -> StreamSupervisor:
        sup = supervisor(stream, sink, metrics)
        sup.start()
        await sup.wait()  # gives up after max_reconnects
        return sup

    sup = run(go())
    assert sup.state is StreamState.FAILED and stream.connects == FAST.max_reconnects + 1
    assert metrics.provider("longbridge").connection == "FAILED"


def test_reconnect_success_after_failures() -> None:
    clock, sink, metrics = Clock(), [], MetricsRegistry()
    stream = FakeStream("longbridge", clock, connect_failures=2)

    async def go() -> StreamSupervisor:
        sup = supervisor(stream, sink, metrics)
        sup.start()
        await until(lambda: sup.state is StreamState.CONNECTED)
        await sup.stop()
        return sup

    run(go())
    assert stream.connects == 3 and metrics.provider("longbridge").reconnects == 2


def test_backoff_is_exponential_capped_with_jitter_bounds() -> None:
    p = StreamPolicy(base_backoff_s=1, max_backoff_s=8, jitter=False)
    assert [p.backoff(n, lambda: 0.5) for n in range(1, 6)] == [1, 2, 4, 8, 8]
    j = StreamPolicy(base_backoff_s=1, max_backoff_s=8, jitter=True)
    assert j.backoff(3, lambda: 0.0) == 2.0 and j.backoff(3, lambda: 1.0) == 6.0  # 50%..150%


def test_one_supervisor_per_stream_and_rockflow_refused() -> None:
    clock, metrics = Clock(), MetricsRegistry()
    stream = FakeStream("longbridge", clock)

    async def go() -> None:
        sup = supervisor(stream, [], metrics)
        sup.start()
        with pytest.raises(RuntimeError, match="already running"):
            sup.start()
        await sup.stop()

    run(go())
    registry = StreamRegistry()
    registry.register(supervisor(stream, [], metrics))
    with pytest.raises(ValueError, match="already"):
        registry.register(supervisor(stream, [], metrics))

    async def sink(_: Quote) -> None: ...

    with pytest.raises(PermissionError, match="streaming source"):
        StreamSupervisor("rockflow", stream, sink, metrics)


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)
