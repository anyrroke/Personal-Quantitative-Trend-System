"""Ingestion task storage contract + in-memory implementation + worker (Phase 3D-P, 2026-12-12).

`TaskStore` is ONE protocol for both modes: `InMemoryTaskStore` (IN_MEMORY_NOT_RECOVERABLE) and
pqp.persistence.ingest_store.PgTaskStore (PostgreSQL, local application database). The same
contract tests run against both. Rules:

* submit is idempotent per `idempotency_key` while the task is active (PENDING / RUNNING);
* claim hands a PENDING task to exactly one worker (lease); attempts are counted at claim;
* complete commits the run record and the task state together, ONLY while the caller still
  holds the lease (LeaseLost otherwise) - a crashed worker can never commit late, a result is
  never committed twice;
* a failed attempt below max_attempts goes back to PENDING with a backoff (`next_attempt_at`);
* expired leases are reclaimed (RECLAIMED / FAILED_ABANDONED / CANCELLED) with a recovery record;
* illegal transitions raise InvalidTaskTransition; history (runs, recovery records) is never
  deleted.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from pqp.core.enums import AssetType, PriceAdjustment, VerificationStatus
from pqp.market_data.providers.base import SymbolRef
from pqp.market_data.realtime.tasks import (
    IngestionOrchestrator,
    IngestionTask,
    InvalidTaskTransition,
    TaskRun,
    TaskState,
)

BACKOFF = timedelta(seconds=30)
ACTIVE = frozenset({TaskState.PENDING, TaskState.RUNNING})
FINAL = frozenset({TaskState.COMPLETED, TaskState.PARTIAL, TaskState.FAILED, TaskState.CANCELLED})


class LeaseLost(RuntimeError):
    """The caller no longer holds the task (expired / reclaimed / already completed)."""


@dataclass(frozen=True)
class StoredTask:
    task_id: str
    idempotency_key: str
    provider: str
    timeframe: str
    instruments: tuple[Mapping[str, Any], ...]
    window_start: datetime | None
    window_end: datetime | None
    state: TaskState
    attempts: int
    max_attempts: int
    lease_owner: str | None
    lease_expires_at: datetime | None
    next_attempt_at: datetime
    cancel_requested: bool
    last_error: str | None
    created_by: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class Claim:
    task: StoredTask
    run_id: str
    attempt: int
    worker_id: str


@dataclass(frozen=True)
class RecoveryRecord:
    task_id: str
    previous_state: str
    new_state: str
    action: str  # RECLAIMED / FAILED_ABANDONED / CANCELLED
    reason: str
    occurred_at: datetime
    boot_id: str


def task_spec(task: IngestionTask, *, key: str | None = None) -> dict[str, Any]:
    """What a store keeps of an IngestionTask (instrument refs as plain JSON)."""
    return {
        "task_id": task.task_id, "provider": task.provider, "timeframe": task.timeframe,
        "instruments": tuple({"instrument_id": r.instrument_id, "vendor_symbol": r.vendor_symbol,
                              "asset_type": r.asset_type.value} for r in task.instruments),
        "window_start": task.window[0] if task.window else None,
        "window_end": task.window[1] if task.window else None,
        "idempotency_key": key or "|".join([task.provider, task.timeframe,
                                            ",".join(r.vendor_symbol for r in task.instruments),
                                            task.window[0].isoformat() if task.window else "",
                                            task.window[1].isoformat() if task.window else ""]),
    }  # fmt: skip


def to_ingestion_task(t: StoredTask, attempt: int) -> IngestionTask:
    refs = tuple(
        SymbolRef(instrument_id=int(i["instrument_id"]), vendor_symbol=str(i["vendor_symbol"]),
                  asset_type=AssetType(i["asset_type"]), verification=VerificationStatus.UNVERIFIED)
        for i in t.instruments
    )  # fmt: skip
    window = (t.window_start, t.window_end) if t.window_start and t.window_end else None
    return IngestionTask(f"{t.task_id}@{attempt}", t.provider, refs, t.timeframe, window,
                         PriceAdjustment.SPLIT if t.timeframe != "QUOTE" else PriceAdjustment.NONE,
                         asset_type=refs[0].asset_type)  # fmt: skip


class TaskStore(Protocol):
    durable: bool

    def submit(self, spec: Mapping[str, Any], *, created_by: str, max_attempts: int,
               now: datetime) -> StoredTask: ...  # fmt: skip
    def claim(self, worker_id: str, boot_id: str, now: datetime, lease: timedelta,
              limit: int = 1) -> list[Claim]: ...  # fmt: skip
    def renew(self, claim: Claim, now: datetime, lease: timedelta) -> bool: ...
    def complete(self, claim: Claim, outcome: TaskState, now: datetime, *,
                 summary: Mapping[str, Any] | None = None, error: str | None = None,
                 retry_after: timedelta | None = None) -> StoredTask: ...  # fmt: skip
    def request_cancel(self, task_id: str, now: datetime) -> StoredTask | None: ...
    def reclaim_expired(self, boot_id: str, now: datetime,
                        backoff: timedelta = BACKOFF) -> list[RecoveryRecord]: ...  # fmt: skip
    def get(self, task_id: str) -> StoredTask | None: ...
    def list_tasks(self, state: TaskState | None = None, limit: int = 100) -> list[StoredTask]: ...
    def recovery_records(self, limit: int = 100) -> list[RecoveryRecord]: ...


def next_state_after(task: StoredTask, outcome: TaskState, now: datetime,
                     retry_after: timedelta | None) -> tuple[TaskState, datetime]:  # fmt: skip
    """Shared rule: a FAILED attempt with attempts left and a retry delay goes back to PENDING."""
    if outcome not in FINAL:
        raise InvalidTaskTransition(f"{task.task_id}: RUNNING -> {outcome} is not a completion")
    if task.cancel_requested and outcome is not TaskState.CANCELLED:
        return TaskState.CANCELLED, task.next_attempt_at
    if (outcome is TaskState.FAILED and retry_after is not None
            and task.attempts < task.max_attempts):  # fmt: skip
        return TaskState.PENDING, now + retry_after
    return outcome, task.next_attempt_at


class InMemoryTaskStore:
    durable = False  # IN_MEMORY_NOT_RECOVERABLE

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tasks: dict[str, StoredTask] = {}
        self._runs: dict[str, dict[str, Any]] = {}
        self._recovery: list[RecoveryRecord] = []

    def submit(self, spec: Mapping[str, Any], *, created_by: str, max_attempts: int,
               now: datetime) -> StoredTask:  # fmt: skip
        if not 1 <= max_attempts <= 10:
            raise ValueError("max_attempts must be 1..10")
        with self._lock:
            for t in self._tasks.values():
                if t.idempotency_key == spec["idempotency_key"] and t.state in ACTIVE:
                    return t
            tid = spec["task_id"]
            if tid in self._tasks:
                tid = f"{tid}~{uuid.uuid4().hex[:8]}"
            t = StoredTask(tid, spec["idempotency_key"], spec["provider"], spec["timeframe"],
                           tuple(spec["instruments"]), spec.get("window_start"),
                           spec.get("window_end"), TaskState.PENDING, 0, max_attempts, None, None,
                           now, False, None, created_by, now, now)  # fmt: skip
            self._tasks[tid] = t
            return t

    def claim(self, worker_id: str, boot_id: str, now: datetime, lease: timedelta,
              limit: int = 1) -> list[Claim]:  # fmt: skip
        out = []
        with self._lock:
            due = sorted((t for t in self._tasks.values() if t.state is TaskState.PENDING
                          and not t.cancel_requested and t.next_attempt_at <= now),
                         key=lambda t: (t.next_attempt_at, t.created_at))[:limit]  # fmt: skip
            for t in due:
                n = replace(t, state=TaskState.RUNNING, attempts=t.attempts + 1,
                            lease_owner=worker_id, lease_expires_at=now + lease,
                            updated_at=now)  # fmt: skip
                self._tasks[t.task_id] = n
                run_id = f"{t.task_id}#{n.attempts}"
                self._runs[run_id] = {"task_id": t.task_id, "attempt": n.attempts,
                                      "worker_id": worker_id, "boot_id": boot_id,
                                      "started_at": now, "outcome": None}  # fmt: skip
                out.append(Claim(n, run_id, n.attempts, worker_id))
        return out

    def _held(self, claim: Claim) -> StoredTask:
        t = self._tasks.get(claim.task.task_id)
        if (t is None or t.state is not TaskState.RUNNING or t.lease_owner != claim.worker_id
                or t.attempts != claim.attempt):  # fmt: skip
            raise LeaseLost(f"{claim.task.task_id}: lease not held by {claim.worker_id}")
        return t

    def renew(self, claim: Claim, now: datetime, lease: timedelta) -> bool:
        with self._lock:
            try:
                t = self._held(claim)
            except LeaseLost:
                return False
            self._tasks[t.task_id] = replace(t, lease_expires_at=now + lease, updated_at=now)
            return not t.cancel_requested

    def complete(self, claim: Claim, outcome: TaskState, now: datetime, *,
                 summary: Mapping[str, Any] | None = None, error: str | None = None,
                 retry_after: timedelta | None = None) -> StoredTask:  # fmt: skip
        with self._lock:
            t = self._held(claim)
            state, next_at = next_state_after(t, outcome, now, retry_after)
            self._runs[claim.run_id].update(outcome=outcome.value, finished_at=now,
                                            summary=dict(summary or {}), error=error)  # fmt: skip
            n = replace(t, state=state, lease_owner=None, lease_expires_at=None,
                        next_attempt_at=next_at, last_error=error, updated_at=now)  # fmt: skip
            self._tasks[t.task_id] = n
            return n

    def request_cancel(self, task_id: str, now: datetime) -> StoredTask | None:
        with self._lock:
            t = self._tasks.get(task_id)
            if t is None or t.state in FINAL:
                return t
            n = (replace(t, state=TaskState.CANCELLED, cancel_requested=True, updated_at=now)
                 if t.state is TaskState.PENDING else replace(t, cancel_requested=True,
                                                              updated_at=now))  # fmt: skip
            self._tasks[task_id] = n
            return n

    def reclaim_expired(self, boot_id: str, now: datetime,
                        backoff: timedelta = BACKOFF) -> list[RecoveryRecord]:  # fmt: skip
        out = []
        with self._lock:
            for t in list(self._tasks.values()):
                if t.state is not TaskState.RUNNING or t.lease_expires_at is None or (
                        t.lease_expires_at > now):  # fmt: skip
                    continue
                run_id = f"{t.task_id}#{t.attempts}"
                self._runs.setdefault(run_id, {}).update(outcome="ABANDONED", finished_at=now)
                if t.cancel_requested:
                    state, action = TaskState.CANCELLED, "CANCELLED"
                elif t.attempts < t.max_attempts:
                    state, action = TaskState.PENDING, "RECLAIMED"
                else:
                    state, action = TaskState.FAILED, "FAILED_ABANDONED"
                self._tasks[t.task_id] = replace(t, state=state, lease_owner=None,
                                                 lease_expires_at=None,
                                                 next_attempt_at=now + backoff,
                                                 last_error="lease expired",
                                                 updated_at=now)  # fmt: skip
                rec = RecoveryRecord(t.task_id, "RUNNING", state.value, action,
                                     f"lease of {t.lease_owner} expired at "
                                     f"{t.lease_expires_at.isoformat()}", now, boot_id)  # fmt: skip
                self._recovery.append(rec)
                out.append(rec)
        return out

    def get(self, task_id: str) -> StoredTask | None:
        with self._lock:
            return self._tasks.get(task_id)

    def list_tasks(self, state: TaskState | None = None, limit: int = 100) -> list[StoredTask]:
        with self._lock:
            items = [t for t in self._tasks.values() if state is None or t.state is state]
        return sorted(items, key=lambda t: t.created_at)[:limit]

    def recovery_records(self, limit: int = 100) -> list[RecoveryRecord]:
        with self._lock:
            return list(self._recovery[-limit:])


@dataclass
class TaskWorker:
    """Claims stored tasks and runs them through the (existing) IngestionOrchestrator."""

    store: TaskStore
    orchestrator: IngestionOrchestrator
    worker_id: str
    boot_id: str
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    lease: timedelta = timedelta(minutes=5)
    retry_after: timedelta = timedelta(minutes=1)
    completed: list[TaskRun] = field(default_factory=list)

    async def run_once(self, limit: int = 1) -> int:
        claims = self.store.claim(self.worker_id, self.boot_id, self.clock(), self.lease, limit)
        for c in claims:
            if c.task.cancel_requested:
                self.store.complete(c, TaskState.CANCELLED, self.clock())
                continue
            run = await self.orchestrator.run(to_ingestion_task(c.task, c.attempt))
            summary = {"run_id": run.run_id, "records": [
                {"instrument_id": r.instrument_id, "error_code": r.error_code,
                 "data_quality": r.data_quality.value if r.data_quality else None,
                 "feed_type": r.feed_type, "event_time": r.event_time.isoformat()
                 if r.event_time else None, "new": r.new_items, "duplicate": r.duplicate_items}
                for r in run.records], "flags": list(run.flags)}  # fmt: skip
            errors = sorted({r.error_code for r in run.records if r.error_code})
            self.store.complete(c, run.state, self.clock(), summary=summary,
                                error=",".join(errors)[:200] or None,
                                retry_after=self.retry_after)  # fmt: skip
            self.completed.append(run)
        return len(claims)


def recovery_summary(records: Sequence[RecoveryRecord]) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in records:
        out[r.action] = out.get(r.action, 0) + 1
    return out
