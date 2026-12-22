"""Phase 3D-1/5/6: ingestion engine lifecycle, failure isolation & recovery, scheduling
(FAKE providers and streams only)."""

import asyncio
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from pqp.core.enums import Interval, QualityStatus
from pqp.market_data.providers.base import BarsRequest, FeedType
from pqp.market_data.providers.config import RateLimit
from pqp.market_data.realtime.engine import (
    TRANSITIONS,
    EngineLoopError,
    IngestionEngine,
    IngestionState,
    InvalidTransition,
    ProviderIngestConfig,
    ProviderRunner,
)
from pqp.market_data.realtime.queue import EventType
from pqp.market_data.realtime.scheduler import Job, JobScheduler
from pqp.market_data.realtime.stream import StreamPolicy
from pqp.market_data.resilience import LimiterLoopError, RateLimiter
from tests.fakes.streams import Clock, FakeSource, FakeStream
from tests.unit.p3d.helpers import ref, until

S = IngestionState


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def cfg(source: FakeSource, **kw: Any) -> ProviderIngestConfig:
    base: dict[str, Any] = dict(provider=source.code, source=source,
                                symbols=(ref("AAPL", 1), ref("MSFT", 2)),
                                snapshot_interval_s=0.01, job_timeout_s=1.0,
                                degrade_after=2, fail_after=4, probe_interval_s=0.01)  # fmt: skip
    base.update(kw)
    return ProviderIngestConfig(**base)  # type: ignore[arg-type]


# ---- A: lifecycle --------------------------------------------------------------------------


def test_transition_table_rejects_illegal_moves() -> None:
    assert S.RUNNING in TRANSITIONS[S.STARTING] and S.RUNNING not in TRANSITIONS[S.STOPPED]
    clock = Clock()
    runner = ProviderRunner(cfg(FakeSource("lb", clock)), JobScheduler(), _metrics(),
                            clock, lambda: 0.0, None)  # fmt: skip
    with pytest.raises(InvalidTransition, match="STOPPED -> RUNNING"):
        runner.transition(S.RUNNING, "skip starting")
    with pytest.raises(InvalidTransition):
        runner.pause()  # cannot pause a stopped provider
    for state in S:  # every state has a defined set; STOPPING only leads to STOPPED
        assert state in TRANSITIONS
    assert TRANSITIONS[S.STOPPING] == frozenset({S.STOPPED})


def _metrics() -> Any:
    from pqp.market_data.realtime.metrics import MetricsRegistry

    return MetricsRegistry()


def test_parallel_providers_start_pause_resume_stop_independently() -> None:
    clock = Clock()
    lb, ib = FakeSource("longbridge", clock), FakeSource("ibkr", clock)

    async def go() -> IngestionEngine:
        engine = IngestionEngine(clock=clock, tick_s=0.002)
        engine.add_provider(cfg(lb))
        engine.add_provider(cfg(ib))
        assert await engine.start() == {"longbridge": "RUNNING", "ibkr": "RUNNING"}
        await until(lambda: lb.calls >= 2 and ib.calls >= 2)
        engine.pause("longbridge")
        frozen = lb.calls
        await until(lambda: ib.calls >= frozen + 3)
        assert lb.calls <= frozen + 1  # paused: at most the in-flight run completes
        engine.resume("longbridge")
        await until(lambda: lb.calls >= frozen + 2)
        await engine.stop("ibkr")
        stopped_at = ib.calls
        await until(lambda: lb.calls >= frozen + 4)
        assert ib.calls == stopped_at and engine.runners["ibkr"].state is S.STOPPED
        assert engine.runners["longbridge"].state is S.RUNNING
        await engine.stop()
        return engine

    engine = run(go())
    lifecycle = [(e.from_state, e.to_state) for e in engine.runners["longbridge"].lifecycle]
    assert lifecycle[:2] == [(S.STOPPED, S.STARTING), (S.STARTING, S.RUNNING)]
    assert (S.RUNNING, S.PAUSED) in lifecycle and (S.PAUSED, S.RUNNING) in lifecycle
    assert lifecycle[-1] == (S.STOPPING, S.STOPPED) and not engine.scheduler.running


