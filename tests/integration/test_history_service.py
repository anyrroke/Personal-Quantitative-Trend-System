"""HistoryService end-to-end on PostgreSQL (TEST_DATABASE_URL) with a mocked Yahoo.

The service commits per instrument, so every test starts from a freshly migrated test
database. All prices are fabricated test inputs (tests/fakes/yahoo.py), symbols are ZZ*.
"""

import asyncio
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from pqp.core.config import Settings
from pqp.core.enums import (
    AssetType,
    CheckType,
    CorporateActionType,
    Interval,
    PriceAdjustment,
    QualityStatus,
    VerificationStatus,
)
from pqp.core.models import InstrumentSpec, MappingSpec
from pqp.instruments import InstrumentRegistry
from pqp.market_data.history.query import unified_bars
from pqp.market_data.history.service import HistoryService, Mode, Outcome
from pqp.market_data.providers.config import ProviderConfig, ProvidersConfig, RetryPolicy
from pqp.market_data.providers.registry import ProviderRegistry
from pqp.storage import create_db_engine, session_factory
from pqp.storage.models import dq, md, raw, ref
from tests.fakes.yahoo import HTTPError, Timeout, YFRateLimitError, daily_frame
from tests.integration import history_fakes
from tests.integration.conftest import alembic_config, reset_database

pytestmark = pytest.mark.integration

START = datetime(2026, 10, 1, tzinfo=UTC)
NOW = history_fakes.NOW


@pytest.fixture
def db(test_db_url: str) -> Iterator[tuple[Engine, sessionmaker[Session], dict[str, int]]]:
    engine = create_db_engine(test_db_url)
    reset_database(engine)
    command.upgrade(alembic_config(test_db_url), "head")
    factory = session_factory(engine)
    ids: dict[str, int] = {}
    with factory() as s:
        reg = InstrumentRegistry(s, actor="pytest")
        for sym, at, yf in [
            ("ZZSTK", AssetType.STOCK, "ZZSTK"),
            ("ZZETF", AssetType.ETF, "ZZETF"),
            ("ZZIDX", AssetType.INDEX, "^ZZIDX"),
            ("ZZBAD", AssetType.STOCK, "ZZBAD"),
            ("ZZNOMAP", AssetType.STOCK, None),
        ]:
            i = reg.register(InstrumentSpec(canonical_symbol=sym, asset_type=at, currency="USD"))
            ids[sym] = i.instrument_id
            if yf:
                reg.add_mapping(
                    i.instrument_id,
                    MappingSpec(
                        source="yfinance",
                        vendor_symbol=yf,
                        verification_status=VerificationStatus.VERIFIED,
                    ),
                )
        s.commit()
    history_fakes.SCRIPT.responses.clear()
    history_fakes.SCRIPT.calls.clear()
    history_fakes.CLOCK["now"] = NOW
    yield engine, factory, ids
    engine.dispose()
    reset_database(engine)
    command.upgrade(alembic_config(test_db_url), "head")


def service(factory: sessionmaker[Session], threshold: int = 3) -> HistoryService:
    cfg = ProviderConfig(
        code="yfinance",
        enabled=True,
        adapter="tests.integration.history_fakes:ScriptedYahoo",
        retry=RetryPolicy(max_attempts=3, base_delay_s=1, jitter=False),
    )
    registry = ProviderRegistry(
        ProvidersConfig(providers={"yfinance": cfg}), Settings(_env_file=None)
    )  # type: ignore[call-arg]

    async def no_sleep(_: float) -> None:
        return None

    return HistoryService(
        factory,
        registry,
        clock=lambda: history_fakes.CLOCK["now"],
        sleep=no_sleep,
        circuit_threshold=threshold,
    )


def run(svc: HistoryService, ids: list[int], **kw: object):  # type: ignore[no-untyped-def]
    return asyncio.run(svc.run(ids, Interval.D1, start=START, **kw))  # type: ignore[arg-type]


def count(s: Session, model: type, **where: object) -> int:
    stmt = select(func.count()).select_from(model)
    for k, v in where.items():
        stmt = stmt.where(getattr(model, k) == v)
    return int(s.scalar(stmt) or 0)


