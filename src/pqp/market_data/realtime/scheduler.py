"""Bounded job scheduler for ingestion work (Phase 3D-6).

* One dispatcher task plus at most `max_concurrency` running jobs - work never fans out
  into an unbounded number of asyncio tasks.
* Jobs: per provider, own interval, priority (lower = more urgent), timeout; pause / resume
  / cancel per job or per provider. A job never overlaps itself: if its previous run is
  still going when it is due again, the run is skipped and counted as an overrun.
* Rate limits are NOT handled here: every job calls a provider whose own limiter (bound to
  this event loop) is acquired per request and per retry - the scheduler cannot bypass it.
* stop(): no new runs; running jobs get `grace_s` to finish, the rest are cancelled and
  counted (nothing disappears without a record).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from pqp.market_data.realtime.queue import cancel_and_wait

JobFn = Callable[[], Awaitable[None]]


@dataclass
class Job:
    name: str
    provider: str
    run: JobFn
    interval_s: float
    priority: int = 100
    timeout_s: float = 30.0
    paused: bool = False
    next_due: float = 0.0
    runs: int = 0
    failures: int = 0
    timeouts: int = 0
    overruns: int = 0
    cancelled_runs: int = 0
    last_error: str | None = None
    on_error: Callable[[BaseException], None] | None = None
    on_success: Callable[[], None] | None = None


@dataclass
class JobScheduler:
    max_concurrency: int = 4
    tick_s: float = 0.01
    monotonic: Callable[[], float] = time.monotonic
    jobs: dict[str, Job] = field(default_factory=dict)
    _running: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    _dispatcher: asyncio.Task[None] | None = None
    _gate: asyncio.Semaphore | None = None
    _stopping: bool = False

    def __post_init__(self) -> None:
        if self.max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")

    # ---- job management -------------------------------------------------------------------

    def add(self, job: Job, *, run_now: bool = True) -> Job:
        if job.name in self.jobs:
            raise ValueError(f"job {job.name!r} already scheduled")
        if job.interval_s <= 0 or job.timeout_s <= 0:
            raise ValueError("interval and timeout must be > 0")
        job.next_due = self.monotonic() + (0 if run_now else job.interval_s)
        self.jobs[job.name] = job
        return job

    def _select(self, name: str | None, provider: str | None) -> list[Job]:
        return [j for j in self.jobs.values() if (name is None or j.name == name)
                and (provider is None or j.provider == provider)]  # fmt: skip

    def pause(self, name: str | None = None, provider: str | None = None) -> int:
        selected = self._select(name, provider)
        for j in selected:
            j.paused = True
        return len(selected)

    def resume(self, name: str | None = None, provider: str | None = None,
               run_now: bool = True) -> int:  # fmt: skip
        selected = self._select(name, provider)
        for j in selected:
            j.paused = False
            if run_now:
                j.next_due = self.monotonic()
        return len(selected)

    async def cancel(self, name: str) -> None:
        """Remove a job; a run in progress is cancelled and counted."""
        job = self.jobs.pop(name, None)
        task = self._running.pop(name, None)
        if task is not None and not task.done():
            await cancel_and_wait(task)
            if job is not None:
                job.cancelled_runs += 1

    # ---- execution ------------------------------------------------------------------------

    def start(self) -> None:
        if self._dispatcher is not None and not self._dispatcher.done():
            raise RuntimeError("scheduler already running")
        self._stopping = False
        self._gate = asyncio.Semaphore(self.max_concurrency)
        self._dispatcher = asyncio.get_running_loop().create_task(
            self._dispatch(), name="scheduler"
        )

    @property
    def running(self) -> bool:
        return self._dispatcher is not None and not self._dispatcher.done()

    def active_runs(self) -> int:
        return sum(1 for t in self._running.values() if not t.done())

    async def _dispatch(self) -> None:
        while not self._stopping:
            now = self.monotonic()
            due = sorted((j for j in self.jobs.values() if not j.paused and j.next_due <= now),
                         key=lambda j: (j.priority, j.next_due))  # fmt: skip
            for job in due:
                current = self._running.get(job.name)
                if current is not None and not current.done():
                    job.overruns += 1
                    job.next_due = now + job.interval_s
                    continue
                if self.active_runs() >= self.max_concurrency:
                    break  # bounded: the rest wait for the next tick (priority order kept)
                job.next_due = now + job.interval_s
                self._running[job.name] = asyncio.get_running_loop().create_task(
                    self._execute(job), name=f"job:{job.name}")  # fmt: skip
            self._running = {k: t for k, t in self._running.items() if not t.done()}
            await asyncio.sleep(self.tick_s)

    async def _execute(self, job: Job) -> None:
        assert self._gate is not None
        async with self._gate:
            job.runs += 1
            try:
                await asyncio.wait_for(job.run(), job.timeout_s)
            except TimeoutError as exc:
                job.timeouts += 1
                job.failures += 1
                job.last_error = "timeout"
                if job.on_error:
                    job.on_error(exc)
            except asyncio.CancelledError:
                job.cancelled_runs += 1
                raise
            except Exception as exc:
                job.failures += 1
                job.last_error = f"{type(exc).__name__}: {exc}"[:200]
                if job.on_error:
                    job.on_error(exc)
            else:
                if job.on_success:
                    job.on_success()

    async def stop(self, grace_s: float = 1.0) -> int:
        """Stop dispatching; wait `grace_s` for running jobs, cancel the rest. Returns how
        many runs were cancelled."""
        self._stopping = True
        if self._dispatcher is not None:
            await asyncio.wait({self._dispatcher}, timeout=1.0)
            await cancel_and_wait(self._dispatcher)
        running = [t for t in self._running.values() if not t.done()]
        cancelled = 0
        if running:
            _, pending = await asyncio.wait(running, timeout=grace_s)
            for t in pending:
                await cancel_and_wait(t)
            cancelled = len(pending)
        self._running.clear()
        return cancelled
