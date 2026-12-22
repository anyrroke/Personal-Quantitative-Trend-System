# ruff: noqa: E501 - long SQL literals
"""Guarded adjusted-status apply / rollback and lock concurrency, on the *_test database.

Each test starts from a freshly migrated test database with the migration 0004 objects
installed (proposal SQL, committed to the TEST database only) and data ingested through
the real HistoryService + scripted Yahoo. All prices are fabricated test inputs.
"""

import asyncio
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from pqp.core.config import Settings
from pqp.core.enums import AssetType, Interval, VerificationStatus
from pqp.core.models import InstrumentSpec, MappingSpec
from pqp.instruments import InstrumentRegistry
from pqp.market_data.history import maintenance as mt
from pqp.market_data.history.maintenance import (
    ExpectedCounts,
    MaintenanceError,
    adjusted_status_plan,
    apply_adjusted_statuses,
    rollback_adjusted_statuses,
)
from pqp.market_data.history.service import HistoryService, Mode, Outcome
from pqp.market_data.providers.config import ProviderConfig, ProvidersConfig, RetryPolicy
from pqp.market_data.providers.registry import ProviderRegistry
from pqp.storage import create_db_engine, session_factory
from pqp.storage.locks import MD_BARS_WRITE_LOCK, LockNotAcquiredError
from tests.fakes.yahoo import daily_frame
from tests.integration import history_fakes
from tests.integration.conftest import ROOT, alembic_config, reset_database

pytestmark = pytest.mark.integration

UPGRADE = (ROOT / "docs/migrations/0004/upgrade.sql").read_text()
SESSIONS = (date(2026, 10, 1), date(2026, 11, 6))  # 27 NYSE sessions
START = datetime(2026, 10, 1, tzinfo=UTC)
EXPECTED = ExpectedCounts(total=54, valid=53, suspect=1, invalid=0, unchecked=0)


@dataclass
class Env:
    engine: Engine
    factory: sessionmaker[Session]
    ids: dict[str, int]


def build_service(factory: sessionmaker[Session], **kw: Any) -> HistoryService:
    cfg = ProviderConfig(
        code="yfinance",
        enabled=True,
        adapter="tests.integration.history_fakes:ScriptedYahoo",
        retry=RetryPolicy(max_attempts=1),
    )
    registry = ProviderRegistry(
        ProvidersConfig(providers={"yfinance": cfg}), Settings(_env_file=None)
    )  # type: ignore[call-arg]

    async def no_sleep(_: float) -> None:
        return None

    return HistoryService(
        factory, registry, clock=lambda: history_fakes.CLOCK["now"], sleep=no_sleep, **kw
    )


def ingest(env: Env, **kw: Any) -> Any:
    return asyncio.run(
        build_service(env.factory, **kw).run(
            [env.ids["ZZSTK"], env.ids["ZZETF"]], Interval.D1, mode=Mode.FULL, start=START
        )
    )


@pytest.fixture
def env(test_db_url: str) -> Iterator[Env]:
    engine = create_db_engine(test_db_url)
    reset_database(engine)
    command.upgrade(alembic_config(test_db_url), "head")
    # 0004 proposal objects, TEST database only (committed there)
    with engine.begin() as c, c.connection.dbapi_connection.cursor() as cur:  # type: ignore[union-attr]
        cur.execute(UPGRADE)
    factory = session_factory(engine)
    ids: dict[str, int] = {}
    with factory() as s:
        reg = InstrumentRegistry(s, actor="pytest")
        for sym, at in (("ZZSTK", AssetType.STOCK), ("ZZETF", AssetType.ETF)):
            i = reg.register(InstrumentSpec(canonical_symbol=sym, asset_type=at, currency="USD"))
            ids[sym] = i.instrument_id
            reg.add_mapping(
                i.instrument_id,
                MappingSpec(
                    source="yfinance",
                    vendor_symbol=sym,
                    verification_status=VerificationStatus.VERIFIED,
                ),
            )
        s.commit()
    history_fakes.SCRIPT.responses.clear()
    history_fakes.SCRIPT.calls.clear()
    history_fakes.CLOCK["now"] = history_fakes.NOW
    history_fakes.SCRIPT.set(
        "ZZSTK", daily_frame(*SESSIONS, overrides={date(2026, 10, 15): {"Volume": 0.0}})
    )
    history_fakes.SCRIPT.set("ZZETF", daily_frame(*SESSIONS))
    e = Env(engine, factory, ids)
    ingest(e)
    with engine.begin() as c:  # reproduce the production state: adjusted rows never scored
        c.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": MD_BARS_WRITE_LOCK})
        c.execute(
            text(
                "UPDATE md.bars SET quality_status = 'UNCHECKED', quality_score = NULL, "
                "updated_at = '2026-11-07 11:30:00+00' WHERE adjustment = 'SPLIT_DIVIDEND'"
            )
        )
    yield e
    engine.dispose()
    reset_database(engine)
    command.upgrade(alembic_config(test_db_url), "head")