SESSIONS = (date(2026, 10, 1), date(2026, 11, 6))  # 27 NYSE sessions


def script_all(**kw: object) -> None:
    frame = daily_frame(*SESSIONS, **kw)  # type: ignore[arg-type]
    for sym in ("ZZSTK", "ZZETF", "^ZZIDX"):
        history_fakes.SCRIPT.set(sym, frame)


# ---- multi-instrument backfill ----------------------------------------------------------------


def test_full_backfill_multiple_instruments(db) -> None:  # type: ignore[no-untyped-def]
    _, factory, ids = db
    script_all()
    report = run(service(factory), [ids["ZZSTK"], ids["ZZETF"], ids["ZZIDX"]], mode=Mode.FULL)
    outcomes = {r.symbol: r.outcome for r in report.results}
    assert outcomes == {"ZZSTK": Outcome.OK, "ZZETF": Outcome.OK, "ZZIDX": Outcome.OK}
    with factory() as s:
        assert count(s, md.Bar, instrument_id=ids["ZZSTK"], adjustment=PriceAdjustment.SPLIT) == 27
        assert (
            count(s, md.Bar, instrument_id=ids["ZZSTK"], adjustment=PriceAdjustment.SPLIT_DIVIDEND)
            == 27
        )
        assert count(s, md.Bar, instrument_id=ids["ZZIDX"], adjustment=PriceAdjustment.NONE) == 27
        assert count(s, md.Bar, instrument_id=ids["ZZIDX"]) == 27  # no adjusted rows for an index
        # lineage: every bar points at a stored raw payload of its own instrument
        orphan = s.scalar(
            select(func.count())
            .select_from(md.Bar)
            .outerjoin(raw.RawPayload, raw.RawPayload.raw_id == md.Bar.raw_ref_id)
            .where(raw.RawPayload.raw_id.is_(None))
        )
        assert orphan == 0
        assert count(s, raw.RawPayload, instrument_id=ids["ZZSTK"]) == 2  # bars + corporate actions
        statuses = set(s.scalars(select(md.Bar.quality_status).distinct()))
        assert statuses == {QualityStatus.VALID}  # adjusted rows inherit (Phase 3B-R1)
        assert count(s, dq.QualityScore) == 3
        row = unified_bars(s, ids["ZZSTK"], Interval.D1, "yfinance", limit=1)[0]
    assert row.price_basis is PriceAdjustment.SPLIT and row.adjusted_close is not None
    assert row.adjusted_close < row.close and row.collected_at == NOW


def test_rerun_is_idempotent(db) -> None:  # type: ignore[no-untyped-def]
    _, factory, ids = db
    script_all()
    run(service(factory), [ids["ZZSTK"]], mode=Mode.FULL)
    again = run(service(factory), [ids["ZZSTK"]], mode=Mode.FULL).results[0]
    assert (again.inserted, again.updated, again.unchanged) == (0, 0, 54)
    with factory() as s:
        assert count(s, md.Bar, instrument_id=ids["ZZSTK"]) == 54
        assert count(s, md.BarRevision) == 0


def test_incremental_fetches_only_new_bars(db) -> None:  # type: ignore[no-untyped-def]
    _, factory, ids = db
    history_fakes.SCRIPT.set("ZZSTK", daily_frame(date(2026, 10, 1), date(2026, 10, 30)))
    history_fakes.CLOCK["now"] = datetime(2026, 10, 31, tzinfo=UTC)
    first = run(service(factory), [ids["ZZSTK"]], mode=Mode.FULL).results[0]
    assert first.inserted == 44  # 22 sessions x (SPLIT + SPLIT_DIVIDEND)
    history_fakes.SCRIPT.set("ZZSTK", daily_frame(date(2026, 10, 1), date(2026, 11, 6)))
    history_fakes.CLOCK["now"] = NOW
    history_fakes.SCRIPT.calls.clear()
    inc = asyncio.run(
        service(factory).run([ids["ZZSTK"]], Interval.D1, mode=Mode.INCREMENTAL)
    ).results[0]
    assert inc.window is not None and inc.window[0].startswith("2026-10-30T13:30")  # from last bar
    assert (inc.inserted, inc.updated) == (10, 0)  # 5 new sessions x 2 bases; last bar unchanged
    with factory() as s:
        assert count(s, md.Bar, instrument_id=ids["ZZSTK"], adjustment=PriceAdjustment.SPLIT) == 27


