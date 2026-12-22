"""Job scheduling (WP9-6): a Scheduler interface and a local, manually triggered
implementation. States QUEUED -> RUNNING -> SUCCEEDED / FAILED; the failure reason is recorded.
No cloud scheduler, no notification channel, no trading."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Protocol

from pqp.services.errors import NotFoundError, ServiceError
from pqp.services.paging import PageRequest, paginate
from pqp.services.reports import ReportService
from pqp.services.repositories import JobRecord, JobRepository
from pqp.services.result import ContractStatus, ServiceResult, Trust, worst_of, worst_trust
from pqp.services.shapes import JSON, iso

log = logging.getLogger(__name__)
Clock = Callable[[], datetime]


@dataclass(frozen=True, slots=True)
class JobOutcome:
    report_id: str | None
    status: str  # contract status of the produced result
    trust: str


Handler = Callable[[Mapping[str, str], str], JobOutcome]  # (params, owner_id)
QUEUED, RUNNING, SUCCEEDED, FAILED = "QUEUED", "RUNNING", "SUCCEEDED", "FAILED"
WATCHLIST_ANALYSIS = "watchlist-analysis"
MAX_ERROR_LEN = 300
STALE_REASON = "stale after restart: not finished by the previous process (never re-run)"


def idempotency_key(owner_id: str, kind: str, params: Mapping[str, str]) -> str:
    """One active job per owner + kind + parameters: a duplicate submit returns the active job."""
    raw = json.dumps([owner_id, kind, sorted(params.items())], separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


class Scheduler(Protocol):
    def submit(self, kind: str, params: Mapping[str, str], owner_id: str) -> JobRecord: ...
    def run(self, job_id: str, owner_id: str) -> JobRecord: ...
    def get(self, job_id: str, owner_id: str) -> JobRecord | None: ...
    def list(self, owner_id: str) -> list[JobRecord]: ...
    def recover_stale(self, older_than: datetime) -> int: ...


class LocalScheduler:
    """In-process scheduler: `submit` queues, `run` executes synchronously (manual trigger)."""

    def __init__(
        self,
        repo: JobRepository,
        handlers: Mapping[str, Handler],
        clock: Clock,
        stale_after: timedelta = timedelta(minutes=30),
    ) -> None:
        self._repo, self._handlers, self._clock = repo, MappingProxyType(dict(handlers)), clock
        self._stale_after = stale_after

    def submit(self, kind: str, params: Mapping[str, str], owner_id: str) -> JobRecord:
        if kind not in self._handlers:
            raise ServiceError(f"unknown job kind {kind!r}")
        key = idempotency_key(owner_id, kind, params)
        active = self._repo.find_active(owner_id, key)
        if active is not None and (active.started_at or active.created_at) < (
            self._clock() - self._stale_after
        ):  # an orphan of a lost process must not block the request forever (review P1-1)
            self._repo.fail_stale(self._clock() - self._stale_after, self._clock(), STALE_REASON)
            active = self._repo.find_active(owner_id, key)
        if active is not None:  # WP10-4: no duplicate processing of the same request
            return active
        job = JobRecord(
            uuid.uuid4().hex,
            kind,
            MappingProxyType(dict(params)),
            QUEUED,
            self._clock(),
            owner_id=owner_id,
            idempotency_key=key,
        )
        try:
            self._repo.put(job)
        except Exception:  # a concurrent identical submit won the unique active-key race
            raced = self._repo.find_active(owner_id, key)
            if raced is None:
                raise
            return raced
        return job

    def recover_stale(self, older_than: datetime) -> int:
        """At start-up: unfinished jobs of a previous process become FAILED (never re-run)."""
        n = self._repo.fail_stale(older_than, self._clock(), STALE_REASON)
        if n:
            log.warning("marked %d stale job(s) FAILED after restart", n)
        return n

    def run(self, job_id: str, owner_id: str) -> JobRecord:
        job = self._repo.get(job_id, owner_id)
        if job is None:
            raise NotFoundError("job", job_id)
        if job.state != QUEUED:
            return job
        started = self._clock()
        if not self._repo.claim(job.id, started):  # atomic QUEUED -> RUNNING (review P2-2)
            current = self._repo.get(job_id, owner_id)
            return current if current is not None else job
        job = replace(job, state=RUNNING, started_at=started)
        try:
            out = self._handlers[job.kind](job.params, job.owner_id)
        except Exception as exc:  # recorded, never re-raised into the caller
            # only a controlled ServiceError message is shown; details stay in the server log
            reason = str(exc)[:MAX_ERROR_LEN] if isinstance(exc, ServiceError) else "internal error"
            log.warning("job %s (%s) failed", job.id, job.kind, exc_info=exc)
            job = replace(job, state=FAILED, finished_at=self._clock(), error=reason)
        else:
            job = replace(
                job,
                state=SUCCEEDED,
                finished_at=self._clock(),
                report_id=out.report_id,
                result_status=out.status,
                result_trust=out.trust,
            )
        self._repo.put(job)
        return job

    def get(self, job_id: str, owner_id: str) -> JobRecord | None:
        return self._repo.get(job_id, owner_id)

    def list(self, owner_id: str) -> list[JobRecord]:
        return list(self._repo.list(owner_id))


def _shape(j: JobRecord) -> JSON:
    return {
        "id": j.id,
        "kind": j.kind,
        "state": j.state,
        "created_at": iso(j.created_at),
        "finished_at": iso(j.finished_at),
        "error": j.error,
        "report_id": j.report_id,
    }


def watchlist_analysis_handler(reports: ReportService) -> Handler:
    def handle(params: Mapping[str, str], owner_id: str) -> JobOutcome:
        res = reports.create("research", f"watchlist:{params['watchlist_id']}", owner_id)
        rid = res.value["id"] if res.value else None
        return JobOutcome(rid, res.status.value, res.trust.value)

    return handle


def _job_result(j: JobRecord, value: JSON | None, clock: Clock) -> ServiceResult[JSON]:
    """The job envelope carries the status / trust of what the job produced (never better)."""
    if j.state == SUCCEEDED and j.result_status is not None:
        return ServiceResult(
            ContractStatus(j.result_status),
            value,
            Trust(j.result_trust or "UNVERIFIED"),
            clock(),
            sources=("local-scheduler",),
        )
    flag = "JOB_FAILED" if j.state == FAILED else "JOB_NOT_FINISHED"
    return ServiceResult(
        ContractStatus.INSUFFICIENT_DATA,
        value,
        as_of=clock(),
        sources=("local-scheduler",),
        flags=(flag,),
    )


class JobService:
    def __init__(self, scheduler: Scheduler, clock: Clock) -> None:
        self._scheduler, self._clock = scheduler, clock

    def watchlist_analysis(self, watchlist_id: str, owner_id: str) -> ServiceResult[JSON]:
        """Queue and run (manual trigger) one watchlist analysis; the outcome is a report."""
        job = self._scheduler.submit(WATCHLIST_ANALYSIS, {"watchlist_id": watchlist_id}, owner_id)
        job = self._scheduler.run(job.id, owner_id)
        return _job_result(job, _shape(job), self._clock)

    def list(self, page: PageRequest, owner_id: str) -> ServiceResult[list[JSON]]:
        rows, info = paginate(self._scheduler.list(owner_id), page)
        parts = [_job_result(j, None, self._clock) for j in rows]
        return ServiceResult(
            worst_of(*(p.status for p in parts)) if parts else ContractStatus.OK,
            [_shape(j) for j in rows],
            worst_trust(*(p.trust for p in parts)),
            as_of=self._clock(),
            sources=("local-scheduler",),
            page=info,
        )

    def get(self, job_id: str, owner_id: str) -> ServiceResult[JSON]:
        job = self._scheduler.get(job_id, owner_id)
        if job is None:  # unknown OR another owner's job: indistinguishable
            raise NotFoundError("job", job_id)
        return _job_result(job, _shape(job), self._clock)
