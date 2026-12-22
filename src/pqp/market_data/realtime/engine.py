"""Continuous ingestion engine (Phase 3D-1 / 3D-5).

One `ProviderRunner` per provider, each with its own bounded queue, single consumer,
scheduled jobs (snapshot polling, bar backfill, recovery probe) and optional stream
supervisor. Runners share one JobScheduler (bounded concurrency) and one MetricsRegistry,
and live in ONE event loop: the engine refuses to be driven from another loop, matching
the rule that rate limiters are bound to the loop that first uses them (P2 I-11).

Lifecycle per provider (illegal transitions raise InvalidTransition):
    STOPPED -> STARTING -> RUNNING <-> PAUSED
                             |  ^
                             v  |  (success)
                          DEGRADED ---> FAILED --(probe ok)--> STARTING -> RUNNING
    any active state -> STOPPING -> STOPPED

Failure isolation: a provider's errors only change ITS state; after `degrade_after`
consecutive failures it is DEGRADED (still polling), after `fail_after` FAILED (polling and
backfill paused, only a cheap recovery probe runs every `probe_interval_s`). On recovery the
outage window is handed to the backfill hook (fake providers only in Phase 3D), events are
flagged AFTER_RECOVERY and re-checked (time, duplicates, order, staleness) like any other.

Data rules carried over from Phase 3C: sources are never mixed; quality is judged per event
(broker-quality-v1); an older quote never replaces a newer one in the latest-value book; a
quote without a vendor event time keeps latency UNKNOWN (never zero).
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol

from pqp.core.enums import AssetType, QualityStatus
from pqp.core.errors import PQPError
from pqp.core.models import Quote
from pqp.market_data.brokers import crosscheck
from pqp.market_data.brokers.quality import Freshness, assess_latency, check_quote
from pqp.market_data.providers.base import (
    BarsRequest,
    Entitlement,
    FeedType,
    MarketDataSource,
    QuoteObservation,
    SymbolRef,
    TimestampBasis,
)
from pqp.market_data.quality.base import QualityIssue, status_for
from pqp.market_data.realtime.events import EventBus, MarketEvent, Topic
from pqp.market_data.realtime.metrics import MetricsRegistry
from pqp.market_data.realtime.queue import EventType, IngestEvent, ProviderEventQueue
from pqp.market_data.realtime.scheduler import Job, JobScheduler
from pqp.market_data.realtime.stream import StreamClient, StreamPolicy, StreamSupervisor


class IngestionState(StrEnum):
    STOPPED = "STOPPED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"
    STOPPING = "STOPPING"


S = IngestionState
TRANSITIONS: dict[IngestionState, frozenset[IngestionState]] = {
    S.STOPPED: frozenset({S.STARTING}),
    S.STARTING: frozenset({S.RUNNING, S.FAILED, S.STOPPING}),
    S.RUNNING: frozenset({S.PAUSED, S.DEGRADED, S.FAILED, S.STOPPING}),
    S.PAUSED: frozenset({S.RUNNING, S.STOPPING}),
    S.DEGRADED: frozenset({S.RUNNING, S.FAILED, S.PAUSED, S.STOPPING}),
    S.FAILED: frozenset({S.STARTING, S.STOPPING}),
    S.STOPPING: frozenset({S.STOPPED}),
}


class RunnerObserver(Protocol):
    """Phase 3D-R1: what a runner reports (implemented by realtime.health.ProviderHealthBook)."""

    def observe_quote(self, provider: str, obs: QuoteObservation, now: datetime) -> None: ...
    def observe_failure(self, provider: str, exc: BaseException, now: datetime) -> None: ...
    def publish_health(self, event: Any) -> bool: ...


class InvalidTransition(RuntimeError):
    pass


class EngineLoopError(RuntimeError):
    """The engine was driven from a second event loop (its limiters are loop-bound)."""


@dataclass(frozen=True, slots=True)
class LifecycleEvent:
    provider: str
    at: datetime
    from_state: IngestionState
    to_state: IngestionState
    reason: str


@dataclass(frozen=True)
class ProviderIngestConfig:
    provider: str
    source: MarketDataSource
    symbols: tuple[SymbolRef, ...] = ()
    snapshot_interval_s: float = 5.0
    batch_size: int = 50
    queue_capacity: int = 1000
    put_timeout_s: float = 1.0
    bar_requests: Callable[[datetime], Sequence[BarsRequest]] | None = None
    backfill_interval_s: float = 300.0
    priority: int = 100
    job_timeout_s: float = 30.0
    degrade_after: int = 3
    fail_after: int = 6
    probe_interval_s: float = 30.0
    stream: StreamClient | None = None
    stream_policy: StreamPolicy = field(default_factory=StreamPolicy)
    asset_type: AssetType = AssetType.STOCK
    stream_feed: FeedType = FeedType.UNKNOWN  # streams carry no feed flag: never assumed RT

    def __post_init__(self) -> None:
        if self.batch_size < 1 or self.queue_capacity < 1:
            raise ValueError("batch_size and queue_capacity must be >= 1")
        if not 0 < self.degrade_after <= self.fail_after:
            raise ValueError("need 0 < degrade_after <= fail_after")


@dataclass(frozen=True, slots=True)
class LatestQuote:
    event_time: datetime | None
    received_at: datetime
    observation: QuoteObservation
    quality: QualityStatus
    flags: tuple[str, ...]


class ProviderRunner:
    def __init__(
        self,
        config: ProviderIngestConfig,
        scheduler: JobScheduler,
        metrics: MetricsRegistry,
        clock: Callable[[], datetime],
        monotonic: Callable[[], float],
        on_backfill: BackfillHook | None,
        bus: EventBus | None = None,
        observer: RunnerObserver | None = None,
        heartbeat: Callable[[str], None] | None = None,
    ) -> None:
        self.bus = bus
        self.observer, self._heartbeat = observer, heartbeat
        self.config = config
        self.code = config.provider
        self.scheduler = scheduler
        self.metrics = metrics
        self.clock = clock
        self.state = IngestionState.STOPPED
        self.lifecycle: list[LifecycleEvent] = []
        self.queue = ProviderEventQueue(
            self.code,
            config.queue_capacity,
            put_timeout_s=config.put_timeout_s,
            monotonic=monotonic,
        )
        metrics.register_queue(self.code, self.queue)
        metrics.state(self.code, self.state.value)
        self.latest: dict[tuple[str, int | None], LatestQuote] = {}
        self.issues: deque[QualityIssue] = deque(maxlen=10_000)
        self.bars: deque[IngestEvent] = deque(maxlen=10_000)  # backfilled bars (in memory)
        self.stream: StreamSupervisor | None = None
        self._recovering_until: datetime | None = None
        self._outage_start: datetime | None = None
        self._on_backfill = on_backfill
        self._jobs: list[str] = []

    # ---- lifecycle ----------------------------------------------------------------------------

    def transition(self, to: IngestionState, reason: str) -> None:
        if to not in TRANSITIONS[self.state]:
            raise InvalidTransition(f"{self.code}: {self.state.value} -> {to.value} not allowed")
        self.lifecycle.append(LifecycleEvent(self.code, self.clock(), self.state, to, reason))
        self.state = to
        self.metrics.state(self.code, to.value)

    async def start(self) -> None:
        self.transition(S.STARTING, "start requested")
        try:
            self.queue.start_consumer(self._handle)
            self._schedule_jobs()
            if self.config.stream is not None:
                self.stream = StreamSupervisor(
                    self.code, self.config.stream, self._on_stream_quote, self.metrics,
                    self.config.stream_policy, on_recovered=self._backfill_window,
                    clock=self.clock, health=self.observer)  # fmt: skip
                await self.stream.subscribe(self.config.symbols)
                self.stream.start()
        except Exception as exc:
            self.transition(S.FAILED, f"start failed: {type(exc).__name__}")
            raise
        self.transition(S.RUNNING, "started")

    def _schedule_jobs(self) -> None:
        c = self.config
        if c.symbols:
            self._add(Job(f"{self.code}:snapshot", self.code, self._snapshot_job,
                          c.snapshot_interval_s, c.priority, c.job_timeout_s,
                          on_error=self._job_failed, on_success=self._job_ok))  # fmt: skip
        if c.bar_requests is not None:
            self._add(Job(f"{self.code}:backfill", self.code, self._backfill_job,
                          c.backfill_interval_s, c.priority + 10, c.job_timeout_s,
                          on_error=self._job_failed, on_success=self._job_ok))  # fmt: skip
        probe = Job(f"{self.code}:probe", self.code, self._probe_job, c.probe_interval_s,
                    c.priority - 10, c.job_timeout_s, paused=True,
                    on_error=lambda e: None, on_success=lambda: None)  # fmt: skip
        self._add(probe, run_now=False)

    def _add(self, job: Job, run_now: bool = True) -> None:
        self.scheduler.add(job, run_now=run_now)
        self._jobs.append(job.name)

    def pause(self) -> None:
        self.transition(S.PAUSED, "pause requested")
        for name in self._jobs:
            self.scheduler.pause(name=name)

    def resume(self) -> None:
        self.transition(S.RUNNING, "resume requested")
        for name in self._jobs:
            if not name.endswith(":probe"):
                self.scheduler.resume(name=name)

    async def stop(self, drain_timeout_s: float) -> int:
        self.transition(S.STOPPING, "stop requested")
        for name in list(self._jobs):
            await self.scheduler.cancel(name)
        self._jobs.clear()
        if self.stream is not None:
            await self.stream.stop()
        left = await self.queue.drain(drain_timeout_s)
        self.transition(S.STOPPED, f"stopped; {left} unconsumed events recorded")
        return left

    # ---- failure isolation / recovery -------------------------------------------------------

    @property
    def worker_name(self) -> str:
        return f"runner:{self.code}"

    def beat(self) -> None:
        if self._heartbeat is not None:
            self._heartbeat(self.worker_name)

    def _job_ok(self) -> None:
        self.beat()
        self.metrics.success(self.code, self.clock())
        if self.state is S.DEGRADED:
            self.transition(S.RUNNING, "successful call after degradation")

    def _job_failed(self, exc: BaseException) -> None:
        now = self.clock()
        self.beat()
        if self.observer is not None:
            self.observer.observe_failure(self.code, exc, now)
        self.metrics.failure(self.code, now, f"{type(exc).__name__}: {exc}")
        failures = self.metrics.provider(self.code).consecutive_failures
        if self.state is S.RUNNING and failures >= self.config.degrade_after:
            self.transition(S.DEGRADED, f"{failures} consecutive failures")
        if self.state is S.DEGRADED and failures >= self.config.fail_after:
            self.transition(S.FAILED, f"{failures} consecutive failures: isolated")
            self._outage_start = self._outage_start or now
            for name in self._jobs:
                if name.endswith(":probe"):
                    self.scheduler.resume(name=name, run_now=False)
                else:
                    self.scheduler.pause(name=name)

    async def _probe_job(self) -> None:
        """Cheap health probe while FAILED: one quote of the first symbol."""
        if self.state is not S.FAILED or not self.config.symbols:
            return
        self.metrics.attempt(self.code)
        try:
            await self.config.source.get_quotes(self.config.symbols[:1])
        except (PQPError, ValueError) as exc:
            self.metrics.failure(self.code, self.clock(), f"probe: {type(exc).__name__}")
            return
        await self._recover()

    async def _recover(self) -> None:
        now = self.clock()
        self.transition(S.STARTING, "recovery probe succeeded")
        self.metrics.success(self.code, now)
        self.metrics.recovered(self.code, now)
        self._recovering_until = now + timedelta(seconds=self.config.snapshot_interval_s * 3)
        for name in self._jobs:
            if name.endswith(":probe"):
                self.scheduler.pause(name=name)
            else:
                self.scheduler.resume(name=name)
        start = self._outage_start or now
        self._outage_start = None
        self.transition(S.RUNNING, "recovered")
        await self._backfill_window(start, now)

    async def _backfill_window(self, start: datetime, end: datetime) -> None:
        """Gap backfill after an outage (stream or polling). Phase 3D: fake providers only."""
        await self._queue_status(EventType.RECOVERY, {"outage_start": start.isoformat(),
                                                      "outage_end": end.isoformat()})  # fmt: skip
        if self._on_backfill is not None:
            await self._on_backfill(self, start, end)

    # ---- jobs ---------------------------------------------------------------------------------

    async def _snapshot_job(self) -> None:
        if self.state not in (S.RUNNING, S.DEGRADED):
            return
        symbols = self.config.symbols
        for i in range(0, len(symbols), self.config.batch_size):
            self.metrics.attempt(self.code)
            batch = await self.config.source.get_quotes(symbols[i : i + self.config.batch_size])
            if batch.unavailable:
                self.metrics.count(self.code, "missing", len(batch.unavailable))
            raw = batch.raw[0].payload_json if batch.raw else None
            for obs in batch.observations:
                self.queue.offer(self._quote_event(obs, EventType.QUOTE_SNAPSHOT, raw))

    async def _backfill_job(self) -> None:
        if self.state not in (S.RUNNING, S.DEGRADED) or self.config.bar_requests is None:
            return
        for request in self.config.bar_requests(self.clock()):
            self.metrics.attempt(self.code)
            series = await self.config.source.get_historical_bars(request)
            for bar in series.bars:
                await self.queue.put(IngestEvent(
                    self.code, series.vendor_symbol, series.instrument_id, EventType.BAR,
                    bar.bar_start_ts, bar.received_at, {"bar_time_rule": series.bar_time_rule},
                    bar, series.timestamp_basis.value, series.feed.value))  # fmt: skip

    def _quote_event(self, obs: QuoteObservation, kind: EventType, raw: Any) -> IngestEvent:
        known = obs.timestamp_basis is not TimestampBasis.RECEIVED
        flags = ("AFTER_RECOVERY",) if self._recovering() else ()
        return IngestEvent(self.code, obs.vendor_symbol, obs.quote.instrument_id, kind,
                           obs.quote.source_ts if known else None, obs.quote.received_at,
                           raw if raw is not None else dict(obs.vendor_fields), obs,
                           obs.timestamp_basis.value, obs.feed.value, flags=flags)  # fmt: skip

    def _recovering(self) -> bool:
        return self._recovering_until is not None and self.clock() <= self._recovering_until

    async def _on_stream_quote(self, quote: Quote) -> None:
        refs = [r for r in self.config.symbols if r.instrument_id == quote.instrument_id]
        symbol = refs[0].vendor_symbol if refs else str(quote.instrument_id)
        obs = QuoteObservation(quote, symbol, None, None, self.config.stream_feed,
                               Entitlement.UNKNOWN, TimestampBasis.VENDOR_AWARE,
                               {"stream": True})  # fmt: skip
        self.queue.offer(self._quote_event(obs, EventType.QUOTE_STREAM, {"stream": True}))

    async def _queue_status(self, kind: EventType, payload: dict[str, Any]) -> None:
        now = self.clock()
        await self.queue.put(IngestEvent(self.code, "*", None, kind, now, now, payload, payload))

    # ---- consumer: quality + latest book ----------------------------------------------------

    async def _handle(self, event: IngestEvent) -> None:
        if event.event_type in (EventType.BAR,):
            self.bars.append(event)
            return
        if event.event_type not in (EventType.QUOTE_SNAPSHOT, EventType.QUOTE_STREAM):
            return
        obs: QuoteObservation = event.normalized
        now = self.clock()
        self.metrics.event(self.code, obs.latency)  # None stays "unknown", never zero
        issues = check_quote(obs, now, self.config.asset_type)
        flags = list(event.flags)
        freshness = assess_latency(obs, self.config.asset_type).freshness
        if freshness in (Freshness.STALE, Freshness.LOOKS_DELAYED):
            flags.append("STALE")
            self.metrics.count(self.code, "stale")
        if "OUT_OF_ORDER" in flags:
            self.metrics.count(self.code, "out_of_order")
        if "DUPLICATE" in flags:
            self.metrics.count(self.code, "duplicates")
        price_issues = [i for i in issues if i.check_type.value == "PRICE_ANOMALY"]
        if price_issues:
            self.metrics.count(self.code, "price_anomalies", len(price_issues))
        self.issues.extend(issues)
        quality = status_for(issues)
        if "STALE" in flags or "OUT_OF_ORDER" in flags:
            quality = max(quality, QualityStatus.SUSPECT, key=_severity)
        self._update_latest(event, obs, quality, tuple(flags))
        self.beat()
        if self.observer is not None:
            self.observer.observe_quote(self.code, obs, now)
        if self.bus is not None:
            await self.bus.publish(MarketEvent(topic=Topic.QUOTE, published_at=now,
                                               payload=obs.quote))  # fmt: skip

    def _update_latest(self, event: IngestEvent, obs: QuoteObservation, quality: QualityStatus,
                       flags: tuple[str, ...]) -> None:  # fmt: skip
        """Never let an older (or time-unknown) quote replace a newer known one."""
        key = (event.symbol, event.instrument_id)
        current = self.latest.get(key)
        last = current.event_time if current is not None else None
        if last is not None and (event.event_time is None or event.event_time < last):
            return  # older / undated: recorded via metrics + issues, not "latest"
        self.latest[key] = LatestQuote(event.event_time, event.received_at, obs, quality, flags)


def _severity(status: QualityStatus) -> int:
    return [QualityStatus.UNCHECKED, QualityStatus.VALID, QualityStatus.SUSPECT,
            QualityStatus.INVALID].index(status)  # fmt: skip


BackfillHook = Callable[[ProviderRunner, datetime, datetime], Awaitable[None]]


class IngestionEngine:
    def __init__(self, *, max_concurrency: int = 4, tick_s: float = 0.01,
                 clock: Callable[[], datetime] | None = None,
                 monotonic: Callable[[], float] = time.monotonic,
                 on_backfill: BackfillHook | None = None,
                 crosscheck_interval_s: float | None = None,
                 bus: EventBus | None = None, observer: RunnerObserver | None = None,
                 heartbeat: Callable[[str], None] | None = None) -> None:  # fmt: skip
        self.bus = bus
        self.observer, self.heartbeat = observer, heartbeat
        self.stopping = False  # set by stop(): no restart may start a runner afterwards
        self.clock = clock or (lambda: datetime.now(UTC))
        self.monotonic = monotonic
        self.metrics = MetricsRegistry(monotonic)
        self.scheduler = JobScheduler(max_concurrency, tick_s, monotonic)
        self.runners: dict[str, ProviderRunner] = {}
        self._on_backfill = on_backfill
        self._crosscheck_interval = crosscheck_interval_s
        self._loop: asyncio.AbstractEventLoop | None = None
        self.crosscheck_findings: deque[crosscheck.Finding] = deque(maxlen=10_000)

    def _bind(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
        elif loop is not self._loop:
            raise EngineLoopError("IngestionEngine is bound to another event loop; build a new "
                                  "engine (and its limiters) per loop")  # fmt: skip

    def add_provider(self, config: ProviderIngestConfig) -> ProviderRunner:
        if config.provider in self.runners:
            raise ValueError(f"{config.provider} already added")
        runner = self._new_runner(config)
        self.runners[config.provider] = runner
        return runner

    def _new_runner(self, config: ProviderIngestConfig) -> ProviderRunner:
        return ProviderRunner(config, self.scheduler, self.metrics, self.clock, self.monotonic,
                              self._on_backfill, self.bus, self.observer,
                              self.heartbeat)  # fmt: skip

    def replace_runner(self, provider: str) -> ProviderRunner:
        """A fresh runner (same config) for a STOPPED one - used by RunnerSupervisor only."""
        old = self.runners[provider]
        if old.state is not S.STOPPED:
            raise InvalidTransition(f"{provider}: replace needs a STOPPED runner, is {old.state}")
        runner = self._new_runner(old.config)
        self.runners[provider] = runner
        return runner

    def _targets(self, provider: str | None) -> list[ProviderRunner]:
        if provider is None:
            return list(self.runners.values())
        if provider not in self.runners:
            raise KeyError(provider)
        return [self.runners[provider]]

    async def start(self, provider: str | None = None) -> dict[str, str]:
        """Start one or all providers; a provider failing to start does not stop others."""
        self._bind()
        if not self.scheduler.running:
            self.scheduler.start()
            if self._crosscheck_interval:
                self.scheduler.add(Job("engine:crosscheck", "engine", self._crosscheck_job,
                                       self._crosscheck_interval, 200))  # fmt: skip
        outcome: dict[str, str] = {}
        for runner in self._targets(provider):
            try:
                await runner.start()
                outcome[runner.code] = runner.state.value
            except Exception as exc:
                outcome[runner.code] = f"FAILED: {type(exc).__name__}"
        return outcome

    def pause(self, provider: str) -> None:
        self._bind()
        self.runners[provider].pause()

    def resume(self, provider: str) -> None:
        self._bind()
        self.runners[provider].resume()

    async def stop(
        self, provider: str | None = None, drain_timeout_s: float = 1.0
    ) -> dict[str, int]:
        self._bind()
        if provider is None:
            self.stopping = True
        left: dict[str, int] = {}
        for runner in self._targets(provider):
            if runner.state is not S.STOPPED:
                left[runner.code] = await runner.stop(drain_timeout_s)
        if all(r.state is S.STOPPED for r in self.runners.values()):
            await self.scheduler.stop()
        return left

    async def _crosscheck_job(self) -> None:
        """Compare the latest quotes of instruments seen by 2+ providers (no network)."""
        observations = [lq.observation for r in self.runners.values()
                        for lq in r.latest.values() if lq.event_time is not None]  # fmt: skip
        findings = crosscheck.compare_quotes(observations, self.clock())
        for f in findings:
            for code in f.pair:
                if code in self.runners:
                    if f.agreement is crosscheck.Agreement.NOT_COMPARABLE:
                        self.metrics.count(code, "not_comparable")
                    elif f.agreement is crosscheck.Agreement.DIVERGE:
                        self.metrics.count(code, "diverging")
        self.crosscheck_findings.extend(findings)

    def snapshot(self) -> dict[str, Any]:
        return self.metrics.snapshot(self.clock())

    def health_report(self) -> dict[str, Any]:
        report = self.metrics.health_report(self.clock())
        for code, runner in self.runners.items():
            if code in report["providers"]:
                report["providers"][code]["lifecycle"] = [
                    {"at": e.at.isoformat(), "from": e.from_state.value, "to": e.to_state.value,
                     "reason": e.reason} for e in runner.lifecycle[-10:]]  # fmt: skip
                report["providers"][code]["stream"] = (runner.stream.state.value
                                                       if runner.stream else None)  # fmt: skip
        return report


__all__ = ["TRANSITIONS", "EngineLoopError", "IngestionEngine", "IngestionState",
           "InvalidTransition", "ProviderIngestConfig", "ProviderRunner",
           "RunnerObserver"]  # fmt: skip
