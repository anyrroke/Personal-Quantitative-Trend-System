"""Ingestion tasks and per-fetch records (Phase 3D WP3D-1 / WP3D-2 / WP3D-5, NON-PERSISTENT).

A task names ONE provider, a set of instruments and one timeframe (quotes or one bar interval).
Running it produces one `TaskRun` (PENDING -> RUNNING -> COMPLETED / PARTIAL / FAILED /
CANCELLED) and one `FetchRecord` per instrument and attempt. Rules:

* Sources are never mixed and never chosen here: the task names its provider explicitly.
* The receipt time is never used as the event time: a quote without a vendor event time has
  `event_time = None` (flag EVENT_TIME_UNKNOWN); the feed type is copied as delivered - an
  UNKNOWN feed stays UNKNOWN.
* Raw provider payloads (RawEnvelope) and normalized data are both kept on the record.
* Errors are classified (`classify`). Only TRANSIENT / RATE_LIMIT errors that the provider
  marks retryable are retried, at most `RetryPolicy.max_attempts` times, with exponential
  backoff and jitter; AUTH / PERMISSION / FORMAT / PERMANENT errors are never retried.
* A retry only re-fetches the instruments that failed, and valid data is de-duplicated by
  (provider, instrument, timeframe, event time / bar start): retries and repeated runs never
  add a second valid record for the same observation (duplicates are counted, not stored).
* At most `max_concurrency` runs execute at once and a task never runs twice concurrently.
  Periodic execution uses the EXISTING JobScheduler (`schedule`), not a second scheduler.
* Everything lives in memory: after a process restart there is NO task history; status reports
  say so (`DURABILITY`), and a new `boot_id` identifies each process lifetime.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import time
import uuid
from collections import Counter, deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pqp.core.enums import AssetType, Interval, PriceAdjustment, QualityStatus
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.brokers.quality import check_quote, check_series
from pqp.market_data.providers.base import (
    BarsRequest,
    MarketDataSource,
    QuoteObservation,
    RawEnvelope,
    SymbolRef,
    TimestampBasis,
)
from pqp.market_data.providers.config import RetryPolicy
from pqp.market_data.providers.errors import (
    AuthenticationError,
    DataFormatError,
    PermissionDeniedError,
    ProviderError,
    ProviderUnavailableError,
    RateLimitedError,
)
from pqp.market_data.quality.base import status_for
from pqp.market_data.realtime.scheduler import Job, JobScheduler
from pqp.market_data.resilience import RateLimiter

DURABILITY = "IN_MEMORY_NOT_RECOVERABLE"  # no task survives a restart; nothing is resumed
QUOTES = "QUOTE"  # timeframe of a quote snapshot task


class ErrorClass(StrEnum):
    TRANSIENT = "TRANSIENT"  # network, timeout, 5xx
    RATE_LIMIT = "RATE_LIMIT"  # vendor said slow down / quota
    PERMISSION = "PERMISSION"  # valid credentials, no entitlement
    FORMAT = "FORMAT"  # unexpected / malformed response
    AUTH = "AUTH"  # missing or rejected credentials
    PERMANENT = "PERMANENT"  # anything else: unsupported request, unknown symbol, bug


RETRYABLE_CLASSES = frozenset({ErrorClass.TRANSIENT, ErrorClass.RATE_LIMIT})


def classify(exc: BaseException) -> ErrorClass:
    if isinstance(exc, (MissingCredentialsError, AuthenticationError)):
        return ErrorClass.AUTH
    if isinstance(exc, PermissionDeniedError):
        return ErrorClass.PERMISSION
    if isinstance(exc, RateLimitedError):
        return ErrorClass.RATE_LIMIT
    if isinstance(exc, (ProviderUnavailableError, TimeoutError, ConnectionError)):
        return ErrorClass.TRANSIENT
    if isinstance(exc, (DataFormatError, ValueError)):
        return ErrorClass.FORMAT
    return ErrorClass.PERMANENT


def is_retryable(exc: BaseException) -> bool:
    """Retry only transient / rate-limit errors the provider itself does not rule out
    (e.g. an exhausted daily quota is RATE_LIMIT but not retryable)."""
    if classify(exc) not in RETRYABLE_CLASSES:
        return False
    return bool(getattr(exc, "retryable", True)) if isinstance(exc, ProviderError) else True


def error_code(exc: BaseException) -> str:
    return f"{classify(exc).value}:{type(exc).__name__}"


class TaskState(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"  # every instrument delivered valid data
    PARTIAL = "PARTIAL"  # some instruments delivered, some failed / were invalid
    FAILED = "FAILED"  # nothing usable
    CANCELLED = "CANCELLED"


TERMINAL = frozenset({TaskState.COMPLETED, TaskState.PARTIAL, TaskState.FAILED,
                      TaskState.CANCELLED})  # fmt: skip
TASK_TRANSITIONS: Mapping[TaskState, frozenset[TaskState]] = {
    TaskState.PENDING: frozenset({TaskState.RUNNING, TaskState.CANCELLED}),
    TaskState.RUNNING: TERMINAL,
    **{s: frozenset() for s in TERMINAL},
}


class InvalidTaskTransition(RuntimeError):
    pass


class DuplicateRunError(RuntimeError):
    """The task is already running: it is never executed twice at the same time."""


@dataclass(frozen=True)
class IngestionTask:
    task_id: str
    provider: str
    instruments: tuple[SymbolRef, ...]
    timeframe: str = QUOTES  # QUOTES or an Interval value ("1d", "1m", ...)
    window: tuple[datetime, datetime] | None = None  # bar tasks: [start, end)
    adjustment: PriceAdjustment = PriceAdjustment.NONE
    watchlist: str | None = None  # the instrument group this task was built from
    asset_type: AssetType = AssetType.STOCK
    market: str = "US"

    def __post_init__(self) -> None:
        if not self.instruments:
            raise ValueError("a task needs at least one instrument")
        if self.timeframe != QUOTES:
            Interval(self.timeframe)  # raises on an unknown interval
            if self.window is None or not self.window[0] < self.window[1]:
                raise ValueError("a bar task needs a window with start < end")


@dataclass(frozen=True, slots=True)
class FetchRecord:
    run_id: str
    attempt: int
    provider_id: str
    instrument_id: int
    vendor_symbol: str
    timeframe: str
    requested_at: datetime
    started_at: datetime
    completed_at: datetime
    received_at: datetime | None  # when the data arrived (None: the call failed)
    event_time: datetime | None  # vendor event time / last bar start; None = unknown
    data_quality: QualityStatus | None  # None: no data
    feed_type: str | None  # as delivered by the provider (UNKNOWN stays UNKNOWN)
    error_code: str | None
    timestamp_basis: str | None = None
    new_items: int = 0  # valid observations / bars added to the de-duplicated store
    duplicate_items: int = 0  # already stored: counted, never stored again
    flags: tuple[str, ...] = ()
    raw: tuple[RawEnvelope, ...] = field(default=(), repr=False)
    normalized: Any = field(default=None, repr=False)

    @property
    def ok(self) -> bool:
        return self.error_code is None and self.data_quality is not QualityStatus.INVALID


@dataclass
class TaskRun:
    run_id: str
    task: IngestionTask
    requested_at: datetime
    state: TaskState = TaskState.PENDING
    started_at: datetime | None = None
    finished_at: datetime | None = None
    records: list[FetchRecord] = field(default_factory=list)
    retries: list[dict[str, Any]] = field(default_factory=list)  # retry history
    flags: list[str] = field(default_factory=list)
    transitions: list[tuple[datetime, str, str]] = field(default_factory=list)

    def transition(self, to: TaskState, at: datetime) -> None:
        if to not in TASK_TRANSITIONS[self.state]:
            raise InvalidTaskTransition(f"{self.run_id}: {self.state} -> {to} not allowed")
        self.transitions.append((at, self.state.value, to.value))
        self.state = to

    def summary(self) -> dict[str, Any]:
        last = {r.instrument_id: r for r in self.records}  # final attempt per instrument
        return {
            "run_id": self.run_id, "task_id": self.task.task_id, "provider": self.task.provider,
            "timeframe": self.task.timeframe, "watchlist": self.task.watchlist,
            "state": self.state.value, "requested_at": _iso(self.requested_at),
            "started_at": _iso(self.started_at), "finished_at": _iso(self.finished_at),
            "instruments": len(self.task.instruments),
            "succeeded": sum(1 for r in last.values() if r.ok),
            "failed": sum(1 for r in last.values() if not r.ok),
            "attempts": len(self.records), "retries": len(self.retries),
            "flags": list(self.flags),
        }  # fmt: skip


FetchObserver = Callable[[FetchRecord, float | None], None]  # record, request latency (s)


class IngestionOrchestrator:
    """Runs ingestion tasks against explicitly named providers (no database, in memory)."""

    def __init__(
        self,
        sources: Mapping[str, MarketDataSource],
        *,
        retry: RetryPolicy | None = None,
        limiters: Mapping[str, RateLimiter] | None = None,
        max_concurrency: int = 4,
        provider_concurrency: int = 1,
        fetch_timeout_s: float = 30.0,
        task_timeout_s: float = 300.0,
        clock: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rand: Callable[[], float] = random.random,
        observers: Sequence[FetchObserver] = (),
        history: int = 10_000,
    ) -> None:
        if max_concurrency < 1 or provider_concurrency < 1:
            raise ValueError("concurrency limits must be >= 1")
        self.sources = dict(sources)
        self.retry = retry or RetryPolicy()
        self.limiters = dict(limiters or {})
        self.fetch_timeout_s, self.task_timeout_s = fetch_timeout_s, task_timeout_s
        self.clock = clock or (lambda: datetime.now(UTC))
        self.monotonic, self.sleep, self.rand = monotonic, sleep, rand
        self.observers = list(observers)
        self.boot_id = uuid.uuid4().hex
        self.started_at = self.clock()
        self.runs: deque[TaskRun] = deque(maxlen=history)
        self.records: deque[FetchRecord] = deque(maxlen=history)
        self.valid: dict[tuple[str, int, str, datetime], Any] = {}  # de-duplicated store
        self.duplicates = 0
        self._active: dict[str, TaskRun] = {}  # task_id -> running run
        self._tasks: dict[str, asyncio.Task[TaskRun]] = {}  # run_id -> asyncio task
        self._sem = asyncio.Semaphore(max_concurrency)
        self._per_provider: dict[str, asyncio.Semaphore] = {}
        self._provider_concurrency = provider_concurrency
        self._seq = 0
        self.max_concurrency = max_concurrency

    # ---- submission / cancellation -------------------------------------------------------------

    def _new_run(self, task: IngestionTask) -> TaskRun:
        if task.provider not in self.sources:
            raise KeyError(f"provider {task.provider!r} is not configured")
        if task.task_id in self._active:
            raise DuplicateRunError(f"task {task.task_id!r} is already running")
        self._seq += 1
        run = TaskRun(f"{task.task_id}#{self._seq}", task, self.clock())
        self._active[task.task_id] = run
        self.runs.append(run)
        return run

    async def run(self, task: IngestionTask) -> TaskRun:
        """Run one task to completion (one-shot ingestion)."""
        run = self._new_run(task)
        return await self._execute(run)

    def submit(self, task: IngestionTask) -> TaskRun:
        """Start a task in the background; returns its PENDING run (cancel with `cancel`)."""
        run = self._new_run(task)
        self._tasks[run.run_id] = asyncio.create_task(self._execute(run))
        return run

    async def wait(self, run_id: str) -> TaskRun:
        return await self._tasks[run_id]

    async def cancel(self, run_id: str) -> bool:
        t = self._tasks.get(run_id)
        if t is None or t.done():
            return False
        t.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await t
        return True

    def schedule(self, scheduler: JobScheduler, task: IngestionTask, interval_s: float, *,
                 priority: int = 100, run_now: bool = True,
                 on_error: Callable[[BaseException], None] | None = None) -> Job:  # fmt: skip
        """Periodic execution on the EXISTING Phase 3D JobScheduler (per-provider interval,
        pause / resume / cancel and no-overlap come from it)."""

        async def once() -> None:
            await self.run(task)

        job = Job(f"task:{task.task_id}", task.provider, once, interval_s, priority,
                  self.task_timeout_s, on_error=on_error)  # fmt: skip
        return scheduler.add(job, run_now=run_now)

    async def shutdown(self) -> int:
        """Graceful stop: cancel unfinished background runs (recorded as CANCELLED)."""
        pending = [rid for rid, t in self._tasks.items() if not t.done()]
        for rid in pending:
            await self.cancel(rid)
        return len(pending)

    # ---- execution ---------------------------------------------------------------------------

    async def _execute(self, run: TaskRun) -> TaskRun:
        try:
            async with self._sem:
                run.transition(TaskState.RUNNING, self.clock())
                run.started_at = self.clock()
                try:
                    async with asyncio.timeout(self.task_timeout_s):
                        await self._fetch_all(run)
                except TimeoutError:
                    run.flags.append("TASK_TIMEOUT")
                self._finish(run)
        except asyncio.CancelledError:
            if run.state not in TERMINAL:
                run.flags.append("CANCELLED_BY_REQUEST")
                run.transition(TaskState.CANCELLED, self.clock())
                run.finished_at = self.clock()
            raise
        finally:
            self._active.pop(run.task.task_id, None)
        return run

    def _finish(self, run: TaskRun) -> None:
        last = {r.instrument_id: r for r in run.records}
        ok = sum(1 for r in last.values() if r.ok)
        total = len(run.task.instruments)
        state = (TaskState.COMPLETED if ok == total else
                 TaskState.PARTIAL if ok else TaskState.FAILED)  # fmt: skip
        run.transition(state, self.clock())
        run.finished_at = self.clock()

    async def _fetch_all(self, run: TaskRun) -> None:
        pending = list(run.task.instruments)
        attempt = 0
        while pending:
            attempt += 1
            failed: list[tuple[SymbolRef, BaseException]] = []
            for ref in pending:
                exc = await self._fetch_one(run, ref, attempt)
                if exc is not None:
                    failed.append((ref, exc))
            retry = [(r, e) for r, e in failed if is_retryable(e)]
            if not retry or attempt >= self.retry.max_attempts:
                return
            delay = self.retry.delay(attempt)
            rate = [e for _, e in retry if isinstance(e, RateLimitedError) and e.retry_after]
            if rate:
                delay = max(delay, *(float(e.retry_after or 0) for e in rate))
            if self.retry.jitter:
                delay *= 0.5 + self.rand()  # 50%-150%
            run.retries.append({"attempt": attempt, "delay_s": round(delay, 3),
                                "instruments": [r.instrument_id for r, _ in retry],
                                "errors": sorted({error_code(e) for _, e in retry})})  # fmt: skip
            await self.sleep(delay)
            pending = [r for r, _ in retry]

    def _provider_sem(self, provider: str) -> asyncio.Semaphore:
        if provider not in self._per_provider:
            self._per_provider[provider] = asyncio.Semaphore(self._provider_concurrency)
        return self._per_provider[provider]

    async def _fetch_one(self, run: TaskRun, ref: SymbolRef, attempt: int) -> BaseException | None:
        task = run.task
        source = self.sources[task.provider]
        started = self.clock()
        t0: float | None = None
        try:
            async with self._provider_sem(task.provider):
                limiter = self.limiters.get(task.provider)
                if limiter is not None:
                    await limiter.acquire()
                t0 = self.monotonic()
                async with asyncio.timeout(self.fetch_timeout_s):
                    if task.timeframe == QUOTES:
                        batch = await source.get_quotes((ref,))
                    else:
                        assert task.window is not None
                        series = await source.get_historical_bars(BarsRequest(
                            symbol=ref, interval=Interval(task.timeframe), start=task.window[0],
                            end=task.window[1], adjustment=task.adjustment))  # fmt: skip
            latency: float | None = self.monotonic() - t0
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            failed_after = None if t0 is None else self.monotonic() - t0
            self._record(FetchRecord(run.run_id, attempt, task.provider, ref.instrument_id,
                                     ref.vendor_symbol, task.timeframe, run.requested_at,
                                     started, self.clock(), None, None, None, None,
                                     error_code(exc)), run, failed_after)  # fmt: skip
            return exc
        if task.timeframe == QUOTES:
            rec = self._quote_record(run, ref, attempt, started, batch.observations, batch.raw,
                                     batch.unavailable)  # fmt: skip
            self._record(rec, run, latency)
        else:
            self._record(self._bar_record(run, ref, attempt, started, series), run, latency)
        return None

    def _quote_record(self, run: TaskRun, ref: SymbolRef, attempt: int, started: datetime,
                      observations: Sequence[QuoteObservation], raw: tuple[RawEnvelope, ...],
                      unavailable: Sequence[str]) -> FetchRecord:  # fmt: skip
        task, now = run.task, self.clock()
        mine = [o for o in observations if o.quote.instrument_id == ref.instrument_id]
        if not mine:  # a 200 response without the requested data is not a success
            return FetchRecord(run.run_id, attempt, task.provider, ref.instrument_id,
                               ref.vendor_symbol, task.timeframe, run.requested_at, started, now,
                               now, None, None, None, "FORMAT:NoDataReturned",
                               flags=("NO_DATA_RETURNED", *(f"UNAVAILABLE:{u}" for u in
                                                            unavailable)),
                               raw=raw)  # fmt: skip
        obs = mine[0]
        known = obs.timestamp_basis is not TimestampBasis.RECEIVED
        event_time = obs.quote.source_ts if known else None
        quality = status_for(check_quote(obs, now, task.asset_type))
        flags = () if known else ("EVENT_TIME_UNKNOWN",)
        new, dup = 0, 0
        if quality is not QualityStatus.INVALID:
            if event_time is None:
                new = 1  # undated quotes cannot be de-duplicated by time: kept as received
            else:
                new, dup = self._store((task.provider, ref.instrument_id, QUOTES, event_time), obs)
        return FetchRecord(run.run_id, attempt, task.provider, ref.instrument_id,
                           ref.vendor_symbol, task.timeframe, run.requested_at, started, now,
                           obs.quote.received_at, event_time, quality, obs.feed.value, None,
                           obs.timestamp_basis.value, new, dup, flags, raw, obs)  # fmt: skip

    def _bar_record(self, run: TaskRun, ref: SymbolRef, attempt: int, started: datetime,
                    series: Any) -> FetchRecord:  # fmt: skip
        task, now = run.task, self.clock()
        if not series.bars:
            return FetchRecord(run.run_id, attempt, task.provider, ref.instrument_id,
                               ref.vendor_symbol, task.timeframe, run.requested_at, started, now,
                               now, None, None, series.feed.value, "FORMAT:NoDataReturned",
                               series.timestamp_basis.value, flags=("NO_DATA_RETURNED",),
                               raw=series.raw, normalized=series)  # fmt: skip
        result = check_series(series, task.asset_type, task.market, window=task.window, now=now)
        statuses = result.statuses(list(series.bars))
        new = dup = 0
        for bar in series.bars:
            if statuses.get(bar.bar_start_ts, (QualityStatus.VALID, 0))[0] is QualityStatus.INVALID:
                continue
            n, d = self._store((task.provider, ref.instrument_id, task.timeframe,
                                bar.bar_start_ts), bar)  # fmt: skip
            new, dup = new + n, dup + d
        quality = status_for(result.issues)
        received = max(b.received_at for b in series.bars)
        return FetchRecord(run.run_id, attempt, task.provider, ref.instrument_id,
                           ref.vendor_symbol, task.timeframe, run.requested_at, started, now,
                           received, max(b.bar_start_ts for b in series.bars), quality,
                           series.feed.value, None, series.timestamp_basis.value, new, dup,
                           (), series.raw, series)  # fmt: skip

    def _store(self, key: tuple[str, int, str, datetime], value: Any) -> tuple[int, int]:
        if key in self.valid:
            self.duplicates += 1
            return 0, 1
        self.valid[key] = value
        return 1, 0

    def _record(self, record: FetchRecord, run: TaskRun, latency: float | None) -> None:
        run.records.append(record)
        self.records.append(record)
        for observer in self.observers:
            observer(record, latency)

    # ---- status (pure read) --------------------------------------------------------------------

    def status(self, recent: int = 20) -> dict[str, Any]:
        states = Counter(r.state.value for r in self.runs)
        return {
            "durability": DURABILITY,
            "boot_id": self.boot_id,
            "process_started_at": _iso(self.started_at),
            "note": "in-memory only: task runs from a previous process are not recoverable",
            "max_concurrency": self.max_concurrency,
            "active_runs": sorted(self._active),
            "runs_by_state": dict(states),
            "valid_observations": len(self.valid),
            "duplicates_suppressed": self.duplicates,
            "recent_runs": [r.summary() for r in list(self.runs)[-recent:]],
            "retry_history": [
                dict(x, run_id=r.run_id) for r in list(self.runs)[-recent:] for x in r.retries
            ],
        }


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def failures_since(records: Sequence[FetchRecord], since: datetime) -> list[FetchRecord]:
    return [r for r in records if r.error_code is not None and r.completed_at >= since]


__all__ = ["DURABILITY", "QUOTES", "RETRYABLE_CLASSES", "TASK_TRANSITIONS", "DuplicateRunError",
           "ErrorClass", "FetchRecord", "IngestionOrchestrator", "IngestionTask",
           "InvalidTaskTransition", "TaskRun", "TaskState", "classify", "error_code",
           "failures_since", "is_retryable"]  # fmt: skip
