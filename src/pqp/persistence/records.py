"""PostgreSQL report / job / back-test-run repositories (WP10-3, P9R-14): owner-scoped reads,
per-owner retention purge, one active job per idempotency key (partial unique index), and
start-up recovery of unfinished jobs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from types import MappingProxyType

from sqlalchemy import Engine, Table, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from pqp.persistence import POSTGRESQL_PERSISTENT
from pqp.services.repositories import (
    ACTIVE_JOB_STATES,
    BacktestRun,
    JobRecord,
    ReportRecord,
    retention_victims,
)
from pqp.storage.app_models import backtest_runs, jobs, reports


def _purge(engine: Engine, table: Table, key: str, owner_id: str, older_than: datetime,
           keep_latest: int, extra: object = None) -> int:  # fmt: skip
    """Delete ONE owner's items older than `older_than` or beyond the newest `keep_latest`."""
    pk = table.c[key]
    ranked = select(
        pk.label("k"),
        table.c.created_at,
        func.row_number().over(order_by=(table.c.created_at.desc(), pk.desc())).label("rn"),
    ).where(table.c.owner_id == owner_id)
    if extra is not None:
        ranked = ranked.where(extra)  # type: ignore[arg-type]
    sub = ranked.subquery()
    victims = select(sub.c.k).where((sub.c.rn > keep_latest) | (sub.c.created_at < older_than))
    with engine.begin() as c:
        res = c.execute(delete(table).where(table.c.owner_id == owner_id).where(pk.in_(victims)))
        return int(res.rowcount or 0)


def _owners(engine: Engine, table: Table) -> list[str]:
    with engine.connect() as c:
        return sorted(r[0] for r in c.execute(select(table.c.owner_id).distinct()))


class PgReportRepository:
    kind = POSTGRESQL_PERSISTENT

    def __init__(self, engine: Engine) -> None:
        self._e = engine

    def add(self, report: ReportRecord) -> None:
        with self._e.begin() as c:
            c.execute(
                reports.insert().values(
                    id=report.id,
                    owner_id=report.owner_id,
                    kind=report.kind,
                    subject=report.subject,
                    created_at=report.created_at,
                    status=report.status,
                    trust=report.trust,
                    fingerprint=report.fingerprint,
                    flags=list(report.flags),
                    content=dict(report.content),
                )
            )

    @staticmethod
    def _rec(r: object) -> ReportRecord:
        m = r._mapping  # type: ignore[attr-defined]
        return ReportRecord(
            m["id"],
            m["kind"],
            m["subject"],
            m["created_at"],
            m["status"],
            m["fingerprint"],
            MappingProxyType(dict(m["content"])),
            m["trust"],
            tuple(m["flags"]),
            m["owner_id"],
        )

    def get(self, report_id: str, owner_id: str) -> ReportRecord | None:
        if not owner_id:
            return None
        with self._e.connect() as c:
            r = c.execute(
                select(reports).where(reports.c.id == report_id, reports.c.owner_id == owner_id)
            ).first()
        return None if r is None else self._rec(r)

    def list(self, owner_id: str) -> Sequence[ReportRecord]:
        if not owner_id:
            return []
        with self._e.connect() as c:
            rows = c.execute(
                select(reports)
                .where(reports.c.owner_id == owner_id)
                .order_by(reports.c.created_at.desc(), reports.c.id.desc())
            ).all()
        return [self._rec(r) for r in rows]

    def purge(self, owner_id: str, older_than: datetime, keep_latest: int) -> int:
        return _purge(self._e, reports, "id", owner_id, older_than, keep_latest)

    def owners(self) -> Sequence[str]:
        return _owners(self._e, reports)


def _job_row(job: JobRecord) -> dict[str, object]:
    return {
        "id": job.id,
        "owner_id": job.owner_id,
        "kind": job.kind,
        "params": dict(job.params),
        "state": job.state,
        "created_at": job.created_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "error": job.error,
        "report_id": job.report_id,
        "result_status": job.result_status,
        "result_trust": job.result_trust,
        "idempotency_key": job.idempotency_key,
    }


