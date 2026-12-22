"""P10-FIX-04: retention never leaves a dangling reference (job.report_id -> report,
backtest report.subject -> run), never touches another owner or an active job, and is atomic
(a failure part-way rolls everything back). In-memory and PostgreSQL stores."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from types import MappingProxyType

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from pqp.persistence.records import (
    PgBacktestRunRepository,
    PgJobRepository,
    PgReportRepository,
    PgRetentionStore,
)
from pqp.services.repositories import (
    BacktestRun,
    InMemoryBacktestRunRepository,
    InMemoryJobRepository,
    InMemoryReportRepository,
    InMemoryRetentionStore,
    JobRecord,
    ReportRecord,
    retention_victims,
)
from tests.unit.phase9.synthetic import DECISION_TIME

NOW = DECISION_TIME
OLD = NOW - timedelta(days=400)
CUTOFF = NOW - timedelta(days=180)
P: Mapping[str, str] = MappingProxyType({})


def rep(i: str, owner: str, when: object, kind: str = "risk", subject: str = "p") -> ReportRecord:
    return ReportRecord(i, kind, subject, when, "OK", "f" * 64, {}, "VERIFIED", (), owner)  # type: ignore[arg-type]


def job(
    i: str, owner: str, when: object, state: str = "SUCCEEDED", report: str | None = None
) -> JobRecord:
    return JobRecord(i, "k", P, state, when, report_id=report, owner_id=owner)  # type: ignore[arg-type]


def run(i: str, owner: str, when: object) -> BacktestRun:
    return BacktestRun(i, owner, when, "OK", "VERIFIED", (), (), {}, {})  # type: ignore[arg-type]


def scenario() -> tuple[list[ReportRecord], list[JobRecord], list[BacktestRun]]:
    reports = [
        rep("r_old_free", "a", OLD),  # old, unreferenced -> purged
        rep("r_old_by_job", "a", OLD),  # old, but a KEPT job references it -> kept
        rep("r_bt_new", "a", NOW, "backtest", "run_old"),  # kept report references an old run
        rep("r_b", "b", OLD),  # another owner -> untouched when purging "a"
    ]
    jobs = [
        job("j_new", "a", NOW, report="r_old_by_job"),  # recent -> kept -> protects its report
        job("j_old", "a", OLD, report="r_old_free"),  # old finished -> purged (with its report)
        job("j_running", "a", OLD, state="RUNNING"),  # active -> never purged
    ]
    runs = [run("run_old", "a", OLD), run("run_old_free", "a", OLD), run("run_b", "b", OLD)]
    return reports, jobs, runs


def test_pure_rule_keeps_every_referenced_record() -> None:
    reports, jobs, runs = scenario()
    a = lambda xs: [x for x in xs if x.owner_id == "a"]  # noqa: E731
    rep_v, job_v, run_v = retention_victims(
        [(r.id, r.created_at, r.kind, r.subject) for r in a(reports)],
        [(j.id, j.created_at, j.state, j.report_id) for j in a(jobs)],
        [(r.run_id, r.created_at) for r in a(runs)],
        CUTOFF,
        keep_latest=100,
    )
    assert rep_v == {"r_old_free"} and job_v == {"j_old"} and run_v == {"run_old_free"}


def _check_after(reports: set[str], jobs: dict[str, str | None], runs: set[str]) -> None:
    # every kept job's report exists; every kept backtest report's run exists
    assert all(rid is None or rid in reports for rid in jobs.values())
    assert "r_bt_new" not in reports or "run_old" in runs
    assert reports == {"r_old_by_job", "r_bt_new", "r_b"}
    assert set(jobs) == {"j_new", "j_running"}
    assert runs == {"run_old", "run_b"}


def test_in_memory_store_preserves_references_and_other_owners() -> None:
    reports, jobs, runs = scenario()
    rr, jr, br = (
        InMemoryReportRepository(),
        InMemoryJobRepository(),
        InMemoryBacktestRunRepository(),
    )
    for r in reports:
        rr.add(r)
    for j in jobs:
        jr.put(j)
    for b in runs:
        br.add(b)
    store = InMemoryRetentionStore(rr, jr, br)
    assert store.purge_owner("a", CUTOFF, 100) == (1, 1, 1)
    _check_after(
        {r.id for o in ("a", "b") for r in rr.list(o)},
        {j.id: j.report_id for j in jr.list("a")},
        {i for i in ("run_old", "run_old_free", "run_b")
         if br.get(i, "a") is not None or br.get(i, "b") is not None},
    )  # fmt: skip


def _seed_pg(engine: Engine) -> None:
    with engine.begin() as c:
        for u in ("a", "b"):
            c.execute(text("INSERT INTO auth.users (user_id, username, username_canonical,"
                           " password_hash, permissions, created_at) VALUES (:u, :u, :u, 'h', '{}',"
                           " now())"), {"u": u})  # fmt: skip
    reports, jobs, runs = scenario()
    for r in reports:
        PgReportRepository(engine).add(r)
    for j in jobs:
        PgJobRepository(engine).put(j)
    for b in runs:
        PgBacktestRunRepository(engine).add(b)


def _pg_state(engine: Engine) -> tuple[set[str], dict[str, str | None], set[str]]:
    with engine.connect() as c:
        reps = {r[0] for r in c.execute(text("SELECT id FROM app.reports"))}
        jbs = {
            r[0]: r[1]
            for r in c.execute(text("SELECT id, report_id FROM app.jobs WHERE owner_id='a'"))
        }
        rns = {r[0] for r in c.execute(text("SELECT run_id FROM app.backtest_runs"))}
    return reps, jbs, rns


@pytest.mark.ephemeral_pg
def test_pg_store_preserves_references_and_other_owners(engine: Engine) -> None:
    _seed_pg(engine)
    assert PgRetentionStore(engine).purge_owner("a", CUTOFF, 100) == (1, 1, 1)
    _check_after(*_pg_state(engine))


@pytest.mark.ephemeral_pg
def test_pg_store_is_atomic_when_a_delete_fails(engine: Engine) -> None:
    """A failure while deleting runs (after jobs and reports were deleted in the same
    transaction) rolls everything back: nothing is half-purged."""
    _seed_pg(engine)
    before = _pg_state(engine)
    with engine.begin() as c:
        c.execute(text("CREATE FUNCTION app.zz_fail() RETURNS trigger LANGUAGE plpgsql AS"
                       " $$ BEGIN RAISE EXCEPTION 'injected failure'; END $$"))  # fmt: skip
        c.execute(text("CREATE TRIGGER zz_fail BEFORE DELETE ON app.backtest_runs"
                       " FOR EACH ROW EXECUTE FUNCTION app.zz_fail()"))  # fmt: skip
    with pytest.raises(DBAPIError, match="injected failure"):
        PgRetentionStore(engine).purge_owner("a", CUTOFF, 100)
    assert _pg_state(engine) == before


@pytest.mark.ephemeral_pg
def test_pg_store_keep_latest_limit_respects_references(engine: Engine) -> None:
    _seed_pg(engine)
    # keep only the newest 1 per kind: the referenced old report / run must still survive
    PgRetentionStore(engine).purge_owner("a", NOW - timedelta(days=1), 1)
    reps, jbs, rns = _pg_state(engine)
    assert all(rid is None or rid in reps for rid in jbs.values())
    assert "j_running" in jbs  # active never purged
    assert "r_b" in reps and "run_b" in rns  # other owner untouched