def test_quotes_flow_through_queue_into_latest_book_with_quality() -> None:
    clock = Clock()
    lb = FakeSource("longbridge", clock)

    async def go() -> IngestionEngine:
        engine = IngestionEngine(clock=clock, tick_s=0.002)
        engine.add_provider(cfg(lb))
        await engine.start()
        await until(lambda: len(engine.runners["longbridge"].latest) == 2)
        await engine.stop()
        return engine

    runner = run(go()).runners["longbridge"]
    latest = runner.latest[("AAPL", 1)]
    assert latest.observation.quote.last_price == Decimal(100)
    assert latest.quality is QualityStatus.VALID and latest.event_time is not None
    assert runner.queue.stats.consumed >= 2


# ---- E: failure isolation and recovery -------------------------------------------------------


def test_failing_provider_degrades_fails_is_isolated_and_recovers() -> None:
    clock = Clock()
    bad, good = FakeSource("ibkr", clock, down=True), FakeSource("longbridge", clock)
    windows: list[tuple[str, datetime, datetime]] = []

    async def backfill(runner: ProviderRunner, start: datetime, end: datetime) -> None:
        windows.append((runner.code, start, end))

    async def go() -> IngestionEngine:
        engine = IngestionEngine(clock=clock, tick_s=0.002, on_backfill=backfill)
        engine.add_provider(cfg(bad))
        engine.add_provider(cfg(good))
        await engine.start()
        await until(lambda: engine.runners["ibkr"].state is S.FAILED)
        good_calls = good.calls
        await until(lambda: good.calls >= good_calls + 3)  # the healthy one keeps going
        assert engine.runners["longbridge"].state is S.RUNNING
        assert engine.health_report()["providers"]["ibkr"]["status"] == "FAILED"
        clock.advance(minutes=5)
        bad.down = False  # outage over -> the probe notices
        await until(lambda: engine.runners["ibkr"].state is S.RUNNING)
        await until(lambda: ("ibkr", 1) and len(engine.runners["ibkr"].latest) == 2)
        await engine.stop()
        return engine

    engine = run(go())
    states = [e.to_state for e in engine.runners["ibkr"].lifecycle]
    assert states[:5] == [S.STARTING, S.RUNNING, S.DEGRADED, S.FAILED, S.STARTING]
    assert S.RUNNING in states[4:]
    reasons = [e.reason for e in engine.runners["ibkr"].lifecycle]
    assert any("isolated" in r for r in reasons) and "recovered" in reasons
    assert windows and windows[0][0] == "ibkr" and windows[0][2] > windows[0][1]
    m = engine.metrics.provider("ibkr")
    assert m.recoveries == 1 and m.failures >= 4
    assert engine.metrics.provider("longbridge").failures == 0  # never touched by ibkr's outage
    recovery_flags = [lq.flags for lq in engine.runners["ibkr"].latest.values()]
    assert any("AFTER_RECOVERY" in f for f in recovery_flags)


def test_stale_or_undated_quotes_never_pose_as_latest() -> None:
    clock = Clock()
    src = FakeSource("longbridge", clock)

    async def go() -> ProviderRunner:
        engine = IngestionEngine(clock=clock, tick_s=0.002)
        runner = engine.add_provider(cfg(src, symbols=(ref("AAPL", 1),)))
        await engine.start()
        await until(lambda: ("AAPL", 1) in runner.latest)
        fresh = runner.latest[("AAPL", 1)].event_time
        src.frozen_time = fresh - timedelta(hours=2)  # vendor now serves an OLD quote
        src.price = Decimal(90)
        consumed = runner.queue.stats.consumed
        await until(lambda: runner.queue.stats.consumed >= consumed + 2)
        assert runner.latest[("AAPL", 1)].event_time == fresh  # old quote did not replace it
        src.frozen_time, src.no_event_time = None, True  # now no event time at all
        consumed = runner.queue.stats.consumed
        await until(lambda: runner.queue.stats.consumed >= consumed + 2)
        await engine.stop()
        return runner

    runner = run(go())
    latest = runner.latest[("AAPL", 1)]
    assert latest.observation.quote.last_price == Decimal(100)  # still the newest known quote
    m = runner.metrics.provider("longbridge")
    assert m.stale >= 1 and m.latency_unknown >= 1  # unknown latency counted, never as zero