def adjusted_state(engine: Engine) -> list[tuple[Any, ...]]:
    with engine.connect() as c:
        return [
            tuple(r)
            for r in c.execute(
                text(
                    "SELECT instrument_id, bar_start_ts, quality_status, quality_score, updated_at FROM md.bars "
                    "WHERE adjustment = 'SPLIT_DIVIDEND' ORDER BY 1, 2"
                )
            )
        ]


def scalar(engine: Engine, sql: str) -> Any:
    with engine.connect() as c:
        return c.execute(text(sql)).scalar_one()


def apply(env: Env, expected: ExpectedCounts = EXPECTED, **kw: Any) -> mt.MaintenanceResult:
    return apply_adjusted_statuses(
        env.engine, expected, operator="pytest", reason="approval TEST-1", **kw
    )


# ---- apply ------------------------------------------------------------------------------------


def test_plan_matches_expected(env: Env) -> None:
    with env.factory() as s:
        plan = adjusted_status_plan(s)
    assert plan.rows == 54 and dict(plan.planned) == {"VALID": 53, "SUSPECT": 1}
    assert plan.pending_changes == 54


def test_apply_success_is_complete_and_scoped(env: Env) -> None:
    before = adjusted_state(env.engine)
    with env.engine.connect() as c:
        inv_before = mt.invariants(c, "yfinance")
    result = apply(env)
    assert result.updated_rows == 54 and result.planned == {"VALID": 53, "SUSPECT": 1}
    after = adjusted_state(env.engine)
    assert {r[2] for r in after} == {"VALID", "SUSPECT"} and len(after) == len(before)
    assert all(a[4] != b[4] for a, b in zip(after, before, strict=True))  # updated_at moved
    with env.engine.connect() as c:
        assert mt.invariants(c, "yfinance") == inv_before  # prices, primary bars, raw, revisions
        assert mt.snapshot_digest(c, result.run_id).sha256 == result.snapshot_sha256
    run = scalar(
        env.engine,
        f"SELECT operation || '|' || snapshot_rows || '|' || operator FROM dq.maintenance_runs WHERE run_id = '{result.run_id}'",
    )
    assert run == "APPLY_ADJUSTED_STATUS|54|pytest"
    with env.factory() as s:
        assert adjusted_status_plan(s).pending_changes == 0


@pytest.mark.parametrize("expected", [
    ExpectedCounts(total=54, valid=54, suspect=0, invalid=0, unchecked=0),
    ExpectedCounts(total=171116, valid=170877, suspect=239, invalid=0, unchecked=0),
    ExpectedCounts(total=53, valid=53, suspect=0, invalid=0, unchecked=0),
])  # fmt: skip
def test_count_mismatch_aborts_without_changes(env: Env, expected: ExpectedCounts) -> None:
    before = adjusted_state(env.engine)
    with pytest.raises(MaintenanceError, match="count check failed"):
        apply(env, expected)
    assert adjusted_state(env.engine) == before
    assert scalar(env.engine, "SELECT count(*) FROM dq.maintenance_runs") == 0
    assert scalar(env.engine, "SELECT count(*) FROM dq.status_snapshot_rows") == 0


