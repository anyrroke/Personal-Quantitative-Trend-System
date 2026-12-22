"""Maintenance (WP10-3 / WP10-4): per-owner retention of reports, jobs and back-test runs
(P9R-14) and start-up recovery of jobs a previous process left unfinished. Nothing here deletes
another owner's data, an active job, or anything outside the retention policy."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from pqp.services.repositories import RetentionPolicy, RetentionStore
from pqp.services.scheduler import Scheduler

Clock = Callable[[], datetime]
DEFAULT_STALE_AFTER = timedelta(minutes=30)  # UNVALIDATED: a job running longer is "lost"


@dataclass(frozen=True, slots=True)
class PurgeReport:
    owner_id: str
    reports: int
    jobs: int
    runs: int


class MaintenanceService:
    def __init__(
        self,
        store: RetentionStore,
        scheduler: Scheduler,
        policy: RetentionPolicy,
        clock: Clock,
    ) -> None:
        self._store, self._scheduler, self._policy, self._clock = store, scheduler, policy, clock

    @property
    def policy(self) -> RetentionPolicy:
        return self._policy

    def purge_owner(self, owner_id: str) -> PurgeReport:
        if not owner_id:
            raise ValueError("owner_id is required")
        cutoff = self._clock() - timedelta(days=self._policy.max_age_days)
        reports, jobs, runs = self._store.purge_owner(
            owner_id, cutoff, self._policy.max_items_per_owner
        )
        return PurgeReport(owner_id, reports, jobs, runs)

    def purge_all(self) -> list[PurgeReport]:
        return [self.purge_owner(o) for o in self._store.owners() if o]

    def recover_after_restart(self, stale_after: timedelta = DEFAULT_STALE_AFTER) -> int:
        return self._scheduler.recover_stale(self._clock() - stale_after)