def test_vendor_revision_updates_and_archives(db) -> None:  # type: ignore[no-untyped-def]
    _, factory, ids = db
    script_all()
    run(service(factory), [ids["ZZSTK"]], mode=Mode.FULL)
    script_all(overrides={date(2026, 10, 15): {"Close": 111.11}})
    rerun = run(service(factory), [ids["ZZSTK"]], mode=Mode.FULL).results[0]
    assert rerun.updated == 1 and rerun.inserted == 0
    with factory() as s:
        assert count(s, md.BarRevision, instrument_id=ids["ZZSTK"]) == 1
        revision = s.scalar(
            select(md.Bar.revision).where(
                md.Bar.instrument_id == ids["ZZSTK"], md.Bar.close == Decimal("111.11")
            )
        )
        assert revision == 2


# ---- anomalies -----------------------------------------------------------------------------------


def test_anomalies_recorded_not_dropped(db) -> None:  # type: ignore[no-untyped-def]
    _, factory, ids = db
    history_fakes.SCRIPT.set(
        "ZZSTK",
        daily_frame(
            *SESSIONS, skip=[date(2026, 10, 20)], overrides={date(2026, 10, 22): {"High": 1.0}}
        ),
    )
    result = run(service(factory), [ids["ZZSTK"]], mode=Mode.FULL).results[0]
    assert result.outcome is Outcome.PARTIAL and result.missing_bars == 1
    with factory() as s:
        bad = s.scalar(
            select(md.Bar.quality_status).where(
                md.Bar.instrument_id == ids["ZZSTK"],
                md.Bar.adjustment == PriceAdjustment.SPLIT,
                md.Bar.high == Decimal(1),
            )
        )
        assert bad is QualityStatus.INVALID  # stored, flagged
        checks = set(
            s.scalars(
                select(dq.QualityEvent.check_type).where(
                    dq.QualityEvent.instrument_id == ids["ZZSTK"]
                )
            )
        )
        assert {CheckType.MISSING, CheckType.PRICE_ANOMALY} <= checks


def test_corporate_actions_stored(db) -> None:  # type: ignore[no-untyped-def]
    _, factory, ids = db
    history_fakes.SCRIPT.set(
        "ZZSTK", daily_frame(*SESSIONS, overrides={date(2026, 10, 15): {"Dividends": 0.25}})
    )
    run(service(factory), [ids["ZZSTK"]], mode=Mode.FULL)
    with factory() as s:
        action = s.scalar(
            select(ref.CorporateAction).where(ref.CorporateAction.instrument_id == ids["ZZSTK"])
        )
        assert action is not None and action.action_type is CorporateActionType.CASH_DIVIDEND
        assert action.cash_amount == Decimal("0.25") and action.raw_ref_id is not None


# ---- failures and recovery ----------------------------------------------------


def test_transient_failures_are_retried(db) -> None:  # type: ignore[no-untyped-def]
    _, factory, ids = db
    frame = daily_frame(*SESSIONS)
    history_fakes.SCRIPT.set("ZZSTK", YFRateLimitError("Too Many Requests"), Timeout("t"), frame)
    result = run(service(factory), [ids["ZZSTK"]], mode=Mode.FULL).results[0]
    assert result.outcome is Outcome.OK and result.inserted == 54


def test_one_failure_does_not_stop_others(db) -> None:  # type: ignore[no-untyped-def]
    _, factory, ids = db
    script_all()
    history_fakes.SCRIPT.set("ZZBAD", HTTPError("HTTP Error 404: "))
    report = run(
        service(factory), [ids["ZZSTK"], ids["ZZBAD"], ids["ZZNOMAP"], ids["ZZETF"]], mode=Mode.FULL
    )
    outcome = {r.symbol: r.outcome for r in report.results}
    assert outcome == {
        "ZZSTK": Outcome.OK,
        "ZZBAD": Outcome.FAILED,
        "ZZNOMAP": Outcome.FAILED,
        "ZZETF": Outcome.OK,
    }
    bad = next(r for r in report.results if r.symbol == "ZZBAD")
    assert "404" in bad.errors[0]
    nomap = next(r for r in report.results if r.symbol == "ZZNOMAP")
    assert "no vendor symbol" in nomap.errors[0]
    with factory() as s:
        conn = s.scalars(
            select(dq.QualityEvent.message).where(
                dq.QualityEvent.instrument_id == ids["ZZBAD"],
                dq.QualityEvent.check_type == CheckType.CONNECTION,
            )
        ).all()
        assert conn and "fetch failed" in conn[0]


