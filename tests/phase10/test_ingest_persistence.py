"""Phase 3D-P (2026-12-12): persistent ingestion state on THROW-AWAY PostgreSQL clusters (never
pqp / pqp_test). Migration ingest_0001 up / down / up, schema = models, append-only history, the
SAME task-store contract for the in-memory and PostgreSQL stores, and the 20 recovery scenarios
of the directive (WP3DP-08). SYNTHETIC tasks only."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import DBAPIError, OperationalError

from pqp.core.enums import AssetType, VerificationStatus
from pqp.market_data.persistence.ingest_pg import (
    PgHealthEventLog,
    PgHealthSnapshots,
    PgNewsStore,
    PgRestartLedger,
    PgTaskStore,
)
from pqp.market_data.providers.base import SymbolRef
from pqp.market_data.realtime.events import HealthEvent, HealthEventKind
from pqp.market_data.realtime.health import AlertKind, ProviderHealthBook, Watchdog
from pqp.market_data.realtime.restart import RestartOutcome
from pqp.market_data.realtime.task_store import (
    InMemoryTaskStore,
    LeaseLost,
    TaskStore,
    TaskWorker,
    task_spec,
)
from pqp.market_data.realtime.tasks import (
    IngestionOrchestrator,
    IngestionTask,
    InvalidTaskTransition,
    TaskState,
)
from pqp.ops import appdb, ingestdb
from pqp.ops.ephemeral_pg import EphemeralPostgres
from pqp.storage.ingest_models import TABLES
from tests.fakes.streams import Clock, FakeSource

pytestmark = pytest.mark.ephemeral_pg
T0 = datetime(2026, 12, 12, 15, tzinfo=UTC)
LEASE = timedelta(minutes=5)


def ref(sym: str, iid: int) -> SymbolRef:
    return SymbolRef(instrument_id=iid, vendor_symbol=sym, asset_type=AssetType.STOCK,
                     verification=VerificationStatus.UNVERIFIED)  # fmt: skip


def spec(n: int = 1, key: str | None = None) -> dict[str, Any]:
    t = IngestionTask(f"t{n}", "fake_quotes", (ref(f"S{n}", n),), "1d",
                      (T0 - timedelta(days=5), T0))  # fmt: skip
    return task_spec(t, key=key)


@pytest.fixture
def ingest_engine(engine: Engine) -> Engine:
    """The app database of the phase10 fixture + the ingest_0001 proposal applied."""
    assert ingestdb.init(engine) is True
    return engine


@pytest.fixture(params=["memory", "postgresql"])
def store(request: pytest.FixtureRequest) -> Iterator[TaskStore]:
    if request.param == "memory":
        yield InMemoryTaskStore()
    else:
        yield PgTaskStore(request.getfixturevalue("ingest_engine"))


# ---- migration -----------------------------------------------------------------------------


def test_migration_up_down_up_and_schema_matches_models(engine: Engine) -> None:
    assert ingestdb.current_revision(engine) is None
    assert ingestdb.init(engine) is True and ingestdb.init(engine) is False  # idempotent
    insp = inspect(engine)
    for t in TABLES:
        cols = {c["name"] for c in insp.get_columns(t.name, schema="ingest")}
        assert cols == {c.name for c in t.columns}, t.name
    assert appdb.current_revision(engine) == "app_0001"  # the auth / app branch is untouched
    ingestdb.downgrade(engine)
    assert "ingest" not in insp.get_schema_names() or ingestdb.current_revision(engine) is None
    assert appdb.current_revision(engine) == "app_0001"
    assert ingestdb.init(engine) is True


def test_downgrade_refuses_while_history_exists(ingest_engine: Engine) -> None:
    PgTaskStore(ingest_engine).submit(spec(), created_by="test", max_attempts=3, now=T0)
    with pytest.raises(appdb.AppDbError, match="contains data"):
        ingestdb.downgrade(ingest_engine)


def test_cli_refuses_forbidden_databases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(appdb.ENV_VAR, "postgresql+psycopg://u@/pqp?host=/tmp/x")
    monkeypatch.setenv(appdb.EXPECTED_ENV, "pqp")
    assert ingestdb.main(["status"]) == 1


@pytest.mark.parametrize("table", ["provider_health_events", "provider_health_snapshots",
                                   "watchdog_events", "recovery_records"])  # fmt: skip
def test_history_tables_are_append_only(ingest_engine: Engine, table: str) -> None:
    s = PgTaskStore(ingest_engine)
    s.submit(spec(1), created_by="t", max_attempts=1, now=T0)
    s.claim("w", "b", T0, LEASE)
    s.reclaim_expired("b", T0 + LEASE + timedelta(seconds=1))  # -> a recovery record
    PgRestartLedger(ingest_engine, "b").record_restart("runner:p", T0, "x")  # watchdog event
    PgHealthEventLog(ingest_engine).publish_health(
        HealthEvent(provider="p", origin="o", seq=1, kind=HealthEventKind.CONNECTED, at=T0)
    )
    PgHealthSnapshots(ingest_engine).write(
        {"provider": "p", "status": "UNKNOWN", "conditions": [], "metrics": {}}, T0, LEASE
    )
    with ingest_engine.connect() as c:  # the row-level trigger needs a row to fire on
        assert c.execute(text(f"SELECT count(*) FROM ingest.{table}")).scalar_one() >= 1
    with ingest_engine.begin() as c, pytest.raises(DBAPIError, match="append-only"):
        c.execute(
            text(
                f"UPDATE ingest.{table} SET occurred_at = occurred_at"
                if table != "provider_health_snapshots"
                else "UPDATE ingest.provider_health_snapshots SET status = status"
            )
        )
    with ingest_engine.begin() as c, pytest.raises(DBAPIError, match="append-only"):
        c.execute(text(f"DELETE FROM ingest.{table}"))
    with ingest_engine.begin() as c, pytest.raises(DBAPIError, match="append-only"):
        c.execute(text(f"TRUNCATE ingest.{table}"))


def test_database_constraints_reject_inconsistent_rows(ingest_engine: Engine) -> None:
    with ingest_engine.begin() as c, pytest.raises(DBAPIError, match="ck_tasks_lease"):
        c.execute(text("INSERT INTO ingest.tasks (task_id, idempotency_key, provider, timeframe,"
                       " instruments, state, attempts, max_attempts, next_attempt_at,"
                       " created_by, created_at, updated_at) VALUES ('x','k','p','1d','[]',"
                       " 'RUNNING', 1, 3, now(), 't', now(), now())"))  # fmt: skip


# ---- the same contract for both stores --------------------------------------------------------


def test_contract_submit_is_idempotent_and_claim_is_exclusive(store: TaskStore) -> None:
    a = store.submit(spec(1), created_by="t", max_attempts=3, now=T0)
    b = store.submit(spec(1), created_by="t", max_attempts=3, now=T0)  # (7) duplicate submit
    assert a.task_id == b.task_id
    (c1,) = store.claim("w1", "boot1", T0, LEASE)
    assert store.claim("w2", "boot1", T0, LEASE) == []
    assert c1.task.state is TaskState.RUNNING and c1.attempt == 1


def test_contract_complete_once_and_only_with_the_lease(store: TaskStore) -> None:
    store.submit(spec(1), created_by="t", max_attempts=3, now=T0)
    (c,) = store.claim("w1", "b", T0, LEASE)
    done = store.complete(c, TaskState.COMPLETED, T0, summary={"n": 1})
    assert done.state is TaskState.COMPLETED and done.lease_owner is None
    with pytest.raises(LeaseLost):  # (5) crash after commit: a retried commit is refused
        store.complete(c, TaskState.COMPLETED, T0)


@pytest.mark.parametrize("bad", [TaskState.PENDING, TaskState.RUNNING])
def test_contract_illegal_transitions(store: TaskStore, bad: TaskState) -> None:  # (18)
    store.submit(spec(1), created_by="t", max_attempts=3, now=T0)
    (c,) = store.claim("w1", "b", T0, LEASE)
    with pytest.raises(InvalidTaskTransition):
        store.complete(c, bad, T0)
    with pytest.raises(ValueError):
        store.submit(spec(2), created_by="t", max_attempts=0, now=T0)


def test_contract_failed_attempts_retry_with_backoff_then_stop(store: TaskStore) -> None:  # (14)
    store.submit(spec(1), created_by="t", max_attempts=2, now=T0)
    (c,) = store.claim("w", "b", T0, LEASE)
    t = store.complete(c, TaskState.FAILED, T0, error="x", retry_after=timedelta(minutes=1))
    assert t.state is TaskState.PENDING and t.next_attempt_at == T0 + timedelta(minutes=1)
    assert store.claim("w", "b", T0, LEASE) == []  # not before the backoff
    (c2,) = store.claim("w", "b", T0 + timedelta(minutes=2), LEASE)
    t = store.complete(c2, TaskState.FAILED, T0, retry_after=timedelta(minutes=1))
    assert t.state is TaskState.FAILED and t.attempts == 2  # max reached: no infinite retry


def test_contract_old_attempt_of_the_same_worker_cannot_commit(store: TaskStore) -> None:
    store.submit(spec(1), created_by="t", max_attempts=3, now=T0)
    (old,) = store.claim("w1", "b1", T0, LEASE)
    store.reclaim_expired("b2", T0 + LEASE + timedelta(seconds=1))
    (new,) = store.claim("w1", "b2", T0 + timedelta(hours=1), LEASE)  # same worker id again
    with pytest.raises(LeaseLost):  # the first attempt's late result is refused
        store.complete(old, TaskState.COMPLETED, T0 + timedelta(hours=1))
    assert store.complete(new, TaskState.COMPLETED, T0 + timedelta(hours=1)).attempts == 2


def test_contract_reclaim_and_cancel(store: TaskStore) -> None:  # (2) (12) (13)
    store.submit(spec(1), created_by="t", max_attempts=1, now=T0)
    store.submit(spec(2), created_by="t", max_attempts=3, now=T0)
    store.submit(spec(3), created_by="t", max_attempts=3, now=T0)
    claims = store.claim("w-crashed", "boot1", T0, LEASE, limit=3)
    assert len(claims) == 3
    store.request_cancel(claims[2].task.task_id, T0)
    recs = store.reclaim_expired("boot2", T0 + LEASE + timedelta(seconds=1))
    by = {r.task_id: r.action for r in recs}
    assert sorted(by.values()) == ["CANCELLED", "FAILED_ABANDONED", "RECLAIMED"]
    pend = store.submit(spec(4), created_by="t", max_attempts=3, now=T0)
    assert store.request_cancel(pend.task_id, T0).state is TaskState.CANCELLED  # type: ignore[union-attr]
    later = store.claim("w2", "boot2", T0 + timedelta(hours=1), LEASE, limit=10)
    assert [c.task.task_id for c in later] == [claims[1].task.task_id]  # only the reclaimed one
    with pytest.raises(LeaseLost):  # the crashed worker can never commit late
        store.complete(claims[1], TaskState.COMPLETED, T0 + timedelta(hours=1))


# ---- recovery scenarios that need a real database --------------------------------------------


def test_r01_task_survives_a_process_restart(ingest_engine: Engine) -> None:
    PgTaskStore(ingest_engine).submit(spec(1), created_by="proc-1", max_attempts=3, now=T0)
    restarted = PgTaskStore(ingest_engine)  # a new process: only the database is shared
    (c,) = restarted.claim("w", "boot2", T0, LEASE)
    assert c.task.created_by == "proc-1"


def test_r03_04_crash_during_collection_or_before_commit_leaves_it_reclaimable(
    ingest_engine: Engine,
) -> None:
    s = PgTaskStore(ingest_engine)
    s.submit(spec(1), created_by="t", max_attempts=3, now=T0)
    (c,) = s.claim("w", "b1", T0, LEASE)
    assert s.renew(c, T0 + timedelta(minutes=4), LEASE)  # still collecting
    # (4) the commit transaction dies: injected failure inside complete() -> nothing committed
    with ingest_engine.begin() as conn:
        conn.execute(
            text(
                "CREATE FUNCTION ingest.zz_fail() RETURNS trigger LANGUAGE plpgsql AS"
                " $$ BEGIN RAISE EXCEPTION 'injected commit failure'; END $$"
            )
        )
        conn.execute(text("CREATE TRIGGER zz_fail BEFORE UPDATE ON ingest.runs FOR EACH ROW"
                          " EXECUTE FUNCTION ingest.zz_fail()"))  # fmt: skip
    with pytest.raises(DBAPIError, match="injected commit failure"):
        s.complete(c, TaskState.COMPLETED, T0 + timedelta(minutes=5))
    t = s.get(c.task.task_id)
    assert t is not None and t.state is TaskState.RUNNING  # (14) task + run rolled back together
    assert s.runs_of(c.task.task_id)[0]["outcome"] is None
    with ingest_engine.begin() as conn:
        conn.execute(text("DROP TRIGGER zz_fail ON ingest.runs"))
    recs = s.reclaim_expired("b2", T0 + timedelta(minutes=10))
    assert [r.action for r in recs] == ["RECLAIMED"]
    assert s.runs_of(c.task.task_id)[0]["outcome"] == "ABANDONED"


def test_r06_16_concurrent_workers_never_share_a_task(ingest_engine: Engine) -> None:
    s = PgTaskStore(ingest_engine)
    for i in range(30):
        s.submit(spec(i), created_by="t", max_attempts=3, now=T0)
    barrier, got, lock = threading.Barrier(6), [], threading.Lock()

    def worker(n: int) -> None:
        mine = PgTaskStore(ingest_engine)
        barrier.wait()
        while claims := mine.claim(f"w{n}", "b", T0, LEASE, limit=2):
            for c in claims:
                mine.complete(c, TaskState.COMPLETED, T0)
                with lock:
                    got.append(c.task.task_id)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(60)
    assert len(got) == 30 and len(set(got)) == 30  # every task exactly once
    with ingest_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM ingest.runs")).scalar_one() == 30


def test_r08_health_events_survive_restart_and_duplicates_are_ignored(
    ingest_engine: Engine,
) -> None:
    log1 = PgHealthEventLog(ingest_engine)
    ev = HealthEvent(provider="p", origin="stream#1", seq=1, kind=HealthEventKind.DISCONNECTED,
                     at=T0)  # fmt: skip
    assert log1.publish_health(ev) is True
    assert PgHealthEventLog(ingest_engine).publish_health(ev) is False  # after a restart: dup
    with ingest_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM ingest.provider_health_events")
                            ).scalar_one() == 1  # fmt: skip


def test_r09_restart_limit_holds_across_processes(ingest_engine: Engine) -> None:
    PgRestartLedger(ingest_engine, "boot1").record_restart("runner:p", T0, "heartbeat lost")
    PgRestartLedger(ingest_engine, "boot1").record_restart("runner:p", T0 + timedelta(minutes=1),
                                                           "heartbeat lost")  # fmt: skip
    clock = Clock(T0 + timedelta(minutes=2))
    restarted: list[str] = []

    async def restart(worker: str) -> None:
        restarted.append(worker)

    wd = Watchdog(ProviderHealthBook(clock=clock), clock=clock, max_restarts=2,
                  heartbeat_timeout=timedelta(seconds=30), restart_worker=restart,
                  ledger=PgRestartLedger(ingest_engine, "boot2"))  # a NEW process  # fmt: skip
    wd.register_worker("runner:p")
    clock.advance(seconds=31)
    kinds = [a.kind for a in asyncio.run(wd.check())]
    assert AlertKind.RESTART_LIMIT_REACHED in kinds and restarted == []


def test_r10_11_19_database_outage_fails_closed_then_recovers() -> None:
    pg = EphemeralPostgres().start()
    try:
        e = appdb.app_engine(pg.url)
        appdb.init(e)
        ingestdb.init(e)
        store, ledger = PgTaskStore(e), PgRestartLedger(e, "boot")
        store.submit(spec(1), created_by="t", max_attempts=3, now=T0)
        pg.stop(remove=False)  # (10) database temporarily unavailable
        with pytest.raises(OperationalError):  # never reported as "no tasks"
            store.claim("w", "b", T0, LEASE)
        with pytest.raises(OperationalError):  # (19) the restart record cannot be written
            ledger.record_restart("runner:p", T0, "x")
        from pqp.market_data.realtime.engine import IngestionEngine
        from pqp.market_data.realtime.restart import RunnerSupervisor

        sup = RunnerSupervisor(IngestionEngine(), ledger)
        sup.engine.runners["p"] = object()  # type: ignore[assignment]
        outcome = asyncio.run(sup.restart("p"))
        assert outcome is RestartOutcome.REFUSED_LEDGER_UNAVAILABLE  # fail closed: no restart
        pg.start()  # (11) database back
        e.dispose()
        (c,) = store.claim("w", "b", T0, LEASE)
        assert c.task.task_id == "t1"
        e.dispose()
    finally:
        pg.stop()


def test_r15_history_is_complete_and_never_shrinks(ingest_engine: Engine) -> None:
    s = PgTaskStore(ingest_engine)
    s.submit(spec(1), created_by="t", max_attempts=3, now=T0)
    for i in range(2):
        assert len(s.claim("w", f"b{i}", T0 + timedelta(hours=i), LEASE)) == 1
        s.reclaim_expired(f"b{i}", T0 + timedelta(hours=i) + LEASE + timedelta(seconds=1))
    assert [r["outcome"] for r in s.runs_of("t1")] == ["ABANDONED", "ABANDONED"]
    assert len(s.recovery_records()) == 2
    with ingest_engine.begin() as conn, pytest.raises(DBAPIError, match="append-only"):
        conn.execute(text("DELETE FROM ingest.runs"))


def test_r20_crash_during_recovery_rolls_back_and_can_be_repeated(ingest_engine: Engine) -> None:
    s = PgTaskStore(ingest_engine)
    s.submit(spec(1), created_by="t", max_attempts=3, now=T0)
    s.claim("w", "b1", T0, LEASE)
    with ingest_engine.begin() as conn:
        conn.execute(
            text(
                "CREATE FUNCTION ingest.zz_fail2() RETURNS trigger LANGUAGE plpgsql AS"
                " $$ BEGIN RAISE EXCEPTION 'crash during recovery'; END $$"
            )
        )
        conn.execute(text("CREATE TRIGGER zz_fail2 BEFORE INSERT ON ingest.recovery_records"
                          " FOR EACH ROW EXECUTE FUNCTION ingest.zz_fail2()"))  # fmt: skip
    later = T0 + LEASE + timedelta(seconds=1)
    with pytest.raises(DBAPIError, match="crash during recovery"):
        s.reclaim_expired("b2", later)
    assert s.get("t1").state is TaskState.RUNNING  # type: ignore[union-attr]  # nothing half-done
    with ingest_engine.begin() as conn:
        conn.execute(text("DROP TRIGGER zz_fail2 ON ingest.recovery_records"))
    assert [r.action for r in s.reclaim_expired("b3", later)] == ["RECLAIMED"]


def test_r17_worker_runs_stored_tasks_through_the_orchestrator(ingest_engine: Engine) -> None:
    clock = Clock(T0)
    src = FakeSource("fake_quotes", clock)
    s = PgTaskStore(ingest_engine)
    quote_task = IngestionTask("t1", "fake_quotes", (ref("AAPL", 1),))  # QUOTE timeframe
    s.submit(task_spec(quote_task), created_by="t", max_attempts=3, now=T0)
    orch = IngestionOrchestrator({"fake_quotes": src}, clock=clock)
    w = TaskWorker(s, orch, "w1", "boot1", clock=clock)
    assert asyncio.run(w.run_once()) == 1 and asyncio.run(w.run_once()) == 0
    t = s.get("t1")
    assert t is not None and t.state is TaskState.COMPLETED
    summary = s.runs_of("t1")[0]["fetch_summary"]
    assert summary["records"] and summary["run_id"] == "t1@1#1"


def test_health_snapshot_expires_instead_of_staying_healthy(ingest_engine: Engine) -> None:
    snaps = PgHealthSnapshots(ingest_engine)
    snaps.write({"provider": "p", "status": "HEALTHY", "conditions": [], "metrics": {}}, T0,
                timedelta(minutes=5))  # fmt: skip
    assert snaps.current("p", T0 + timedelta(minutes=1))["status"] == "HEALTHY"
    stale = snaps.current("p", T0 + timedelta(hours=1))
    assert stale["status"] == "UNKNOWN" and stale["reason"] == "SNAPSHOT_EXPIRED"


def test_pg_news_store_matches_the_in_memory_rules(ingest_engine: Engine) -> None:
    from tests.unit.p3e.test_news import art

    pg = PgNewsStore(ingest_engine)
    assert pg.add_many([art("yahoo", "1")]).added == 1
    r = pg.add_many(
        [
            art("yahoo", "1"),
            art("fmp", "9", url="https://www.example.com/a/?utm_x=1"),
            art("av", "7", url="https://o.com/x", headline="NVIDIA unveils new AI chip!"),
        ]
    )
    assert (r.duplicates, r.linked, r.added) == (1, 2, 0) and len(pg) == 3
    assert [a.provider for a in pg.latest()] == ["yahoo"]
    assert len(pg.latest(symbol="NVDA", primary_only=False)) == 3
    restarted = PgNewsStore(ingest_engine)  # persists across a process restart
    assert len(restarted) == 3


# ---- the persistent mode of the live hub (runtime wiring) -------------------------------------


def test_persistent_mode_is_explicit_and_needs_the_schema(engine: Engine) -> None:
    from pqp.core.errors import ConfigurationError
    from pqp.runtime import data_sources as ds
    from tests.unit.p3e.test_live_runtime import empty_settings

    env = {"PQP_DATA_SOURCES": "yahoo", "PQP_INGESTION_MODE": "persistent"}
    with pytest.raises(ConfigurationError, match="needs the application database"):
        ds.build_live_hub(empty_settings(), env)
    with pytest.raises(ConfigurationError, match="ingest schema is missing"):
        ds.build_live_hub(empty_settings(), env, app_engine=engine)  # never applied implicitly
    with pytest.raises(ConfigurationError, match="memory' or 'persistent"):
        ds.build_live_hub(empty_settings(), {**env, "PQP_INGESTION_MODE": "redis"})


def test_persistent_hub_survives_a_restart(ingest_engine: Engine) -> None:
    from pqp.market_data.live import HubConfig, LiveDataHub
    from pqp.market_data.news.collector import NewsCollector
    from pqp.market_data.news.store import InMemoryNewsStore
    from pqp.market_data.providers.news_yahoo import YahooNewsProvider
    from pqp.runtime.data_sources import build_persistence
    from tests.unit.p3d.helpers import until
    from tests.unit.p3e.test_news import Ticker, yahoo_item

    clock = Clock(T0)

    def hub() -> LiveDataHub:
        src = FakeSource("fake_quotes", clock)
        news = NewsCollector([YahooNewsProvider(ticker_factory=lambda s: Ticker([yahoo_item(s)]),
                                                clock=clock)],
                             InMemoryNewsStore(), lambda: ["SPY"], clock=clock)  # fmt: skip
        return LiveDataHub(
            HubConfig(watchlist=[ref("AAPL", 1)], quote_interval_s=0.05),
            quotes=src,
            bars=src,
            news=news,  # type: ignore[arg-type]
            persistence=build_persistence(ingest_engine, clock),
            clock=clock,
        )

    async def first() -> LiveDataHub:
        h = hub()
        await h.start()
        await until(lambda: len(h.news_store) == 1 and h.bars_cache, timeout=10)
        await h._snapshot_health()
        await h.stop()
        return h

    h1 = asyncio.run(first())
    assert h1.mode == "PERSISTENT" and h1.sources()["persistence"]["recoverability"].startswith(
        "VERIFIED_ON_ISOLATED"
    )
    store = PgTaskStore(ingest_engine)
    (task,) = store.list_tasks()
    assert task.created_by == "live-hub" and task.state in (
        TaskState.COMPLETED,
        TaskState.PARTIAL,
        TaskState.FAILED,
        TaskState.PENDING,
    )
    # a lease left behind by a crashed process is reclaimed by the next start
    store.submit(spec(9), created_by="crashed", max_attempts=3, now=T0)
    store.claim("dead-worker", "old-boot", T0, timedelta(seconds=1))
    clock.advance(minutes=1)

    async def second() -> LiveDataHub:
        h = hub()
        await h.start()
        await h.stop()
        return h

    h2 = asyncio.run(second())
    assert [r.action for r in h2.recovered] == ["RECLAIMED"]
    assert len(PgNewsStore(ingest_engine)) == 1  # news kept across the restart
    with ingest_engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM ingest.provider_health_snapshots")
                         ).scalar_one() >= 1  # fmt: skip


def test_news_failover_events_are_audited_in_the_append_only_watchdog_table(
    ingest_engine: Engine,
) -> None:
    """A FAILOVER and the FAILBACK are written as audit rows (persistent mode) and survive the
    process; the controlled doubles prove the logic only (FAILOVER_NOT_VERIFIED for real)."""
    from sqlalchemy import text

    from pqp.market_data.live import HubConfig, LiveDataHub
    from pqp.market_data.news.collector import COOLDOWN, NewsCollector
    from pqp.market_data.news.store import InMemoryNewsStore
    from pqp.market_data.providers.errors import RateLimitedError
    from pqp.runtime.data_sources import build_persistence
    from tests.unit.p3e.test_news_failover import Scripted

    clock = Clock(T0)
    primary = Scripted("primary", [RateLimitedError("primary", "quota")])
    news = NewsCollector([primary, Scripted("secondary")], InMemoryNewsStore(),  # type: ignore[list-item]
                         lambda: ["NVDA"], clock=clock, chain=["primary", "secondary"])  # fmt: skip
    LiveDataHub(HubConfig(watchlist=[]), news=news,
                persistence=build_persistence(ingest_engine, clock), clock=clock)  # fmt: skip
    asyncio.run(news.collect())
    clock.advance(seconds=COOLDOWN.total_seconds() + 1)
    asyncio.run(news.collect())
    with ingest_engine.connect() as c:
        rows = c.execute(text("SELECT kind, subject, severity FROM ingest.watchdog_events "
                              "WHERE kind LIKE 'NEWS_%' ORDER BY event_id")).all()  # fmt: skip
    assert [tuple(r) for r in rows] == [
        ("NEWS_FAILOVER", "news:primary->secondary", "WARNING"),
        ("NEWS_FAILBACK", "news:secondary->primary", "INFO"),
    ]