def test_failure_after_writes_rolls_back_everything(env: Env) -> None:
    before = adjusted_state(env.engine)

    def boom(_: Any) -> None:
        raise RuntimeError("simulated crash just before commit")

    with pytest.raises(RuntimeError, match="simulated crash"):
        apply(env, _before_commit=boom)
    assert adjusted_state(env.engine) == before  # statuses, scores AND updated_at unchanged
    assert scalar(env.engine, "SELECT count(*) FROM dq.maintenance_runs") == 0
    assert scalar(env.engine, "SELECT count(*) FROM dq.status_snapshot_rows") == 0


def test_batch_rowcount_mismatch_aborts(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    real = mt._compute

    def with_phantom_row(*args: Any, **kw: Any) -> Any:
        plan, decisions = real(*args, **kw)
        key = next(iter(decisions))
        some = next(iter(decisions[key].values()))
        phantom = datetime(1999, 1, 4, 14, 30, tzinfo=UTC)  # no such bar
        decisions[key][phantom] = mt.AdjustedDecision(phantom, some.status)
        return plan, decisions

    monkeypatch.setattr(mt, "_compute", with_phantom_row)
    before = adjusted_state(env.engine)
    with pytest.raises(MaintenanceError, match="batch row count mismatch"):
        apply(env)
    assert adjusted_state(env.engine) == before


def test_post_apply_dry_run_must_be_clean(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}
    real = mt._compute

    def flaky(*args: Any, **kw: Any) -> Any:
        calls["n"] += 1
        plan, decisions = real(*args, **kw)
        if calls["n"] == 2:  # the verification re-plan
            plan.transitions["VALID->SUSPECT"] += 1
        return plan, decisions

    monkeypatch.setattr(mt, "_compute", flaky)
    with pytest.raises(MaintenanceError, match="post-apply dry run not clean"):
        apply(env)
    assert {r[2] for r in adjusted_state(env.engine)} == {"UNCHECKED"}


def test_requires_operator_reason_and_migration(env: Env, test_db_url: str) -> None:
    with pytest.raises(MaintenanceError, match="operator and reason"):
        apply_adjusted_statuses(env.engine, EXPECTED, operator=" ", reason="x")
    with env.engine.begin() as c:
        c.execute(text("ALTER TABLE dq.status_snapshot_rows RENAME TO zz_hidden"))
    try:
        with pytest.raises(MaintenanceError, match="migration 0004 not applied"):
            apply(env)
    finally:
        with env.engine.begin() as c:
            c.execute(text("ALTER TABLE dq.zz_hidden RENAME TO status_snapshot_rows"))


# ---- rollback ---------------------------------------------------------------------------------


def test_rollback_restores_status_score_and_updated_at(env: Env) -> None:
    before = adjusted_state(env.engine)
    with env.engine.connect() as c:
        inv = mt.invariants(c, "yfinance")
    applied = apply(env)
    assert adjusted_state(env.engine) != before
    rb = rollback_adjusted_statuses(
        env.engine, applied.run_id, operator="pytest", reason="revert TEST-1"
    )
    assert rb.updated_rows == 54
    assert adjusted_state(env.engine) == before  # exact, including original updated_at
    with env.engine.connect() as c:
        assert mt.invariants(c, "yfinance") == inv
        trig = c.execute(
            text(
                "SELECT tgenabled FROM pg_trigger WHERE tgname = 'trg_20_set_updated_at' "
                "AND tgrelid = 'md.bars'::regclass"
            )
        ).scalar_one()
    assert trig == "O"  # updated_at trigger re-enabled
    with pytest.raises(MaintenanceError, match="already rolled back"):
        rollback_adjusted_statuses(env.engine, applied.run_id, operator="pytest", reason="again")


def test_rollback_detects_corrupted_snapshot(env: Env) -> None:
    applied = apply(env)
    after_apply = adjusted_state(env.engine)
    with env.engine.begin() as c:  # tamper (test only): bypass append-only protection
        c.execute(text("ALTER TABLE dq.status_snapshot_rows DISABLE TRIGGER trg_append_only_row"))
        c.execute(
            text(
                "UPDATE dq.status_snapshot_rows SET quality_status = 'VALID' WHERE ctid IN "
                "(SELECT ctid FROM dq.status_snapshot_rows LIMIT 1)"
            )
        )
        c.execute(text("ALTER TABLE dq.status_snapshot_rows ENABLE TRIGGER trg_append_only_row"))
    with pytest.raises(MaintenanceError, match="snapshot corrupted"):
        rollback_adjusted_statuses(env.engine, applied.run_id, operator="pytest", reason="x")
    assert adjusted_state(env.engine) == after_apply


def test_rollback_detects_duplicate_snapshot_rows(env: Env) -> None:
    applied = apply(env)
    after_apply = adjusted_state(env.engine)
    with env.engine.begin() as c:  # tamper (test only): remove the PK guard, add a duplicate
        c.execute(
            text("ALTER TABLE dq.status_snapshot_rows DROP CONSTRAINT pk_status_snapshot_rows")
        )
        c.execute(
            text(
                "INSERT INTO dq.status_snapshot_rows SELECT * FROM dq.status_snapshot_rows LIMIT 1"
            )
        )
    with pytest.raises(MaintenanceError, match=r"snapshot corrupted|duplicate"):
        rollback_adjusted_statuses(env.engine, applied.run_id, operator="pytest", reason="x")
    assert adjusted_state(env.engine) == after_apply


def test_rollback_refuses_extra_live_rows(env: Env) -> None:
    applied = apply(env)
    after_apply = adjusted_state(env.engine)
    with env.engine.begin() as c:
        c.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": MD_BARS_WRITE_LOCK})
        c.execute(
            text(
                "INSERT INTO md.bars (instrument_id, source, interval, adjustment, bar_start_ts, close, source_ts, "
                "received_at, raw_ref_id) SELECT instrument_id, source, interval, adjustment, "
                "bar_start_ts + interval '100 days', close, source_ts, received_at, raw_ref_id FROM md.bars "
                "WHERE adjustment = 'SPLIT_DIVIDEND' LIMIT 1"
            )
        )
    with pytest.raises(MaintenanceError, match="extra or missing rows"):
        rollback_adjusted_statuses(env.engine, applied.run_id, operator="pytest", reason="x")
    unchanged = [
        r
        for r in adjusted_state(env.engine)
        if r[1] != max(x[1] for x in adjusted_state(env.engine))
    ]
    assert sorted(unchanged) == sorted(
        after_apply
    )  # existing rows untouched by the refused rollback
    assert (
        scalar(
            env.engine,
            "SELECT count(*) FROM dq.maintenance_runs WHERE operation = 'ROLLBACK_ADJUSTED_STATUS'",
        )
        == 0
    )


def test_rollback_of_unknown_run(env: Env) -> None:
    with pytest.raises(MaintenanceError, match="no APPLY_ADJUSTED_STATUS run"):
        rollback_adjusted_statuses(env.engine, uuid.uuid4(), operator="pytest", reason="x")


# ---- concurrency ------------------------------------------------------------------------------


class LockHolder(threading.Thread):
    """Holds MD_BARS_WRITE_LOCK in its own transaction for `seconds`."""

    def __init__(self, engine: Engine, seconds: float) -> None:
        super().__init__(daemon=True)
        self.engine, self.seconds = engine, seconds
        self.acquired = threading.Event()

    def run(self) -> None:
        with self.engine.connect() as c, c.begin():
            c.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": MD_BARS_WRITE_LOCK})
            self.acquired.set()
            time.sleep(self.seconds)


def test_apply_and_rollback_fail_fast_while_ingestion_holds_lock(env: Env) -> None:
    holder = LockHolder(env.engine, 2.0)
    holder.start()
    holder.acquired.wait(5)
    before = adjusted_state(env.engine)
    t0 = time.monotonic()
    with pytest.raises(LockNotAcquiredError):
        apply(env)
    assert time.monotonic() - t0 < 1.5  # did not wait
    holder.join(10)
    assert adjusted_state(env.engine) == before
    applied = apply(env)  # succeeds once the lock is free
    holder2 = LockHolder(env.engine, 2.0)
    holder2.start()
    holder2.acquired.wait(5)
    with pytest.raises(LockNotAcquiredError):
        rollback_adjusted_statuses(env.engine, applied.run_id, operator="pytest", reason="x")
    holder2.join(10)


def test_ingestion_waits_for_maintenance_lock(env: Env) -> None:
    holder = LockHolder(env.engine, 1.5)
    holder.start()
    holder.acquired.wait(5)
    t0 = time.monotonic()
    report = ingest(env, lock_mode="wait", lock_timeout_s=20)
    waited = time.monotonic() - t0
    holder.join(10)
    assert waited >= 1.0  # blocked until the holder committed
    assert [r.outcome for r in report.results] == [
        Outcome.OK,
        Outcome.OK,
    ]
    assert sum(r.unchanged for r in report.results) == 108  # nothing duplicated, nothing lost


def test_ingestion_skip_and_timeout_write_nothing(env: Env) -> None:
    holder = LockHolder(env.engine, 3.0)
    holder.start()
    holder.acquired.wait(5)
    rows_before = scalar(env.engine, "SELECT count(*) FROM md.bars")
    raw_before = scalar(env.engine, "SELECT count(*) FROM raw.payloads")
    skipped = ingest(env, lock_mode="skip")
    assert [r.outcome for r in skipped.results] == [Outcome.SKIPPED, Outcome.SKIPPED]
    assert "maintenance in progress" in skipped.results[0].errors[0]
    timed_out = ingest(env, lock_mode="wait", lock_timeout_s=0.3)
    assert [r.outcome for r in timed_out.results] == [Outcome.SKIPPED, Outcome.SKIPPED]
    assert "timed out" in timed_out.results[0].errors[0]
    holder.join(10)
    assert scalar(env.engine, "SELECT count(*) FROM md.bars") == rows_before
    assert (
        scalar(env.engine, "SELECT count(*) FROM raw.payloads") == raw_before
    )  # whole tx rolled back
    later = ingest(env, lock_mode="skip")  # nothing was lost: a later run proceeds normally
    assert [r.outcome for r in later.results] == [Outcome.OK, Outcome.OK]


def test_concurrent_apply_and_ingestion_no_deadlock_no_loss(env: Env) -> None:
    """Ingestion (re-delivering the same window) and the guarded apply contend for the lock
    from different threads; both must finish, with a consistent end state."""
    errors: list[BaseException] = []
    applied: list[mt.MaintenanceResult] = []

    def ingestion_loop() -> None:
        try:
            for _ in range(3):
                ingest(env, lock_mode="wait", lock_timeout_s=30)
        except BaseException as exc:
            errors.append(exc)

    def apply_with_retry() -> None:
        try:
            for _ in range(200):
                try:
                    applied.append(apply(env))
                    return
                except LockNotAcquiredError:
                    time.sleep(0.05)
            raise AssertionError("apply never obtained the lock")
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=ingestion_loop), threading.Thread(target=apply_with_retry)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert not any(t.is_alive() for t in threads), "deadlock / hang"
    assert not errors, errors
    assert len(applied) == 1
    assert (
        scalar(env.engine, "SELECT count(*) FROM md.bars") == 108
    )  # 2 x 27 x 2 bases, no duplicates
    assert (
        scalar(
            env.engine,
            "SELECT count(*) FROM (SELECT 1 FROM md.bars GROUP BY instrument_id, source, interval, adjustment, bar_start_ts HAVING count(*) > 1) d",
        )
        == 0
    )
    with env.factory() as s:
        assert adjusted_status_plan(s).pending_changes == 0  # final state consistent