def test_persistent_outage_retries_then_fails(db) -> None:  # type: ignore[no-untyped-def]
    _, factory, ids = db
    history_fakes.SCRIPT.set("ZZSTK", Timeout("t"))
    result = run(service(factory), [ids["ZZSTK"]], mode=Mode.FULL).results[0]
    assert result.outcome is Outcome.FAILED
    assert len(history_fakes.SCRIPT.calls) == 3  # max_attempts


def test_circuit_breaker_stops_hammering(db) -> None:  # type: ignore[no-untyped-def]
    _, factory, ids = db
    for sym in ("ZZSTK", "ZZETF", "^ZZIDX"):
        history_fakes.SCRIPT.set(sym, Timeout("down"))
    report = run(
        service(factory, threshold=2), [ids["ZZSTK"], ids["ZZETF"], ids["ZZIDX"]], mode=Mode.FULL
    )
    assert [r.outcome for r in report.results] == [Outcome.FAILED] * 3
    assert "circuit open" in report.results[2].errors[0]
    assert len(history_fakes.SCRIPT.calls) == 6  # 2 instruments x 3 attempts, third skipped


def test_recovery_on_next_run(db) -> None:  # type: ignore[no-untyped-def]
    _, factory, ids = db
    history_fakes.SCRIPT.set("ZZSTK", Timeout("down"))
    assert (
        run(service(factory), [ids["ZZSTK"]], mode=Mode.FULL).results[0].outcome is Outcome.FAILED
    )
    history_fakes.SCRIPT.set("ZZSTK", daily_frame(*SESSIONS))
    recovered = asyncio.run(service(factory).run([ids["ZZSTK"]], Interval.D1, start=START)).results[
        0
    ]
    assert recovered.outcome is Outcome.OK and recovered.inserted == 54


def test_vendor_empty_rows_count_as_missing_bars(db) -> None:  # type: ignore[no-untyped-def]
    _, factory, ids = db
    nan = float("nan")
    empty = {"Open": nan, "High": nan, "Low": nan, "Close": nan, "Adj Close": nan, "Volume": nan}
    history_fakes.SCRIPT.set("ZZSTK", daily_frame(*SESSIONS, overrides={date(2026, 10, 14): empty}))
    result = run(service(factory), [ids["ZZSTK"]], mode=Mode.FULL).results[0]
    assert result.missing_bars == 1 and result.outcome is Outcome.PARTIAL
    assert any("empty vendor row" in u for u in result.unavailable)
    with factory() as s:
        assert count(s, md.Bar, instrument_id=ids["ZZSTK"], adjustment=PriceAdjustment.SPLIT) == 26
        nulls = s.scalar(
            select(func.count())
            .select_from(md.Bar)
            .where(md.Bar.close.is_(None), md.Bar.adjustment == PriceAdjustment.SPLIT)
        )
        assert nulls == 0
        gap = s.scalars(
            select(dq.QualityEvent).where(
                dq.QualityEvent.check_type == CheckType.MISSING,
                dq.QualityEvent.instrument_id == ids["ZZSTK"],
            )
        ).all()
        assert any(g.details.get("count") == 1 for g in gap)


# ---- Phase 3B-R1: volume regression, adjusted inheritance, maintenance ----------------------


