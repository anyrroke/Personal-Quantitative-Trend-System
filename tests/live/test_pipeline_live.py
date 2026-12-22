"""Phase 3E end to end with REAL Yahoo data on a THROW-AWAY cluster (never pqp / pqp_test):
migrations 0001-0003 -> seed instruments -> real history in two windows (leaving a gap) ->
calendar-aware gap detection -> backfill through the Phase 3B HistoryService -> no gap left ->
re-run is idempotent (no duplicate rows) -> quality statuses recorded. Run: pytest --live."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker

from pqp.calendar import get_calendar
from pqp.core.config import get_settings
from pqp.core.enums import Interval, PriceAdjustment
from pqp.instruments import InstrumentRegistry, import_seed, load_seed
from pqp.market_data.history.service import HistoryService, Mode
from pqp.market_data.pipeline.backfill import Backfiller
from pqp.market_data.providers.config import load_providers_config
from pqp.market_data.providers.registry import ProviderRegistry
from pqp.ops.ephemeral_pg import EphemeralPostgres, binaries_available
from pqp.storage.models import md
from tests.integration.conftest import alembic_config

pytestmark = pytest.mark.live
ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "docs/audits/phase-3c-r2-3d-r1-3dp-3e-real-data/evidence/live"


def test_real_history_gap_detected_backfilled_and_deduplicated() -> None:
    if not binaries_available():
        pytest.skip("PostgreSQL server binaries are not installed")
    with EphemeralPostgres() as pg:
        engine = create_engine(pg.url)
        command.upgrade(alembic_config(pg.url), "0003")  # the real migrations, isolated cluster
        sessions = sessionmaker(engine)
        with sessions() as s:
            seed = load_seed(ROOT / "config/watchlist.seed.yaml")  # all 24 (relations intact)
            report = import_seed(InstrumentRegistry(s, actor="zz_pipeline_test"), seed)
            assert report.ok, report.conflicts
            s.commit()
            ids = {
                r.canonical_symbol: r.instrument_id
                for r in InstrumentRegistry(s).list_instruments()
            }
        registry = ProviderRegistry(load_providers_config(ROOT / "config/providers.yaml"),
                                    get_settings())  # fmt: skip
        history = HistoryService(sessions, registry)
        iid = ids["NVDA"]

        jan, mar = datetime(2026, 1, 2, tzinfo=UTC), datetime(2026, 3, 2, tzinfo=UTC)
        apr, jun = datetime(2026, 4, 1, tzinfo=UTC), datetime(2026, 6, 1, tzinfo=UTC)
        backfiller = Backfiller(sessions, history, get_calendar("NYSE"), max_bars=15)

        async def run(a: datetime, b: datetime) -> dict:
            r = await history.run([iid], Interval.D1, mode=Mode.FULL, start=a, end=b,
                                  source="yfinance", corporate_actions=False)  # fmt: skip
            return r.summary()

        async def scenario() -> tuple:  # ONE event loop: limiters are loop-bound (I-11)
            first = [await run(jan, mar), await run(apr, jun)]  # March left out on purpose
            (item,) = await backfiller.run([iid], "yfinance", Interval.D1, PriceAdjustment.SPLIT,
                                           jan, jun)  # fmt: skip
            with engine.connect() as c:
                before = c.execute(select(func.count()).select_from(md.Bar)).scalar_one()
            again = await run(jan, jun)  # whole range again: idempotent upsert
            return first, item, before, again

        first, item, before, again = asyncio.run(scenario())
        assert item.missing_before >= 15 and item.missing_after == 0, item.summary()
        assert len(item.windows) >= 2  # paginated
        with engine.connect() as c:
            after = c.execute(select(func.count()).select_from(md.Bar)).scalar_one()
            statuses = dict(c.execute(text("SELECT quality_status, count(*) FROM md.bars "
                                           "GROUP BY 1")).all())  # fmt: skip
            adjustments = dict(c.execute(text("SELECT adjustment, count(*) FROM md.bars "
                                              "GROUP BY 1")).all())  # fmt: skip
            dq_events = c.execute(text("SELECT count(*) FROM dq.events")).scalar_one()
            raw = c.execute(text("SELECT count(*) FROM raw.payloads")).scalar_one()
        assert after == before  # no duplicate valid records
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        (EVIDENCE / "pipeline_live_e2e.json").write_text(json.dumps({
            "run_at": datetime.now(UTC).isoformat(), "cluster": "throw-away (ephemeral_pg)",
            "instrument": "NVDA (seed, all 24 imported)", "first_runs": first,
            "backfill": item.summary(),
            "rows_before_rerun": before, "rows_after_rerun": after, "rerun": again,
            "quality_status": statuses, "adjustments": adjustments, "dq_events": dq_events,
            "raw_payloads": raw, "pid": os.getpid()}, indent=1, default=str))  # fmt: skip
        engine.dispose()