# ---- R1.2: SKIPPED transaction semantics -----------------------------------------------------

TABLES_WRITTEN_BY_INGESTION = (
    "md.bars", "md.bar_revisions", "raw.payloads", "ref.corporate_actions",
    "dq.quality_scores", "dq.provider_status",
)  # fmt: skip


def table_counts(engine: Engine) -> dict[str, int]:
    return {t: scalar(engine, f"SELECT count(*) FROM {t}") for t in TABLES_WRITTEN_BY_INGESTION}


def skip_events(engine: Engine) -> list[tuple[Any, ...]]:
    with engine.connect() as c:
        return [
            tuple(r)
            for r in c.execute(
                text(
                    "SELECT instrument_id, source, check_type, severity, details->>'lock_mode', "
                    "(details->>'written')::boolean, (details->>'lock_key')::bigint "
                    "FROM dq.events WHERE details->>'kind' = 'skipped_write_lock' ORDER BY event_id"
                )
            )
        ]


def test_skip_is_recorded_separately_and_writes_nothing_else(env: Env) -> None:
    counts_before = table_counts(env.engine)
    other_events = scalar(
        env.engine,
        "SELECT count(*) FROM dq.events WHERE details->>'kind' IS DISTINCT FROM 'skipped_write_lock'",
    )
    holder = LockHolder(env.engine, 3.0)
    holder.start()
    holder.acquired.wait(5)
    report = ingest(env, lock_mode="skip")
    holder.join(10)
    assert [r.outcome for r in report.results] == [Outcome.SKIPPED, Outcome.SKIPPED]
    assert all(r.received == r.inserted == r.updated == r.unchanged == 0 for r in report.results)
    # the fetch transaction was rolled back in full: no raw, bars, revisions, actions, scores
    assert table_counts(env.engine) == counts_before
    assert (
        scalar(
            env.engine,
            "SELECT count(*) FROM dq.events WHERE details->>'kind' IS DISTINCT FROM 'skipped_write_lock'",
        )
        == other_events
    )
    # ... and the skip itself is persisted afterwards by an independent transaction
    assert skip_events(env.engine) == [
        (env.ids["ZZSTK"], "yfinance", "MISSING", "WARNING", "skip", False, MD_BARS_WRITE_LOCK),
        (env.ids["ZZETF"], "yfinance", "MISSING", "WARNING", "skip", False, MD_BARS_WRITE_LOCK),
    ]


