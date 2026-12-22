"""Phase 3D WP3D-1/2/3/5/7 (2026-12-04): ingestion tasks, fetch records, retry / error classes,
health, watchdog and the monitoring service - fake providers and injected faults only
(SYNTHETIC TEST DATA, no network: see conftest). Scenario numbers refer to the WP3D-7 list."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from pqp.core.enums import Interval, PriceAdjustment, QualityStatus
from pqp.core.errors import MissingCredentialsError
from pqp.core.models import Bar, Quote
from pqp.market_data.brokers import crosscheck as xc
from pqp.market_data.providers.base import (
    BarSeries,
    BarsRequest,
    Entitlement,
    FeedType,
    QuoteBatch,
    QuoteObservation,
    RawEnvelope,
    SymbolRef,
    TimestampBasis,
)
from pqp.market_data.providers.config import RetryPolicy
from pqp.market_data.providers.errors import (
    AuthenticationError,
    DataFormatError,
    NotSupportedError,
    PermissionDeniedError,
    ProviderUnavailableError,
    QuotaExhaustedError,
    RateLimitedError,
    SymbolNotFoundError,
)
from pqp.market_data.realtime.health import (
    AlertKind,
    Condition,
    HealthStatus,
    ProviderHealthBook,
    Watchdog,
)
from pqp.market_data.realtime.monitor import IngestionMonitor
from pqp.market_data.realtime.scheduler import JobScheduler
from pqp.market_data.realtime.tasks import (
    DURABILITY,
    QUOTES,
    TASK_TRANSITIONS,
    DuplicateRunError,
    ErrorClass,
    IngestionOrchestrator,
    IngestionTask,
    InvalidTaskTransition,
    TaskRun,
    TaskState,
    classify,
    is_retryable,
)
from pqp.services.monitoring import IngestionMonitoringService
from pqp.services.result import ContractStatus, Trust
from tests.fakes.streams import Clock
from tests.unit.p3d.helpers import T0, ref

Step = BaseException | str | float | None  # exception, "hang", delay (s), None = normal


class Scripted:
    """Fake MarketDataSource with a per-call fault script (SYNTHETIC)."""

    def __init__(self, code: str, clock: Clock, script: list[Step] | None = None, *,
                 feed: FeedType = FeedType.REALTIME,
                 basis: TimestampBasis = TimestampBasis.VENDOR_AWARE,
                 lag: timedelta = timedelta(seconds=1), price: str = "100",
                 missing: tuple[int, ...] = (), currency: str = "USD",
                 bars: Callable[[BarsRequest, datetime], tuple[Bar, ...]] | None = None,
                 ) -> None:  # fmt: skip
        self.code, self.clock, self.script = code, clock, list(script or [])
        self.feed, self.basis, self.lag, self.price = feed, basis, lag, Decimal(price)
        self.missing, self.currency, self.bars = missing, currency, bars
        self.calls = self.active = self.max_active = 0

    async def _step(self) -> None:
        self.calls += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            step = self.script.pop(0) if self.script else None
            if step == "hang":
                await asyncio.sleep(3600)
            elif isinstance(step, float):
                await asyncio.sleep(step)
            elif isinstance(step, BaseException):
                raise step
        finally:
            self.active -= 1

    async def get_quotes(self, symbols: tuple[SymbolRef, ...]) -> QuoteBatch:
        await self._step()
        now = self.clock()
        out = []
        for r in symbols:
            if r.instrument_id in self.missing:
                continue
            ts = now if self.basis is TimestampBasis.RECEIVED else now - self.lag
            q = Quote(source=self.code, source_ts=ts, received_at=now,
                      instrument_id=r.instrument_id, last_price=self.price,
                      bid=self.price - Decimal("0.01"),
                      ask=self.price + Decimal("0.01"))  # fmt: skip
            out.append(
                QuoteObservation(
                    q,
                    r.vendor_symbol,
                    self.currency,
                    "XNAS",
                    self.feed,
                    Entitlement.UNKNOWN,
                    self.basis,
                    {"last": str(self.price)},
                )
            )
        raw = RawEnvelope(source=self.code, endpoint="quote", received_at=now,
                          payload_json={"n": len(out)})  # fmt: skip
        return QuoteBatch(tuple(out), (raw,), tuple(f"{m}" for m in self.missing))

    async def get_historical_bars(self, request: BarsRequest) -> BarSeries:
        await self._step()
        assert self.bars is not None
        bars = self.bars(request, self.clock())
        raw = RawEnvelope(source=self.code, endpoint="bars", received_at=self.clock(),
                          payload_json={"n": len(bars)})  # fmt: skip
        return BarSeries(self.code, request.symbol.instrument_id, request.symbol.vendor_symbol,
                         request.interval, request.adjustment, self.currency, FeedType.HISTORICAL,
                         TimestampBasis.VENDOR_AWARE, "fake", bars, (raw,))  # fmt: skip


def minute_bars(prices: list[tuple[str, str, str, str]], order: list[int] | None = None):
    def make(request: BarsRequest, now: datetime) -> tuple[Bar, ...]:
        bars = [Bar(source="fake", source_ts=request.start + timedelta(minutes=i), received_at=now,
                    instrument_id=request.symbol.instrument_id, interval=Interval.M1,
                    bar_start_ts=request.start + timedelta(minutes=i), open=Decimal(o),
                    high=Decimal(h), low=Decimal(lo), close=Decimal(c), volume=Decimal(100))
                for i, (o, h, lo, c) in enumerate(prices)]  # fmt: skip
        return tuple(bars[i] for i in order) if order else tuple(bars)

    return make


class Sleeps:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, s: float) -> None:
        self.delays.append(s)


def build(sources: dict[str, Scripted], clock: Clock, **kw: Any):
    health = ProviderHealthBook(clock=clock)
    sleeps = Sleeps()
    kw.setdefault("retry", RetryPolicy(max_attempts=3, base_delay_s=1.0, jitter=True))
    orch = IngestionOrchestrator(sources, clock=clock, sleep=sleeps, rand=lambda: 0.5,
                                 observers=[health.observe], **kw)  # fmt: skip
    return orch, health, sleeps


A, B, C = ref("AAA", 1), ref("BBB", 2), ref("CCC", 3)


def task(provider: str = "fake_a", *refs: SymbolRef, tid: str = "t1", **kw: Any) -> IngestionTask:
    return IngestionTask(tid, provider, refs or (A,), **kw)


def run(coro: Awaitable[Any]) -> Any:
    return asyncio.run(coro)  # type: ignore[arg-type]


# ---- 1, 2, 3: normal, concurrent, isolated failure ------------------------------------------


def test_s01_single_provider_records_every_required_field() -> None:
    clock = Clock(T0)
    orch, health, _ = build({"fake_a": Scripted("fake_a", clock)}, clock)
    r = run(orch.run(task("fake_a", A, B)))
    assert r.state is TaskState.COMPLETED and len(r.records) == 2
    rec = r.records[0]
    assert (rec.provider_id, rec.instrument_id, rec.timeframe) == ("fake_a", 1, QUOTES)
    assert rec.requested_at <= rec.started_at <= rec.completed_at
    assert rec.received_at == T0 and rec.event_time == T0 - timedelta(seconds=1)
    assert rec.data_quality is QualityStatus.VALID and rec.feed_type == "REALTIME"
    assert rec.error_code is None and rec.raw and rec.normalized is not None  # raw + normalized
    assert health.assess("fake_a")["status"] == HealthStatus.HEALTHY.value


def test_s02_multi_provider_concurrent_with_bounded_concurrency() -> None:
    clock = Clock(T0)
    a = Scripted("fake_a", clock, [0.05, 0.05])
    b = Scripted("fake_b", clock, [0.05, 0.05])
    c = Scripted("fake_c", clock, [0.05, 0.05])
    orch, _, _ = build({"fake_a": a, "fake_b": b, "fake_c": c}, clock, max_concurrency=2)

    async def go() -> list[TaskRun]:
        return await asyncio.gather(
            *(orch.run(task(p, A, B, tid=p)) for p in ("fake_a", "fake_b", "fake_c"))
        )

    runs = run(go())
    assert all(r.state is TaskState.COMPLETED for r in runs)
    assert sum(s.max_active for s in (a, b, c)) <= 3 and max(a.max_active, b.max_active) == 1


def test_s03_one_provider_fails_the_other_is_unaffected() -> None:
    clock = Clock(T0)
    bad = Scripted("fake_b", clock, [ProviderUnavailableError("fake_b", "down")] * 10)
    orch, health, _ = build({"fake_a": Scripted("fake_a", clock), "fake_b": bad}, clock)
    ra, rb = run(orch.run(task("fake_a"))), run(orch.run(task("fake_b", tid="t2")))
    assert ra.state is TaskState.COMPLETED and rb.state is TaskState.FAILED
    assert health.assess("fake_a")["status"] == "HEALTHY"
    b = health.assess("fake_b")
    assert b["status"] == "UNAVAILABLE" and Condition.CONNECTION_FAILED.value in b["conditions"]


# ---- 4, 5, 14: timeout, rate limit, retry limits, error classes --------------------------------


def test_s04_provider_timeout_is_transient_and_retried_then_fails() -> None:
    clock = Clock(T0)
    src = Scripted("fake_a", clock, ["hang", "hang", "hang"])
    orch, _, sleeps = build({"fake_a": src}, clock, fetch_timeout_s=0.02)
    r = run(orch.run(task()))
    assert r.state is TaskState.FAILED and src.calls == 3
    assert {x.error_code for x in r.records} == {"TRANSIENT:TimeoutError"}
    assert sleeps.delays == [1.0, 2.0]  # exponential backoff (jitter factor 1.0 here)


def test_s05_rate_limit_honours_retry_after_and_is_reported() -> None:
    clock = Clock(T0)
    src = Scripted("fake_a", clock, [RateLimitedError("fake_a", "slow down", retry_after=7.0)])
    orch, health, sleeps = build({"fake_a": src}, clock)
    r = run(orch.run(task()))
    assert r.state is TaskState.COMPLETED and sleeps.delays == [7.0]
    assert r.retries[0]["errors"] == ["RATE_LIMIT:RateLimitedError"]
    assert health.stats["fake_a"].rate_limited == 1


@pytest.mark.parametrize(("exc", "cls", "retry"), [
    (ProviderUnavailableError("x", "net"), ErrorClass.TRANSIENT, True),
    (TimeoutError(), ErrorClass.TRANSIENT, True),
    (RateLimitedError("x", "429"), ErrorClass.RATE_LIMIT, True),
    (QuotaExhaustedError("x", "quota"), ErrorClass.RATE_LIMIT, False),
    (PermissionDeniedError("x", "no entitlement"), ErrorClass.PERMISSION, False),
    (DataFormatError("x", "bad json"), ErrorClass.FORMAT, False),
    (AuthenticationError("x", "bad key"), ErrorClass.AUTH, False),
    (MissingCredentialsError("x", ["KEY"]), ErrorClass.AUTH, False),
    (NotSupportedError("x", "interval"), ErrorClass.PERMANENT, False),
    (SymbolNotFoundError("x", "nope"), ErrorClass.PERMANENT, False),
    (RuntimeError("bug"), ErrorClass.PERMANENT, False),
])  # fmt: skip
def test_error_classification(exc: BaseException, cls: ErrorClass, retry: bool) -> None:
    assert classify(exc) is cls and is_retryable(exc) is retry


@pytest.mark.parametrize("exc", [PermissionDeniedError("fake_a", "x"), AuthenticationError(
    "fake_a", "x"), DataFormatError("fake_a", "x"), NotSupportedError("fake_a", "x"),
    QuotaExhaustedError("fake_a", "x")])  # fmt: skip
def test_s14_permanent_errors_are_never_retried(exc: BaseException) -> None:
    clock = Clock(T0)
    src = Scripted("fake_a", clock, [exc] * 5)
    orch, _, sleeps = build({"fake_a": src}, clock)
    r = run(orch.run(task()))
    assert r.state is TaskState.FAILED and src.calls == 1 and sleeps.delays == []


def test_s14_retry_limit_is_bounded() -> None:
    clock = Clock(T0)
    src = Scripted("fake_a", clock, [ProviderUnavailableError("fake_a", "x")] * 50)
    orch, health, _ = build({"fake_a": src}, clock,
                            retry=RetryPolicy(max_attempts=4, jitter=False))  # fmt: skip
    r = run(orch.run(task()))
    assert src.calls == 4 and len(r.retries) == 3 and r.state is TaskState.FAILED
    assert health.stats["fake_a"].consecutive_failures == 4


def test_boundary_single_attempt_policy() -> None:
    clock = Clock(T0)
    src = Scripted("fake_a", clock, [ProviderUnavailableError("fake_a", "x")])
    orch, _, _ = build({"fake_a": src}, clock, retry=RetryPolicy(max_attempts=1))
    assert run(orch.run(task())).state is TaskState.FAILED and src.calls == 1


def test_retry_refetches_only_failed_instruments_and_never_duplicates() -> None:
    clock = Clock(T0)
    src = Scripted("fake_a", clock, [None, ProviderUnavailableError("fake_a", "x"), None, None])
    orch, _, _ = build({"fake_a": src}, clock)
    r = run(orch.run(task("fake_a", A, B, C)))
    assert r.state is TaskState.COMPLETED and src.calls == 4  # A, B(fail), C, B(retry)
    assert len(orch.valid) == 3 and sum(x.new_items for x in r.records) == 3
    assert r.retries[0]["instruments"] == [2]


# ---- 12, 13, 23, 24, 25: cancel, timeout, shutdown, partial, degradation -----------------------


def test_s12_task_cancel_marks_cancelled_and_keeps_records() -> None:
    clock = Clock(T0)
    orch, _, _ = build({"fake_a": Scripted("fake_a", clock, [None, "hang"])}, clock)

    async def go() -> TaskRun:
        r = orch.submit(task("fake_a", A, B))
        await asyncio.sleep(0.02)
        assert await orch.cancel(r.run_id) is True
        return r

    r = run(go())
    assert r.state is TaskState.CANCELLED and "CANCELLED_BY_REQUEST" in r.flags
    assert len(r.records) == 1 and r.records[0].ok  # what was fetched before the cancel stays


def test_s13_task_timeout_ends_the_run_with_a_flag() -> None:
    clock = Clock(T0)
    orch, _, _ = build({"fake_a": Scripted("fake_a", clock, [None, "hang"])}, clock,
                       task_timeout_s=0.05, fetch_timeout_s=10)  # fmt: skip
    r = run(orch.run(task("fake_a", A, B)))
    assert "TASK_TIMEOUT" in r.flags and r.state is TaskState.PARTIAL


def test_s23_graceful_shutdown_cancels_unfinished_runs() -> None:
    clock = Clock(T0)
    orch, _, _ = build({"fake_a": Scripted("fake_a", clock, ["hang"]),
                        "fake_b": Scripted("fake_b", clock, ["hang"])}, clock)  # fmt: skip

    async def go() -> tuple[int, list[TaskRun]]:
        runs = [orch.submit(task("fake_a")), orch.submit(task("fake_b", tid="t2"))]
        await asyncio.sleep(0.02)
        return await orch.shutdown(), runs

    n, runs = run(go())
    assert n == 2 and all(r.state is TaskState.CANCELLED for r in runs)
    assert orch.status()["active_runs"] == []


def test_s24_partial_success_when_an_instrument_is_missing() -> None:
    clock = Clock(T0)
    orch, health, _ = build({"fake_a": Scripted("fake_a", clock, missing=(2,))}, clock)
    r = run(orch.run(task("fake_a", A, B)))
    assert r.state is TaskState.PARTIAL
    miss = next(x for x in r.records if x.instrument_id == 2)
    assert miss.error_code == "FORMAT:NoDataReturned" and "NO_DATA_RETURNED" in miss.flags
    assert Condition.INCOMPLETE.value in health.assess("fake_a")["conditions"]


def test_s25_status_degrades_after_a_failure_and_recovers() -> None:
    clock = Clock(T0)
    src = Scripted("fake_a", clock, [None, ProviderUnavailableError("fake_a", "x")])
    orch, health, _ = build({"fake_a": src}, clock, retry=RetryPolicy(max_attempts=1))
    run(orch.run(task()))
    assert health.assess("fake_a")["status"] == "HEALTHY"
    run(orch.run(task(tid="t2")))
    assert health.assess("fake_a")["status"] == "DEGRADED"
    for i in range(3, 3 + 50):  # completeness window fully refreshed by successes
        run(orch.run(task(tid=f"t{i}")))
    assert health.assess("fake_a")["status"] == "HEALTHY"


# ---- 15-18: duplicates, timestamps, OHLC, frozen -------------------------------------------------


def test_s15_repeated_runs_never_store_a_duplicate_valid_record() -> None:
    clock = Clock(T0)
    orch, _, _ = build({"fake_a": Scripted("fake_a", clock)}, clock)
    run(orch.run(task()))
    second = run(orch.run(task()))  # same event time again
    assert len(orch.valid) == 1 and orch.duplicates == 1
    assert second.records[0].duplicate_items == 1 and second.records[0].new_items == 0


def test_s16_future_event_time_is_invalid_and_not_stored() -> None:
    clock = Clock(T0)
    orch, health, _ = build({"fake_a": Scripted("fake_a", clock, lag=timedelta(minutes=-10))},
                            clock)  # fmt: skip
    r = run(orch.run(task()))
    assert r.records[0].data_quality is QualityStatus.INVALID and orch.valid == {}
    assert r.state is TaskState.FAILED
    assert Condition.BAD_QUALITY.value in health.assess("fake_a")["conditions"]


def test_s16_bars_out_of_order_are_flagged_suspect() -> None:
    clock = Clock(T0 + timedelta(hours=1))
    p = ("10", "11", "9", "10")
    src = Scripted("fake_a", clock, bars=minute_bars([p, p, p], order=[0, 2, 1]))
    orch, _, _ = build({"fake_a": src}, clock)
    r = run(orch.run(task(timeframe="1m", window=(T0, T0 + timedelta(minutes=3)))))
    assert r.records[0].data_quality is QualityStatus.SUSPECT and r.records[0].new_items == 3


def test_s17_ohlc_anomaly_bar_is_invalid_and_not_stored() -> None:
    clock = Clock(T0 + timedelta(hours=1))
    good, bad = ("10", "11", "9", "10"), ("10", "9", "11", "10")  # high < low
    src = Scripted("fake_a", clock, bars=minute_bars([good, bad, good]))
    orch, _, _ = build({"fake_a": src}, clock)
    r = run(orch.run(task(timeframe="1m", window=(T0, T0 + timedelta(minutes=3)))))
    rec = r.records[0]
    assert rec.data_quality is QualityStatus.INVALID and rec.new_items == 2
    assert (("fake_a", 1, "1m", T0 + timedelta(minutes=1))) not in orch.valid


def test_s18_frozen_price_is_detected() -> None:
    clock = Clock(T0)
    orch, health, _ = build({"fake_a": Scripted("fake_a", clock)}, clock)
    for i in range(5):
        run(orch.run(task(tid=f"t{i}")))
        clock.advance(seconds=10)  # event time advances, price never changes
    a = health.assess("fake_a")
    assert Condition.FROZEN.value in a["conditions"] and a["status"] == "DEGRADED"


# ---- 19-22: feed / currency / adjustment / deviation -----------------------------------------


def test_s19_unknown_feed_is_kept_unknown_and_never_healthy() -> None:
    clock = Clock(T0)
    orch, health, _ = build({"fake_a": Scripted("fake_a", clock, feed=FeedType.UNKNOWN)}, clock)
    r = run(orch.run(task()))
    assert r.records[0].feed_type == "UNKNOWN"
    a = health.assess("fake_a")
    assert a["status"] == "DEGRADED" and Condition.FEED_UNKNOWN.value in a["conditions"]


def test_receipt_time_is_never_used_as_event_time() -> None:
    clock = Clock(T0)
    src = Scripted("fake_a", clock, basis=TimestampBasis.RECEIVED)
    orch, health, _ = build({"fake_a": src}, clock)
    rec = run(orch.run(task())).records[0]
    assert rec.event_time is None and "EVENT_TIME_UNKNOWN" in rec.flags
    assert rec.received_at == T0
    a = health.assess("fake_a")
    assert a["status"] == "DEGRADED" and Condition.EVENT_TIME_UNKNOWN.value in a["conditions"]


def _obs(src: Scripted) -> QuoteObservation:
    return run(src.get_quotes((A,))).observations[0]


@pytest.mark.parametrize(("kw", "reason"), [
    ({"feed": FeedType.DELAYED}, xc.Reason.FEED_MISMATCH),  # 19
    ({"currency": "HKD"}, xc.Reason.CURRENCY_MISMATCH),  # 20
])  # fmt: skip
def test_s19_s20_crosscheck_refuses_to_compare(kw: dict[str, Any], reason: xc.Reason) -> None:
    clock = Clock(T0)
    a, b = _obs(Scripted("fake_a", clock)), _obs(Scripted("fake_b", clock, price="120", **kw))
    f = xc.compare_quotes([a, b], T0)[0]
    assert (f.agreement, f.reason) == (xc.Agreement.NOT_COMPARABLE, reason)
    assert (f.value_a, f.value_b) == (Decimal("100"), Decimal("120"))  # each source kept


def test_s21_adjustment_mismatch_is_not_compared() -> None:
    clock = Clock(T0 + timedelta(hours=1))
    p = ("10", "11", "9", "10")
    req = BarsRequest(symbol=A, interval=Interval.M1, start=T0, end=T0 + timedelta(minutes=1))
    s1 = run(Scripted("fake_a", clock, bars=minute_bars([p])).get_historical_bars(req))
    s2 = replace(
        run(Scripted("fake_b", clock, bars=minute_bars([p])).get_historical_bars(req)),
        adjustment=PriceAdjustment.SPLIT_DIVIDEND,
    )
    assert {f.reason for f in xc.compare_bars([s1, s2], T0)} == {xc.Reason.ADJUSTMENT_MISMATCH}


def test_s22_price_deviation_is_a_warning_and_never_resolved_silently() -> None:
    clock = Clock(T0)
    a, b = _obs(Scripted("fake_a", clock)), _obs(Scripted("fake_b", clock, price="110"))
    f = xc.compare_quotes([a, b], T0)[0]
    assert f.agreement is xc.Agreement.DIVERGE and f.to_issue().severity.value == "WARNING"
    assert (f.value_a, f.value_b) == (Decimal("100"), Decimal("110"))


# ---- 6-9 (stream) via the health book; full stream tests are in test_stream.py ----------------


def test_s06_s07_disconnect_and_reconnect_are_counted() -> None:
    clock = Clock(T0)
    orch, health, _ = build({"fake_a": Scripted("fake_a", clock)}, clock)
    run(orch.run(task()))
    health.connection("fake_a", True)
    health.connection("fake_a", False)
    a = health.assess("fake_a")
    assert a["status"] == "DEGRADED" and Condition.CONNECTION_FAILED.value in a["conditions"]
    health.connection("fake_a", True)
    m = health.assess("fake_a")["metrics"]
    assert (m["disconnects"], m["reconnects"]) == (1, 1)
    assert health.assess("fake_a")["status"] == "HEALTHY"


# ---- 10, 11: worker heartbeat / watchdog -------------------------------------------------------


def test_s10_s11_heartbeat_loss_restarts_a_bounded_number_of_times() -> None:
    clock = Clock(T0)
    restarted: list[str] = []

    async def restart(name: str) -> None:
        restarted.append(name)

    wd = Watchdog(ProviderHealthBook(clock=clock), clock=clock, max_restarts=2,
                  heartbeat_timeout=timedelta(seconds=30), restart_worker=restart)  # fmt: skip
    wd.register_worker("consumer:fake_a")

    async def go() -> list[list[AlertKind]]:
        out = []
        for _ in range(4):
            clock.advance(seconds=31)  # the worker never beats again
            out.append([a.kind for a in await wd.check()])
        return out

    kinds = run(go())
    assert kinds[0] == [AlertKind.WORKER_HEARTBEAT_LOST, AlertKind.RESTARTED]
    assert kinds[1] == [AlertKind.WORKER_HEARTBEAT_LOST, AlertKind.RESTARTED]
    assert kinds[2] == [AlertKind.WORKER_HEARTBEAT_LOST, AlertKind.RESTART_LIMIT_REACHED]
    assert kinds[3] == []  # no alert storm, no restart loop
    assert restarted == ["consumer:fake_a"] * 2


def test_watchdog_alerts_once_per_episode_and_clears() -> None:
    clock = Clock(T0)
    health = ProviderHealthBook(clock=clock)
    orch, _, _ = build({"fake_a": Scripted("fake_a", clock, [ProviderUnavailableError(
        "fake_a", "x")] * 9)}, clock, retry=RetryPolicy(max_attempts=3))  # fmt: skip
    orch.observers = [health.observe]
    wd = Watchdog(health, clock=clock, max_consecutive_failures=3)
    run(orch.run(task()))
    first = run(wd.check())
    assert {a.kind for a in first} == {AlertKind.CONSECUTIVE_FAILURES, AlertKind.NO_NEW_DATA}
    assert run(wd.check()) == []  # same episode: not raised again
    orch.sources["fake_a"] = Scripted("fake_a", clock)
    run(orch.run(task(tid="t2")))
    assert run(wd.check()) == [] and wd.status()["open_alerts"] == []


def test_watchdog_no_new_data_and_task_timeout_cancel_once() -> None:
    clock = Clock(T0)
    orch, health, _ = build({"fake_a": Scripted("fake_a", clock, [None, "hang"])}, clock)
    cancelled: list[str] = []

    async def cancel(run_id: str) -> bool:
        cancelled.append(run_id)
        return await orch.cancel(run_id)

    wd = Watchdog(health, clock=clock, task_timeout=timedelta(seconds=60),
                  no_data_after=timedelta(minutes=5), cancel_run=cancel)  # fmt: skip

    async def go() -> list[AlertKind]:
        await orch.run(task())
        r = orch.submit(task(tid="t2"))
        await asyncio.sleep(0.02)
        clock.advance(minutes=6)
        kinds = [a.kind for a in await wd.check(runs=[r])]
        kinds += [a.kind for a in await wd.check(runs=[r])]
        assert r.state is TaskState.CANCELLED
        return kinds

    kinds = run(go())
    assert AlertKind.TASK_TIMEOUT in kinds and AlertKind.NO_NEW_DATA in kinds
    assert kinds.count(AlertKind.TASK_TIMEOUT) == 1 and len(cancelled) == 1


def test_ok_response_without_data_is_not_healthy() -> None:
    """HTTP 200 alone never means HEALTHY: a call that returns nothing usable."""
    clock = Clock(T0)
    orch, health, _ = build({"fake_a": Scripted("fake_a", clock, missing=(1,))}, clock)
    run(orch.run(task()))
    a = health.assess("fake_a")
    assert a["status"] != "HEALTHY" and Condition.NO_DATA_RETURNED.value in a["conditions"]


def test_unauthorized_is_unavailable_and_distinct() -> None:
    clock = Clock(T0)
    orch, health, _ = build({"fake_a": Scripted("fake_a", clock, [PermissionDeniedError(
        "fake_a", "no US real-time entitlement")])}, clock)  # fmt: skip
    run(orch.run(task()))
    a = health.assess("fake_a")
    assert a["status"] == "UNAVAILABLE" and Condition.UNAUTHORIZED.value in a["conditions"]
    assert not {Condition.CONNECTION_FAILED.value, Condition.RATE_LIMITED.value} & set(
        a["conditions"]
    )


def test_never_fetched_is_unknown() -> None:
    clock = Clock(T0)
    assert ProviderHealthBook(clock=clock).assess("x")["status"] == "UNKNOWN"
    assert ProviderHealthBook(clock=clock).report([])["conditions"] == ["NO_SOURCE"]


# ---- state machine, duplicates, scheduler reuse, durability ------------------------------------


def test_task_state_machine() -> None:
    r = TaskRun("x#1", task(), T0)
    with pytest.raises(InvalidTaskTransition):
        r.transition(TaskState.COMPLETED, T0)  # PENDING cannot complete without running
    r.transition(TaskState.RUNNING, T0)
    r.transition(TaskState.PARTIAL, T0)
    for s in TaskState:
        with pytest.raises(InvalidTaskTransition):
            r.transition(s, T0)  # terminal
    assert TASK_TRANSITIONS[TaskState.PENDING] == {TaskState.RUNNING, TaskState.CANCELLED}


def test_task_validation_boundaries() -> None:
    with pytest.raises(ValueError):
        IngestionTask("t", "fake_a", ())
    with pytest.raises(ValueError):
        IngestionTask("t", "fake_a", (A,), timeframe="1m")  # bars need a window
    with pytest.raises(ValueError):
        IngestionTask("t", "fake_a", (A,), timeframe="7m", window=(T0, T0 + timedelta(1)))
    with pytest.raises(ValueError):
        IngestionOrchestrator({}, max_concurrency=0)


def test_the_same_task_never_runs_twice_concurrently() -> None:
    clock = Clock(T0)
    orch, _, _ = build({"fake_a": Scripted("fake_a", clock, [0.05])}, clock)

    async def go() -> None:
        first = orch.submit(task())
        with pytest.raises(DuplicateRunError):
            orch.submit(task())
        await orch.wait(first.run_id)
        assert (await orch.run(task())).state is TaskState.COMPLETED  # fine once finished

    run(go())


def test_unknown_provider_is_refused() -> None:
    clock = Clock(T0)
    orch, _, _ = build({}, clock)
    with pytest.raises(KeyError):
        run(orch.run(task("nope")))


def test_periodic_runs_use_the_existing_job_scheduler_with_pause() -> None:
    clock = Clock(T0)
    src = Scripted("fake_a", clock)
    orch, _, _ = build({"fake_a": src}, clock)

    async def go() -> int:
        sched = JobScheduler(max_concurrency=2, tick_s=0.005)
        orch.schedule(sched, task(), interval_s=0.02)
        sched.start()
        await asyncio.sleep(0.1)
        sched.pause(provider="fake_a")
        n = src.calls
        await asyncio.sleep(0.08)
        paused_calls = src.calls - n
        await sched.stop()
        return paused_calls

    assert run(go()) <= 1 and src.calls >= 2  # at most one in-flight run after pause


def test_status_declares_in_memory_non_recoverable_state() -> None:
    clock = Clock(T0)
    a, b = build({}, clock)[0], build({}, clock)[0]
    st = a.status()
    assert st["durability"] == DURABILITY == "IN_MEMORY_NOT_RECOVERABLE"
    assert "not recoverable" in st["note"] and a.boot_id != b.boot_id


# ---- WP3D-6: monitoring service (Phase 9 layer) ----------------------------------------------


def test_monitoring_service_without_source_is_insufficient_data() -> None:
    res = IngestionMonitoringService(None, lambda: T0).ingestion()
    assert res.status is ContractStatus.INSUFFICIENT_DATA
    assert res.flags == ("NO_DATA_SOURCE_CONFIGURED",) and res.value is not None
    assert res.value["providers"] == [] and res.value["conditions"] == ["NO_SOURCE"]


def test_monitoring_service_with_fake_providers_is_labelled_and_unverified() -> None:
    clock = Clock(T0)
    rl = Scripted("fake_b", clock, [RateLimitedError("fake_b", "429")] * 9)
    orch, health, _ = build({"fake_a": Scripted("fake_a", clock, feed=FeedType.DELAYED,
                                                lag=timedelta(minutes=15)), "fake_b": rl},
                            clock)  # fmt: skip
    run(orch.run(task()))
    run(orch.run(task("fake_b", tid="t2")))
    mon = IngestionMonitor(orch, health, Watchdog(health, clock=clock), synthetic=True,
                           clock=clock)  # fmt: skip
    res = IngestionMonitoringService(mon, clock).ingestion()
    assert res.trust is Trust.UNVERIFIED and res.flags[0] == "FAKE_PROVIDER_TEST_FEED"
    assert "fake_a:DELAYED" in res.flags and "fake_b:RATE_LIMITED" in res.flags
    rows = {r["provider"]: r for r in res.value["providers"]}  # type: ignore[index]
    for field in (
        "status",
        "feed_type",
        "last_success",
        "last_event_time",
        "data_latency_s",
        "consecutive_failures",
        "last_error",
        "task_state",
        "data_quality",
    ):
        assert field in rows["fake_a"]
    assert rows["fake_a"]["feed_type"] == "DELAYED" and rows["fake_a"]["data_latency_s"] == 900
    assert rows["fake_b"]["task_state"] == "FAILED"
    assert res.value["durability"] == DURABILITY  # type: ignore[index]


def test_authorization_lost_after_success_is_unavailable() -> None:
    """Review 2026-12-12 (surviving mutant): a permission error makes the provider UNAVAILABLE
    at once, even after earlier successes and below the failure threshold."""
    clock = Clock(T0)
    src = Scripted("fake_a", clock, [None, PermissionDeniedError("fake_a", "entitlement revoked")])
    orch, health, _ = build({"fake_a": src}, clock)
    run(orch.run(task()))
    run(orch.run(task(tid="t2")))
    a = health.assess("fake_a")
    assert a["status"] == "UNAVAILABLE" and Condition.UNAUTHORIZED.value in a["conditions"]
    assert a["metrics"]["consecutive_failures"] == 1


def test_latest_undated_quote_after_suspect_data_is_not_healthy() -> None:
    """Review 2026-12-12: an older dated (SUSPECT) quote must not hide that the latest VALID
    quote has no vendor event time."""
    clock = Clock(T0)
    a = Scripted("fake_a", clock, lag=timedelta(minutes=17))  # looks delayed -> SUSPECT
    orch, health, _ = build({"fake_a": a}, clock)
    run(orch.run(task()))
    orch.sources["fake_a"] = Scripted("fake_a", clock, basis=TimestampBasis.RECEIVED)
    rec = run(orch.run(task(tid="t2"))).records[0]
    assert rec.data_quality is QualityStatus.VALID and rec.event_time is None
    res = health.assess("fake_a")
    assert res["status"] == "DEGRADED"
    assert Condition.EVENT_TIME_UNKNOWN.value in res["conditions"]


def test_monitoring_source_without_providers_is_insufficient_data() -> None:
    clock = Clock(T0)
    orch, health, _ = build({}, clock)
    res = IngestionMonitoringService(IngestionMonitor(orch, health, clock=clock), clock).ingestion()
    assert res.status is ContractStatus.INSUFFICIENT_DATA
    assert "NO_DATA_SOURCE_CONFIGURED" in res.flags