def test_missing_symbols_and_duplicates_are_counted() -> None:
    clock = Clock()
    src = FakeSource("longbridge", clock, missing=("MSFT",))
    src.frozen_time = clock() - timedelta(seconds=1)  # identical quote every poll

    async def go() -> ProviderRunner:
        engine = IngestionEngine(clock=clock, tick_s=0.002)
        runner = engine.add_provider(cfg(src))
        await engine.start()
        await until(lambda: runner.metrics.provider("longbridge").duplicates >= 2)
        await engine.stop()
        return runner

    m = run(go()).metrics.provider("longbridge")
    assert m.missing >= 1 and m.duplicates >= 2


# ---- streams inside the engine ------------------------------------------------------------


def test_engine_stream_events_and_reconnect() -> None:
    clock = Clock()
    src = FakeSource("longbridge", clock)
    stream = FakeStream("longbridge", clock)
    policy = StreamPolicy(connect_timeout_s=0.05, heartbeat_timeout_s=1.0, max_reconnects=3,
                          base_backoff_s=0.001, jitter=False)  # fmt: skip

    async def go() -> ProviderRunner:
        engine = IngestionEngine(clock=clock, tick_s=0.002)
        runner = engine.add_provider(cfg(src, symbols=(ref("AAPL", 1),), stream=stream,
                                         stream_policy=policy, snapshot_interval_s=60))  # fmt: skip
        await engine.start()
        await until(lambda: stream.connects == 1 and stream._queue is not None)
        await asyncio.sleep(0.01)
        stream.push(1, "101")
        await until(lambda: runner.latest.get(("AAPL", 1)) is not None
                    and runner.latest[("AAPL", 1)].observation.quote.last_price == 101)  # fmt: skip
        stream.drop()
        await until(lambda: stream.connects == 2)
        await engine.stop()
        return runner

    runner = run(go())
    assert runner.latest[("AAPL", 1)].observation.feed is FeedType.UNKNOWN  # never assumed RT
    assert runner.stream is not None and runner.stream.recoveries
    assert any(e.to_state is S.STOPPED for e in runner.lifecycle)


def test_bar_backfill_uses_only_the_fake_and_lands_in_memory() -> None:
    clock = Clock()
    src = FakeSource("longbridge", clock)

    def requests(now: datetime) -> list[BarsRequest]:
        return [BarsRequest(symbol=ref("AAPL", 1), interval=Interval.M1,
                            start=now - timedelta(minutes=10), end=now)]  # fmt: skip

    async def go() -> ProviderRunner:
        engine = IngestionEngine(clock=clock, tick_s=0.002)
        runner = engine.add_provider(cfg(src, symbols=(), bar_requests=requests,
                                         backfill_interval_s=0.01))  # fmt: skip
        await engine.start()
        await until(lambda: len(runner.bars) >= 3)
        await engine.stop()
        return runner

    runner = run(go())
    assert src.bar_calls >= 1 and all(e.event_type is EventType.BAR for e in runner.bars)


# ---- 3D-6 scheduling ----------------------------------------------------------------------