def test_skip_on_wait_timeout_is_recorded(env: Env) -> None:
    holder = LockHolder(env.engine, 2.0)
    holder.start()
    holder.acquired.wait(5)
    report = ingest(env, lock_mode="wait", lock_timeout_s=0.3)
    holder.join(10)
    assert [r.outcome for r in report.results] == [Outcome.SKIPPED, Outcome.SKIPPED]
    assert [e[4] for e in skip_events(env.engine)] == ["wait", "wait"]


def test_skipped_new_series_is_backfilled_by_retry(env: Env) -> None:
    """A never-ingested instrument skipped under the lock has zero rows; the retry stores
    the complete window (incremental mode sees no stored bars and fetches everything)."""
    with env.factory() as s:
        reg = InstrumentRegistry(s, actor="pytest")
        new = reg.register(
            InstrumentSpec(canonical_symbol="ZZNEW", asset_type=AssetType.STOCK, currency="USD")
        )
        reg.add_mapping(
            new.instrument_id,
            MappingSpec(
                source="yfinance", vendor_symbol="ZZNEW",
                verification_status=VerificationStatus.VERIFIED,
            ),
        )  # fmt: skip
        s.commit()
    history_fakes.SCRIPT.set("ZZNEW", daily_frame(*SESSIONS))

    def run(**kw: Any) -> Any:
        return asyncio.run(
            build_service(env.factory, **kw).run(
                [new.instrument_id], Interval.D1, mode=Mode.INCREMENTAL, start=START
            )
        )

    def rows() -> int:
        return int(
            scalar(
                env.engine,
                f"SELECT count(*) FROM md.bars WHERE instrument_id = {new.instrument_id}",
            )
        )

    holder = LockHolder(env.engine, 2.0)
    holder.start()
    holder.acquired.wait(5)
    skipped = run(lock_mode="skip")
    holder.join(10)
    assert skipped.results[0].outcome is Outcome.SKIPPED and rows() == 0
    assert (
        scalar(
            env.engine,
            f"SELECT count(*) FROM raw.payloads WHERE instrument_id = {new.instrument_id}",
        )
        == 0
    )
    retry = run(lock_mode="skip")
    assert retry.results[0].outcome is Outcome.OK
    assert rows() == 54  # 27 sessions x (SPLIT + SPLIT_DIVIDEND): complete backfill
    assert (
        scalar(
            env.engine,
            f"SELECT count(*) FROM md.bars WHERE instrument_id = {new.instrument_id} AND raw_ref_id IS NULL",
        )
        == 0
    )


