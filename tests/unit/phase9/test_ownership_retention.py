"""WP10-3 / P9R-14: reports, jobs and back-test runs belong to their owner (strict isolation),
per-owner retention, job idempotency and start-up recovery of stale jobs. SYNTHETIC-TEST-DATA."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from types import MappingProxyType

import pytest
from fastapi.testclient import TestClient

from pqp.auth.models import Permission
from pqp.auth.service import create_user
from pqp.services.errors import NotFoundError
from pqp.services.repositories import (
    InMemoryBacktestRunRepository,
    InMemoryJobRepository,
    InMemoryReportRepository,
    JobRecord,
    ReportRecord,
    RetentionPolicy,
)
from pqp.services.scheduler import FAILED, QUEUED, RUNNING, JobOutcome, LocalScheduler
from tests.unit.phase9.conftest import CSRF, PASSWORD, login, make_client, make_container
from tests.unit.phase9.synthetic import DECISION_TIME, repositories
from tests.unit.phase9.test_api import BT

API = "/api/v1"


def two_users() -> tuple[TestClient, TestClient]:
    container = make_container(repositories())
    create_user(container.auth, "bob", PASSWORD, frozenset(Permission))
    alice, bob = make_client(container), make_client(container)
    login(alice)
    login(bob, "bob")
    return alice, bob


def test_owner_isolation_reports_jobs_and_backtests() -> None:
    alice, bob = two_users()
    rep = alice.post(f"{API}/reports", json={"kind": "risk", "subject": "portfolio"}, headers=CSRF)
    job = alice.post(f"{API}/jobs/watchlist-analysis", json={"watchlist_id": "core"}, headers=CSRF)
    run = alice.post(f"{API}/backtests", json=BT, headers=CSRF)
    rid, jid = rep.json()["data"]["id"], job.json()["data"]["id"]
    run_id = run.json()["data"]["run_id"]
    # the owner sees everything
    assert alice.get(f"{API}/reports/{rid}").status_code == 200
    assert alice.get(f"{API}/jobs/{jid}").status_code == 200
    assert alice.get(f"{API}/backtests/{run_id}").status_code == 200
    # another user: indistinguishable from "does not exist", and never listed
    for path in (f"/reports/{rid}", f"/jobs/{jid}", f"/backtests/{run_id}"):
        r = bob.get(API + path)
        assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND", path
    assert bob.get(f"{API}/reports").json()["data"] == []
    assert bob.get(f"{API}/jobs").json()["data"] == []
    assert len(alice.get(f"{API}/reports").json()["data"]) >= 2  # risk + the job's report
    # a back-test report over someone else's run is refused as well
    other = bob.post(f"{API}/reports", json={"kind": "backtest", "subject": run_id}, headers=CSRF)
    assert other.status_code == 404


def test_records_without_an_owner_are_visible_to_nobody() -> None:
    repo = InMemoryReportRepository()
    repo.add(ReportRecord("r1", "risk", "p", DECISION_TIME, "OK", "f", {}, "VERIFIED", ()))
    assert repo.get("r1", "") is None and repo.list("") == [] and repo.get("r1", "u1") is None


def _report(i: int, owner: str, age_days: int) -> ReportRecord:
    ts = DECISION_TIME - timedelta(days=age_days, seconds=i)
    return ReportRecord(f"{owner}-{i}", "risk", "p", ts, "OK", "f", {}, "VERIFIED", (), owner)


def test_retention_purges_only_the_owners_old_and_excess_items() -> None:
    repo = InMemoryReportRepository()
    for i in range(5):
        repo.add(_report(i, "a", age_days=1))
    repo.add(_report(9, "a", age_days=400))
    for i in range(3):
        repo.add(_report(i, "b", age_days=400))  # old, but another owner
    gone = repo.purge("a", DECISION_TIME - timedelta(days=180), keep_latest=3)
    assert gone == 3  # the 400-day-old one + the 2 oldest beyond the newest 3
    assert [r.id for r in repo.list("a")] == ["a-0", "a-1", "a-2"]
    assert len(repo.list("b")) == 3  # untouched


def test_maintenance_service_applies_the_policy_per_owner() -> None:
    from pqp.services.container import build_services

    policy = RetentionPolicy(max_age_days=30, max_items_per_owner=2)
    s = build_services(
        repositories(), auth_store="x", clock=lambda: DECISION_TIME, retention=policy
    )
    for i in range(4):
        s.repositories.reports.add(_report(i, "a", age_days=1))
    s.repositories.reports.add(_report(7, "b", age_days=1))
    out = {p.owner_id: p for p in s.maintenance.purge_all()}
    assert out["a"].reports == 2 and out["b"].reports == 0
    with pytest.raises(ValueError):
        s.maintenance.purge_owner("")
    with pytest.raises(ValueError):
        RetentionPolicy(max_age_days=0)


def test_job_idempotency_and_no_rerun_after_finish() -> None:
    calls: list[str] = []

    def ok(params: Mapping[str, str], owner_id: str) -> JobOutcome:
        calls.append(owner_id)
        return JobOutcome("r", "OK", "VERIFIED")

    sch = LocalScheduler(InMemoryJobRepository(), {"ok": ok}, lambda: DECISION_TIME)
    a1 = sch.submit("ok", {"w": "1"}, "a")
    a2 = sch.submit("ok", {"w": "1"}, "a")  # same request while active -> same job
    b1 = sch.submit("ok", {"w": "1"}, "b")  # other owner -> its own job
    assert a1.id == a2.id and b1.id != a1.id
    sch.run(a1.id, "a")
    sch.run(a1.id, "a")  # finished: never processed again
    assert calls == ["a"]
    a3 = sch.submit("ok", {"w": "1"}, "a")  # a NEW request after completion is a new job
    assert a3.id != a1.id and a3.state == QUEUED
    with pytest.raises(NotFoundError):
        sch.run(a1.id, "b")  # another owner cannot trigger it


def test_stale_jobs_are_failed_on_restart_and_never_rerun() -> None:
    repo = InMemoryJobRepository()
    old = DECISION_TIME - timedelta(hours=2)
    params: Mapping[str, str] = MappingProxyType({})
    repo.put(JobRecord("j1", "ok", params, RUNNING, old, started_at=old, owner_id="a"))
    repo.put(JobRecord("j2", "ok", params, QUEUED, old, owner_id="a"))
    repo.put(JobRecord("j3", "ok", params, RUNNING, DECISION_TIME, started_at=DECISION_TIME,
                       owner_id="a"))  # fmt: skip
    calls: list[str] = []

    def ok(params: Mapping[str, str], owner_id: str) -> JobOutcome:
        calls.append(owner_id)
        return JobOutcome(None, "OK", "VERIFIED")

    sch = LocalScheduler(repo, {"ok": ok}, lambda: DECISION_TIME)
    assert sch.recover_stale(DECISION_TIME - timedelta(minutes=30)) == 2
    j1, j2 = repo.get("j1", "a"), repo.get("j2", "a")
    assert j1 is not None and j2 is not None
    assert j1.state == j2.state == FAILED and "stale after restart" in (j1.error or "")
    assert sch.run("j1", "a").state == FAILED and calls == []  # never re-run
    j3 = repo.get("j3", "a")
    assert j3 is not None and j3.state == RUNNING  # recent: left alone


def test_runs_are_owner_scoped_in_the_repository() -> None:
    repo = InMemoryBacktestRunRepository()
    assert repo.get("x", "a") is None and repo.owners() == []