class PgJobRepository:
    kind = POSTGRESQL_PERSISTENT

    def __init__(self, engine: Engine) -> None:
        self._e = engine

    def put(self, job: JobRecord) -> None:
        row = _job_row(job)
        stmt = pg_insert(jobs).values(**row)
        stmt = stmt.on_conflict_do_update(
            index_elements=[jobs.c.id], set_={k: stmt.excluded[k] for k in row if k != "id"}
        )
        with self._e.begin() as c:
            c.execute(stmt)

    @staticmethod
    def _rec(r: object) -> JobRecord:
        m = r._mapping  # type: ignore[attr-defined]
        params: Mapping[str, str] = MappingProxyType(
            {str(k): str(v) for k, v in m["params"].items()}
        )
        return JobRecord(
            m["id"],
            m["kind"],
            params,
            m["state"],
            m["created_at"],
            m["started_at"],
            m["finished_at"],
            m["error"],
            m["report_id"],
            m["result_status"],
            m["result_trust"],
            m["owner_id"],
            m["idempotency_key"],
        )

    def get(self, job_id: str, owner_id: str) -> JobRecord | None:
        if not owner_id:
            return None
        with self._e.connect() as c:
            r = c.execute(
                select(jobs).where(jobs.c.id == job_id, jobs.c.owner_id == owner_id)
            ).first()
        return None if r is None else self._rec(r)

    def list(self, owner_id: str) -> Sequence[JobRecord]:
        if not owner_id:
            return []
        with self._e.connect() as c:
            rows = c.execute(
                select(jobs)
                .where(jobs.c.owner_id == owner_id)
                .order_by(jobs.c.created_at.desc(), jobs.c.id.desc())
            ).all()
        return [self._rec(r) for r in rows]

    def find_active(self, owner_id: str, idempotency_key: str) -> JobRecord | None:
        with self._e.connect() as c:
            r = c.execute(
                select(jobs).where(
                    jobs.c.owner_id == owner_id,
                    jobs.c.idempotency_key == idempotency_key,
                    jobs.c.state.in_(ACTIVE_JOB_STATES),
                )
            ).first()
        return None if r is None else self._rec(r)

    def claim(self, job_id: str, started_at: datetime) -> bool:
        with self._e.begin() as c:
            res = c.execute(
                update(jobs)
                .where(jobs.c.id == job_id, jobs.c.state == "QUEUED")
                .values(state="RUNNING", started_at=started_at)
            )
            return res.rowcount == 1

    def fail_stale(self, older_than: datetime, now: datetime, reason: str) -> int:
        with self._e.begin() as c:
            res = c.execute(
                update(jobs)
                .where(jobs.c.state.in_(ACTIVE_JOB_STATES))
                .where(func.coalesce(jobs.c.started_at, jobs.c.created_at) < older_than)
                .values(state="FAILED", finished_at=now, error=reason)
            )
            return int(res.rowcount or 0)

    def purge(self, owner_id: str, older_than: datetime, keep_latest: int) -> int:
        return _purge(self._e, jobs, "id", owner_id, older_than, keep_latest,
                      ~jobs.c.state.in_(ACTIVE_JOB_STATES))  # fmt: skip

    def owners(self) -> Sequence[str]:
        return _owners(self._e, jobs)


class PgBacktestRunRepository:
    kind = POSTGRESQL_PERSISTENT

    def __init__(self, engine: Engine) -> None:
        self._e = engine

    def add(self, run: BacktestRun) -> None:
        with self._e.begin() as c:
            c.execute(
                backtest_runs.insert().values(
                    run_id=run.run_id,
                    owner_id=run.owner_id,
                    created_at=run.created_at,
                    status=run.status,
                    trust=run.trust,
                    sources=list(run.sources),
                    flags=list(run.flags),
                    view=dict(run.view),
                    record=dict(run.record),
                )
            )

    def get(self, run_id: str, owner_id: str) -> BacktestRun | None:
        if not owner_id:
            return None
        with self._e.connect() as c:
            r = c.execute(
                select(backtest_runs).where(
                    backtest_runs.c.run_id == run_id, backtest_runs.c.owner_id == owner_id
                )
            ).first()
        if r is None:
            return None
        m = r._mapping
        return BacktestRun(
            m["run_id"],
            m["owner_id"],
            m["created_at"],
            m["status"],
            m["trust"],
            tuple(m["sources"]),
            tuple(m["flags"]),
            MappingProxyType(dict(m["view"])),
            MappingProxyType(dict(m["record"])),
        )

    def purge(self, owner_id: str, older_than: datetime, keep_latest: int) -> int:
        return _purge(self._e, backtest_runs, "run_id", owner_id, older_than, keep_latest)

    def owners(self) -> Sequence[str]:
        return _owners(self._e, backtest_runs)


class PgRetentionStore:
    """P10-FIX-04: per-owner retention in ONE transaction (rows locked FOR UPDATE), with the
    same reference rules as the in-memory store (services.repositories.retention_victims)."""

    kind = POSTGRESQL_PERSISTENT

    def __init__(self, engine: Engine) -> None:
        self._e = engine

    def purge_owner(
        self, owner_id: str, older_than: datetime, keep_latest: int
    ) -> tuple[int, int, int]:
        with self._e.begin() as c:  # all three deletes commit together or not at all
            reps = [
                (r.id, r.created_at, r.kind, r.subject)
                for r in c.execute(
                    select(reports.c.id, reports.c.created_at, reports.c.kind, reports.c.subject)
                    .where(reports.c.owner_id == owner_id)
                    .with_for_update()
                )
            ]
            jbs = [
                (r.id, r.created_at, r.state, r.report_id)
                for r in c.execute(
                    select(jobs.c.id, jobs.c.created_at, jobs.c.state, jobs.c.report_id)
                    .where(jobs.c.owner_id == owner_id)
                    .with_for_update()
                )
            ]
            rns = [
                (r.run_id, r.created_at)
                for r in c.execute(
                    select(backtest_runs.c.run_id, backtest_runs.c.created_at)
                    .where(backtest_runs.c.owner_id == owner_id)
                    .with_for_update()
                )
            ]
            rep_v, job_v, run_v = retention_victims(reps, jbs, rns, older_than, keep_latest)
            if job_v:
                c.execute(delete(jobs).where(jobs.c.owner_id == owner_id, jobs.c.id.in_(job_v)))
            if rep_v:
                c.execute(
                    delete(reports).where(reports.c.owner_id == owner_id, reports.c.id.in_(rep_v))
                )
            if run_v:
                c.execute(
                    delete(backtest_runs).where(
                        backtest_runs.c.owner_id == owner_id, backtest_runs.c.run_id.in_(run_v)
                    )
                )
        return len(rep_v), len(job_v), len(run_v)

    def owners(self) -> Sequence[str]:
        return sorted({*_owners(self._e, reports), *_owners(self._e, jobs),
                       *_owners(self._e, backtest_runs)})  # fmt: skip