def test_scheduler_priority_concurrency_timeout_cancel_and_overrun() -> None:
    order: list[str] = []
    active = {"now": 0, "max": 0}

    def job(name: str, delay: float) -> Any:
        async def body() -> None:
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
            order.append(name)
            await asyncio.sleep(delay)
            active["now"] -= 1

        return body

    async def go() -> JobScheduler:
        sched = JobScheduler(max_concurrency=2, tick_s=0.002)
        sched.add(Job("low", "p", job("low", 0.01), 10.0, priority=200))
        sched.add(Job("high", "p", job("high", 0.01), 10.0, priority=1))
        sched.add(Job("mid", "q", job("mid", 0.01), 10.0, priority=50))
        sched.add(Job("slow", "q", job("slow", 1.0), 0.01, priority=300, timeout_s=0.03))
        sched.start()
        await until(lambda: sched.jobs["slow"].timeouts >= 1)
        assert sched.pause(provider="q") == 2
        await sched.cancel("low")
        with pytest.raises(ValueError, match="already scheduled"):
            sched.add(Job("high", "p", job("x", 0), 1.0))
        cancelled = await sched.stop()
        assert cancelled >= 0
        return sched

    sched = run(go())
    assert order[:2] == ["high", "mid"]  # priority order under a concurrency limit of 2
    assert active["max"] <= 2 and "low" not in sched.jobs
    assert sched.jobs["slow"].timeouts >= 1 and sched.jobs["slow"].failures >= 1


def test_scheduler_skips_overlapping_runs() -> None:
    async def go() -> Job:
        sched = JobScheduler(max_concurrency=4, tick_s=0.002)

        async def long_run() -> None:
            await asyncio.sleep(0.05)

        j = sched.add(Job("long", "p", long_run, 0.005, timeout_s=1.0))
        sched.start()
        await until(lambda: j.overruns >= 3)
        await sched.stop()
        return j

    j = run(go())
    assert j.overruns >= 3 and j.runs <= 3  # never more than one run of a job at a time


# ---- rate limiter / event loop safety --------------------------------------------------------


def test_jobs_respect_the_provider_limiter_including_retries() -> None:
    clock = Clock()
    mono = {"t": 0.0}
    grants: list[float] = []

    async def fake_sleep(s: float) -> None:
        mono["t"] += s
        await asyncio.sleep(0)

    class Recording(RateLimiter):
        async def acquire(self) -> None:
            await super().acquire()
            grants.append(mono["t"])

    async def go() -> None:
        limiter = Recording([RateLimit(calls=2, per_seconds=1)], clock=lambda: mono["t"],
                            sleep=fake_sleep)  # fmt: skip
        src = FakeSource("longbridge", clock, limiter=limiter, fail_next=2)
        engine = IngestionEngine(clock=clock, tick_s=0.001)
        engine.add_provider(cfg(src, batch_size=1))
        await engine.start()
        await until(lambda: len(grants) >= 8)
        await engine.stop()

    run(go())
    for a, b in zip(grants, grants[2:], strict=False):  # any 3 grants span >= 1 s
        assert b - a >= 1.0 - 1e-9  # failed calls (retries) also went through the limiter


def test_engine_and_limiters_are_bound_to_one_event_loop() -> None:
    clock = Clock()
    limiter = RateLimiter([RateLimit(calls=100, per_seconds=1)])
    src = FakeSource("longbridge", clock, limiter=limiter)
    engine = IngestionEngine(clock=clock, tick_s=0.002)
    engine.add_provider(cfg(src))

    async def first() -> None:
        await engine.start()
        await until(lambda: src.calls >= 1)
        await engine.stop()

    run(first())
    with pytest.raises(EngineLoopError, match="another event loop"):
        run(engine.start())
    with pytest.raises(LimiterLoopError):
        run(limiter.acquire())


def test_provider_start_failure_is_isolated() -> None:
    clock = Clock()

    async def go() -> dict[str, str]:
        engine = IngestionEngine(clock=clock, tick_s=0.002)
        engine.add_provider(cfg(FakeSource("longbridge", clock)))
        broken = engine.add_provider(cfg(FakeSource("ibkr", clock)))
        broken.queue.start_consumer(lambda e: asyncio.sleep(0))  # consumer already running
        outcome = await engine.start()
        await engine.stop("longbridge")
        return outcome

    outcome = run(go())
    assert outcome["longbridge"] == "RUNNING" and outcome["ibkr"].startswith("FAILED")