# ---- R1.2: every md.bars writer refuses to run without the lock -----------------------------


def test_store_writers_refuse_without_lock(env: Env) -> None:
    from pqp.core.enums import PriceAdjustment, QualityStatus
    from pqp.market_data.history import store
    from pqp.storage.models import md

    with env.factory() as s:
        row = s.query(md.Bar).filter(md.Bar.adjustment == "SPLIT").first()
        assert row is not None
        bar = store._to_bar(row)
        key = (row.instrument_id, row.source, Interval(row.interval), PriceAdjustment.SPLIT)
        s.rollback()
        with pytest.raises(LockNotAcquiredError, match="without holding"):
            store.upsert_bars(s, [bar])
        s.rollback()
        with pytest.raises(LockNotAcquiredError, match="without holding"):
            store.set_bar_quality(s, key, {row.bar_start_ts: (QualityStatus.VALID, 100)})
        s.rollback()
        with pytest.raises(LockNotAcquiredError, match="without holding"):
            mt._write_decisions(s, "yfinance", {})
        s.rollback()
        # a *different* advisory lock does not count
        s.execute(text("SELECT pg_advisory_xact_lock(42)"))
        with pytest.raises(LockNotAcquiredError):
            store.upsert_bars(s, [bar])
        s.rollback()
        # the lock held by ANOTHER session does not count either
    holder = LockHolder(env.engine, 2.0)
    holder.start()
    holder.acquired.wait(5)
    with env.factory() as s, pytest.raises(LockNotAcquiredError):
        store.upsert_bars(s, [bar])
    holder.join(10)
    # with the lock, the same call succeeds (and is a no-op for an identical bar)
    with env.factory() as s:
        from pqp.storage.locks import acquire_xact_lock

        acquire_xact_lock(s, wait=False)
        assert store.upsert_bars(s, [bar]).unchanged == 1
        s.rollback()


# ---- R1.2: once real ingestion used the rules, the 0004 downgrade is refused ---------------


def test_downgrade_refused_after_real_ingestion_used_rules(env: Env) -> None:
    import psycopg

    downgrade = (ROOT / "docs/migrations/0004/downgrade.sql").read_text()
    used = scalar(
        env.engine,
        "SELECT count(*) FROM dq.events WHERE details->>'rule_version' = 'bars-v2'",
    )
    scored = scalar(
        env.engine,
        "SELECT count(*) FROM dq.quality_scores WHERE components->>'rule_version' = 'bars-v2'",
    )
    assert used > 0 and scored > 0  # the ingestion of the fixture tagged its results
    assert scalar(env.engine, "SELECT count(*) FROM dq.maintenance_runs") == 0
    with (
        env.engine.connect() as c,
        c.begin(),
        c.connection.dbapi_connection.cursor() as cur,  # type: ignore[union-attr]
        pytest.raises(psycopg.Error, match=r"dq\.events reference rule versions"),
    ):
        cur.execute(downgrade)
    assert scalar(env.engine, "SELECT count(*) FROM dq.rule_sets") == 2