def test_volume_regression_detected_end_to_end(db) -> None:  # type: ignore[no-untyped-def]
    _, factory, ids = db
    script_all()
    run(service(factory), [ids["ZZSTK"]], mode=Mode.FULL)
    zeroed = daily_frame(*SESSIONS, overrides={date(2026, 11, 6): {"Volume": 0.0}})
    history_fakes.SCRIPT.set("ZZSTK", zeroed)
    result = run(service(factory), [ids["ZZSTK"]], mode=Mode.FULL).results[0]
    assert result.updated == 1
    with factory() as s:
        ev = s.scalars(
            select(dq.QualityEvent).where(
                dq.QualityEvent.instrument_id == ids["ZZSTK"],
                dq.QualityEvent.details["kind"].astext == "volume_regression",
            )
        ).all()
        assert len(ev) == 1
        d = ev[0].details
        assert d["pattern"] == "zeroed"
        assert Decimal(d["previous_volume"]) == 1_000_000 and Decimal(d["new_volume"]) == 0
        assert d["previous_raw_ref_id"] != d["new_raw_ref_id"] and d["rule_version"] == "bars-v2"
        bar = s.scalar(
            select(md.Bar).where(
                md.Bar.instrument_id == ids["ZZSTK"],
                md.Bar.adjustment == PriceAdjustment.SPLIT,
                md.Bar.volume == 0,
            )
        )
        assert (
            bar is not None and bar.quality_status is QualityStatus.SUSPECT
        )  # vendor value kept, flagged
        old = s.scalar(
            select(md.BarRevision.volume).where(md.BarRevision.instrument_id == ids["ZZSTK"])
        )
        assert old == Decimal("1000000")  # history value preserved
        # the original vendor response is untouched
        assert count(s, raw.RawPayload, instrument_id=ids["ZZSTK"]) == 4


def test_adjusted_rows_inherit_primary_status(db) -> None:  # type: ignore[no-untyped-def]
    _, factory, ids = db
    history_fakes.SCRIPT.set(
        "ZZSTK",
        daily_frame(
            *SESSIONS,
            overrides={
                date(2026, 10, 22): {"High": 1.0},  # primary INVALID (OHLC broken)
                date(2026, 10, 29): {
                    "Adj Close": 200.0
                },  # adjusted factor > 1 -> SUSPECT on its own
            },
        ),
    )
    run(service(factory), [ids["ZZSTK"]], mode=Mode.FULL)
    with factory() as s:
        rows = dict(
            s.execute(
                select(md.Bar.bar_start_ts, md.Bar.quality_status).where(
                    md.Bar.instrument_id == ids["ZZSTK"],
                    md.Bar.adjustment == PriceAdjustment.SPLIT_DIVIDEND,
                )
            ).all()
        )
        by_day = {ts.date(): st for ts, st in rows.items()}
        assert by_day[date(2026, 10, 22)] is QualityStatus.INVALID
        assert by_day[date(2026, 10, 29)] is QualityStatus.SUSPECT
        assert sum(st is QualityStatus.VALID for st in by_day.values()) == 25
        primary_29 = s.scalar(
            select(md.Bar.quality_status).where(
                md.Bar.instrument_id == ids["ZZSTK"],
                md.Bar.adjustment == PriceAdjustment.SPLIT,
                func.date(md.Bar.bar_start_ts) == date(2026, 10, 29),
            )
        )
        assert primary_29 is QualityStatus.VALID  # adjusted finding does not taint the primary bar


def test_adjusted_plan_dry_run_writes_nothing(db) -> None:  # type: ignore[no-untyped-def]
    """The planner is read-only; writing goes only through apply_adjusted_statuses
    (tests/integration/test_maintenance_apply.py)."""
    import inspect as pyinspect

    from pqp.market_data.history.maintenance import adjusted_status_plan, snapshot_digest_live_rows

    _, factory, ids = db
    script_all()
    run(service(factory), [ids["ZZSTK"], ids["ZZETF"]], mode=Mode.FULL)
    with factory() as s:
        s.execute(
            md.Bar.__table__.update()
            .where(md.Bar.adjustment == PriceAdjustment.SPLIT_DIVIDEND)
            .values(quality_status=QualityStatus.UNCHECKED, quality_score=None)
        )
        s.commit()
        before = snapshot_digest_live_rows(s)
    with factory() as s:
        plan = adjusted_status_plan(s)
        s.commit()  # even a commit after planning must change nothing
    assert plan.rows == 54 and plan.transitions == {"UNCHECKED->VALID": 54}
    with factory() as s:
        assert snapshot_digest_live_rows(s) == before
    assert "apply" not in pyinspect.signature(adjusted_status_plan).parameters
