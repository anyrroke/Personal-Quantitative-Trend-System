"""Phase 3D-R1 (2026-12-12): stream / runner events reach the health book, the Watchdog really
controls runner lifecycles through the RunnerSupervisor (bounded, locked, fail closed), and the
monitor reflects the same state. Fake providers + SYNTHETIC data only (no network: conftest)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal
from typing import Any

from pqp.core.models import Quote
from pqp.market_data.providers.base import (
    Entitlement,
    FeedType,
    QuoteObservation,
    TimestampBasis,
)
from pqp.market_data.realtime.engine import (
    IngestionEngine,
    IngestionState,
    ProviderIngestConfig,
    ProviderRunner,
)
from pqp.market_data.realtime.events import HealthEvent, HealthEventKind
from pqp.market_data.realtime.health import AlertKind, Condition, ProviderHealthBook, Watchdog
from pqp.market_data.realtime.monitor import IngestionMonitor
from pqp.market_data.realtime.restart import (
    InMemoryRestartLedger,
    RestartOutcome,
    RunnerSupervisor,
)
from pqp.market_data.realtime.stream import StreamPolicy
from pqp.market_data.realtime.tasks import IngestionOrchestrator
from tests.fakes.streams import Clock, FakeSource, FakeStream
from tests.unit.p3d.helpers import ref, until

S = IngestionState


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def cfg(source: Any, **kw: Any) -> ProviderIngestConfig:
    base: dict[str, Any] = dict(provider=source.code, source=source, symbols=(ref("AAPL", 1),),
                                snapshot_interval_s=60, job_timeout_s=1.0, degrade_after=2,
                                fail_after=50, probe_interval_s=60)  # fmt: skip
    base.update(kw)
    return ProviderIngestConfig(**base)


class Rig:
    """engine + health book + watchdog + supervisor wired exactly like the runtime does."""

    def __init__(self, clock: Clock, *, max_restarts: int = 3, ledger: Any = None,
                 restart_on_failures: bool = False) -> None:  # fmt: skip
        self.clock = clock
        self.health = ProviderHealthBook(clock=clock)
        self.watchdog = Watchdog(self.health, clock=clock, heartbeat_timeout=timedelta(seconds=30),
                                 max_restarts=max_restarts, restart_window=timedelta(hours=1),
                                 max_consecutive_failures=3,
                                 restart_on_failures=restart_on_failures)  # fmt: skip
        self.engine = IngestionEngine(clock=clock, tick_s=0.002, observer=self.health,
                                      heartbeat=self.watchdog.heartbeat)  # fmt: skip
        self.ledger = ledger or InMemoryRestartLedger()
        self.supervisor = RunnerSupervisor(self.engine, self.ledger, drain_timeout_s=0.05,
                                           clock=clock)  # fmt: skip
        self.watchdog.restart_worker = self.supervisor.restart_or_raise
        self.watchdog.ledger = self.ledger

    def runner(self, code: str) -> ProviderRunner:
        return self.engine.runners[code]


async def started(rig: Rig, *sources: Any, **kw: Any) -> None:
    for s in sources:
        rig.engine.add_provider(cfg(s, **kw))
        rig.watchdog.register_worker(f"runner:{s.code}")
    await rig.engine.start()
    for s in sources:
        await until(lambda s=s: s.calls >= 1)
        await asyncio.sleep(0.02)


# ---- 1, 5, 6: event and quote facts reach the health book -------------------------------------


def test_r1_01_runner_quotes_make_a_provider_healthy() -> None:
    clock = Clock()
    rig = Rig(clock)

    async def go() -> None:
        await started(rig, FakeSource("fake_a", clock))
        await until(lambda: rig.health.assess("fake_a")["metrics"]["successes"] >= 1)
        await rig.engine.stop()

    run(go())
    a = rig.health.assess("fake_a")
    assert a["status"] == "HEALTHY", a
    assert a["metrics"]["last_event_time"] == (Clock().now - timedelta(seconds=1)).isoformat()


def test_r1_05_06_undated_and_unknown_feed_quotes_are_never_healthy() -> None:
    clock = Clock()
    rig = Rig(clock)

    async def go() -> None:
        await started(rig, FakeSource("fake_a", clock, no_event_time=True),
                      FakeSource("fake_b", clock, feed=FeedType.UNKNOWN))  # fmt: skip
        await until(lambda: all(rig.health.assess(c)["metrics"]["successes"] for c in
                                ("fake_a", "fake_b")))  # fmt: skip
        await rig.engine.stop()

    run(go())
    a, b = rig.health.assess("fake_a"), rig.health.assess("fake_b")
    assert a["status"] == "DEGRADED" and Condition.EVENT_TIME_UNKNOWN.value in a["conditions"]
    assert b["status"] == "DEGRADED" and Condition.FEED_UNKNOWN.value in b["conditions"]
    assert b["metrics"]["feed_type"] == "UNKNOWN"


def test_r1_02_stream_disconnect_and_reconnect_reach_the_health_book() -> None:
    clock = Clock()
    rig = Rig(clock)
    stream = FakeStream("fake_a", clock)
    policy = StreamPolicy(connect_timeout_s=0.05, heartbeat_timeout_s=1.0, max_reconnects=3,
                          base_backoff_s=0.001, jitter=False)  # fmt: skip

    async def go() -> None:
        await started(rig, FakeSource("fake_a", clock), stream=stream, stream_policy=policy)
        await until(lambda: stream.connects == 1 and stream._queue is not None)
        assert rig.health.stats["fake_a"].connected is True
        stream.drop()
        await until(lambda: stream.connects == 2 and rig.health.stats["fake_a"].reconnects == 1)
        await rig.engine.stop()

    run(go())
    m = rig.health.assess("fake_a")["metrics"]
    assert m["disconnects"] == 1 and m["reconnects"] == 1
    assert m["connected"] is None  # deliberate stop at shutdown: not reported as a failure


# ---- 13, 17: duplicate and out-of-order events --------------------------------------------------


def test_r1_13_17_duplicate_or_older_events_never_fake_a_recovery() -> None:
    clock = Clock()
    hb = ProviderHealthBook(clock=clock)

    def ev(seq: int, kind: HealthEventKind) -> HealthEvent:
        return HealthEvent(provider="p", origin="stream#1", seq=seq, kind=kind, at=clock())

    assert hb.publish_health(ev(1, HealthEventKind.CONNECTED))
    assert hb.publish_health(ev(3, HealthEventKind.DISCONNECTED))
    assert not hb.publish_health(ev(2, HealthEventKind.RECONNECTED))  # late: ignored
    assert not hb.publish_health(ev(3, HealthEventKind.DISCONNECTED))  # duplicate: ignored
    s = hb.stats["p"]
    assert s.connected is False and s.ignored_events == 2 and s.reconnects == 0
    assert hb.publish_health(ev(4, HealthEventKind.RECONNECTED)) and s.connected is True
    # another origin (a new stream after a restart) has its own sequence
    other = HealthEvent(provider="p", origin="stream#2", seq=1,
                        kind=HealthEventKind.DISCONNECTED, at=clock())  # fmt: skip
    assert hb.publish_health(other)


# ---- 7, 8, 9, 10: the Watchdog really restarts runners, bounded and isolated ---------------------


def test_r1_07_08_heartbeat_loss_really_replaces_the_runner() -> None:
    clock = Clock()
    rig = Rig(clock)
    a, b = FakeSource("fake_a", clock), FakeSource("fake_b", clock)

    async def go() -> list[AlertKind]:
        await started(rig, a, b)
        old_a, old_b = rig.runner("fake_a"), rig.runner("fake_b")
        clock.advance(seconds=31)
        rig.watchdog.heartbeat("runner:fake_b")  # b keeps beating, a does not
        kinds = [x.kind for x in await rig.watchdog.check()]
        await until(lambda: a.calls >= 2)  # the fresh runner ran its first job
        assert rig.runner("fake_a") is not old_a and rig.runner("fake_a").state is S.RUNNING
        assert old_a.state is S.STOPPED and rig.runner("fake_b") is old_b  # b untouched
        assert old_b.state is S.RUNNING
        await rig.engine.stop()
        return kinds

    kinds = run(go())
    assert kinds == [AlertKind.WORKER_HEARTBEAT_LOST, AlertKind.RESTARTED]
    assert rig.supervisor.history[-1][2] is RestartOutcome.RESTARTED


def test_r1_09_restart_limit_is_enforced_through_the_ledger() -> None:
    clock = Clock()
    rig = Rig(clock, max_restarts=2)
    a = FakeSource("fake_a", clock)

    async def go() -> list[list[AlertKind]]:
        await started(rig, a)
        rounds = []
        for _ in range(4):
            clock.advance(seconds=31)
            rounds.append([x.kind for x in await rig.watchdog.check()])
            await asyncio.sleep(0.05)
        await rig.engine.stop()
        return rounds

    rounds = run(go())
    assert rounds[0][-1] is AlertKind.RESTARTED and rounds[1][-1] is AlertKind.RESTARTED
    assert rounds[2] == [AlertKind.WORKER_HEARTBEAT_LOST, AlertKind.RESTART_LIMIT_REACHED]
    assert rounds[3] == []  # no loop, no alert storm
    assert rig.ledger.count_since("runner:fake_a", clock() - timedelta(hours=2)) == 2


def test_r1_03_consecutive_failures_trigger_a_bounded_restart() -> None:
    clock = Clock()
    rig = Rig(clock, restart_on_failures=True)
    a = FakeSource("fake_a", clock, down=True)

    async def go() -> list[AlertKind]:
        await started(rig, a, snapshot_interval_s=0.01)
        await until(lambda: rig.health.stats["fake_a"].consecutive_failures >= 3)
        old = rig.runner("fake_a")
        kinds = [x.kind for x in await rig.watchdog.check()]
        assert rig.runner("fake_a") is not old
        await rig.engine.stop()
        return kinds

    kinds = run(go())
    assert AlertKind.CONSECUTIVE_FAILURES in kinds and AlertKind.RESTARTED in kinds


# ---- 15, 11, 12: concurrency, shutdown, operator stop, fail closed ------------------------------


def test_r1_15_concurrent_restarts_run_once() -> None:
    clock = Clock()
    rig = Rig(clock)

    async def go() -> list[RestartOutcome]:
        await started(rig, FakeSource("fake_a", clock))
        outcomes = await asyncio.gather(rig.supervisor.restart("fake_a"),
                                        rig.supervisor.restart("fake_a"))  # fmt: skip
        await rig.engine.stop()
        return list(outcomes)

    outcomes = run(go())
    assert sorted(o.value for o in outcomes) == ["ALREADY_RESTARTING", "RESTARTED"]
    assert rig.ledger.count_since("runner:fake_a", Clock().now - timedelta(days=1)) == 1


def test_r1_11_12_no_restart_during_shutdown_or_after_an_operator_stop() -> None:
    clock = Clock()
    rig = Rig(clock)

    async def go() -> tuple[RestartOutcome, RestartOutcome, list[AlertKind]]:
        await started(rig, FakeSource("fake_a", clock), FakeSource("fake_b", clock))
        await rig.supervisor.stop_by_operator("fake_b")
        stopped = await rig.supervisor.restart("fake_b")
        await rig.engine.stop()
        during = await rig.supervisor.restart("fake_a")
        clock.advance(seconds=31)
        kinds = [x.kind for x in await rig.watchdog.check()]
        return stopped, during, kinds

    stopped, during, kinds = run(go())
    assert stopped is RestartOutcome.REFUSED_STOPPED and during is RestartOutcome.REFUSED_SHUTDOWN
    # a refused restart consumes no restart budget (nothing recorded in the ledger)
    assert rig.ledger.count_since("runner:fake_a", Clock().now - timedelta(days=1)) == 0
    assert AlertKind.RESTART_FAILED in kinds and AlertKind.RESTARTED not in kinds
    assert all(r.state is S.STOPPED for r in rig.engine.runners.values())


def test_r1_ledger_unavailable_fails_closed() -> None:
    class BrokenLedger(InMemoryRestartLedger):
        def record_restart(self, subject: str, at: Any, reason: str) -> None:
            raise ConnectionError("restart store unavailable")

    clock = Clock()
    rig = Rig(clock, ledger=BrokenLedger())

    async def go() -> tuple[RestartOutcome, list[Any]]:
        await started(rig, FakeSource("fake_a", clock))
        old = rig.runner("fake_a")
        outcome = await rig.supervisor.restart("fake_a")
        assert rig.runner("fake_a") is old and old.state is S.RUNNING  # untouched
        clock.advance(seconds=31)
        alerts = await rig.watchdog.check()
        await rig.engine.stop()
        return outcome, alerts

    outcome, alerts = run(go())
    assert outcome is RestartOutcome.REFUSED_LEDGER_UNAVAILABLE
    failed = [a for a in alerts if a.kind is AlertKind.RESTART_FAILED]
    assert failed and "REFUSED_LEDGER_UNAVAILABLE" in failed[0].detail


# ---- 4, 16, 18, 19: data quality, silence, alert suppression ------------------------------------


def test_r1_04_frozen_prices_through_the_engine() -> None:
    clock = Clock()
    rig = Rig(clock)
    a = FakeSource("fake_a", clock)

    async def go() -> None:
        await started(rig, a, snapshot_interval_s=0.01)
        for _ in range(6):  # event time advances, the price never changes
            n = a.calls
            clock.advance(seconds=5)
            await until(lambda n=n: a.calls > n + 1)
        await rig.engine.stop()

    run(go())
    assert Condition.FROZEN.value in rig.health.assess("fake_a")["conditions"]


def test_r1_16_bad_quality_during_reconnect_is_reported() -> None:
    clock = Clock()
    rig = Rig(clock)
    stream = FakeStream("fake_a", clock)
    policy = StreamPolicy(connect_timeout_s=0.05, heartbeat_timeout_s=1.0, max_reconnects=3,
                          base_backoff_s=0.001, jitter=False)  # fmt: skip

    async def go() -> None:
        await started(rig, FakeSource("fake_a", clock), stream=stream, stream_policy=policy)
        await until(lambda: stream._queue is not None)
        stream.drop()
        await until(lambda: stream.connects == 2 and stream._queue is not None)
        await asyncio.sleep(0.02)
        stream.push(1, "-5")  # non-positive price right after the reconnect
        await until(lambda: rig.health.stats["fake_a"].last_quality == "INVALID")
        await rig.engine.stop()

    run(go())
    assert Condition.BAD_QUALITY.value in rig.health.assess("fake_a")["conditions"]


def test_r1_18_19_silence_is_alerted_once_and_clears_after_data_returns() -> None:
    clock = Clock()
    rig = Rig(clock)
    a = FakeSource("fake_a", clock)

    async def go() -> list[list[AlertKind]]:
        await started(rig, a)
        clock.advance(minutes=6)
        rig.watchdog.heartbeat("runner:fake_a")
        first = [x.kind for x in await rig.watchdog.check()]
        second = [x.kind for x in await rig.watchdog.check()]
        await rig.supervisor.restart("fake_a", "test")  # fresh data arrives
        await until(lambda: a.calls >= 2)
        third = [x.kind for x in await rig.watchdog.check()]
        await rig.engine.stop()
        return [first, second, third]

    first, second, third = run(go())
    assert AlertKind.NO_NEW_DATA in first and second == [] and third == []
    assert "NO_NEW_DATA:fake_a" not in rig.watchdog.status()["open_alerts"]


# ---- 14, 20: monitor consistency, clean restart of the whole engine -----------------------------


def test_r1_14_monitor_reports_exactly_the_health_book() -> None:
    clock = Clock()
    rig = Rig(clock)

    async def go() -> dict[str, Any]:
        await started(rig, FakeSource("fake_a", clock), FakeSource("fake_b", clock, down=True),
                      snapshot_interval_s=0.01)  # fmt: skip
        await until(lambda: rig.health.stats.get("fake_b") is not None
                    and rig.health.stats["fake_b"].consecutive_failures >= 3)  # fmt: skip
        mon = IngestionMonitor(IngestionOrchestrator({}, clock=clock), rig.health, rig.watchdog,
                               scheduler=rig.engine.scheduler, engine=rig.engine,
                               clock=clock)  # fmt: skip
        snap = mon.snapshot()
        await rig.engine.stop()
        return snap

    snap = run(go())
    rows = {r["provider"]: r for r in snap["providers"]}
    for code in ("fake_a", "fake_b"):
        assert rows[code]["status"] == rig.health.assess(code)["status"]
    assert rows["fake_a"]["status"] == "HEALTHY" and rows["fake_b"]["status"] == "UNAVAILABLE"


def test_r1_20_engine_stop_releases_jobs_streams_and_a_new_engine_starts_clean() -> None:
    clock = Clock()
    stream = FakeStream("fake_a", clock)
    policy = StreamPolicy(connect_timeout_s=0.05, heartbeat_timeout_s=1.0, base_backoff_s=0.001,
                          jitter=False)  # fmt: skip

    async def go() -> None:
        rig = Rig(clock)
        await started(rig, FakeSource("fake_a", clock), stream=stream, stream_policy=policy)
        await until(lambda: stream._queue is not None)
        await rig.engine.stop()
        assert rig.engine.scheduler.jobs == {} and not rig.engine.scheduler.running
        runner = rig.runner("fake_a")
        assert runner.stream is not None and not runner.stream.running
        rig2 = Rig(clock)
        src = FakeSource("fake_a", clock)
        await started(rig2, src)
        assert rig2.runner("fake_a").state is S.RUNNING
        await rig2.engine.stop()

    run(go())


def test_r1_engine_receipt_time_never_becomes_event_time() -> None:
    clock = Clock()
    hb = ProviderHealthBook(clock=clock)
    q = Quote(source="p", source_ts=clock(), received_at=clock(), instrument_id=1,
              last_price=Decimal("10"))  # fmt: skip
    hb.observe_quote("p", QuoteObservation(q, "X", "USD", None, FeedType.REALTIME,
                                           Entitlement.UNKNOWN, TimestampBasis.RECEIVED, {}),
                     clock())  # fmt: skip
    m = hb.assess("p")["metrics"]
    assert m["last_event_time"] is None and m["data_latency_last_s"] is None
