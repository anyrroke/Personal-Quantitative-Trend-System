"""options_0001 proposal on a THROW-AWAY PostgreSQL cluster (2026-12-19): upgrade / downgrade /
upgrade, append-only history, idempotent writes, point-in-time IV history. Never applied to a
real database by this test."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from pqp.market_data.persistence.options_pg import OPTIONS_REVISION, PgOptionsHistory
from pqp.options_intel import sentiment
from tests.unit.options_intel.helpers import R, chain, closes

PROPOSAL = (Path(__file__).resolve().parents[2] / "docs" / "migrations" / "options_0001"
            / "options_0001_options_history.py")  # fmt: skip
T0 = datetime(2026, 12, 18, 21, 0, tzinfo=UTC)


def proposal() -> ModuleType:
    spec = importlib.util.spec_from_file_location("pqp_options_0001", PROPOSAL)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    prev, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = prev
    return mod


def apply(engine: Engine, step: str) -> None:
    """Run the proposal's own upgrade() / downgrade() exactly as Alembic would."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    mod = proposal()
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        getattr(mod, step)()


@pytest.fixture
def options_engine(engine: Engine) -> Iterator[Engine]:
    apply(engine, "upgrade")
    with engine.begin() as c:
        c.execute(
            text("INSERT INTO options.schema_version VALUES (:r, now())"), {"r": OPTIONS_REVISION}
        )
    yield engine
    apply(engine, "downgrade")


def test_proposal_files_and_module_are_identical() -> None:
    mod = proposal()
    d = PROPOSAL.parent
    assert mod.revision == OPTIONS_REVISION and mod.down_revision is None
    assert (d / "upgrade.sql").read_text() == mod.UPGRADE_SQL
    assert (d / "downgrade.sql").read_text() == mod.DOWNGRADE_SQL


def test_upgrade_downgrade_upgrade_leaves_other_schemas_untouched(engine: Engine) -> None:
    with engine.connect() as c:
        before = {
            r[0]
            for r in c.execute(
                text("SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg_%'")
            )
        }
    apply(engine, "upgrade")
    apply(engine, "downgrade")
    apply(engine, "upgrade")
    with engine.connect() as c:
        after = {
            r[0]
            for r in c.execute(
                text("SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg_%'")
            )
        }
    assert after == before | {"options"}
    apply(engine, "downgrade")


def report(as_of: datetime, base_iv: float) -> dict[str, object]:
    snap = chain("SPY", base_iv=base_iv, now=as_of)
    rep = sentiment.analyse(
        snap,
        underlying="SPY",
        instrument_id=21,
        asset_type="ETF",
        now=as_of,
        r=R,
        closes=closes(300),
    ).as_dict()
    return rep


def test_history_is_append_only_idempotent_and_point_in_time(options_engine: Engine) -> None:
    h = PgOptionsHistory(options_engine)
    assert h.revision() == OPTIONS_REVISION
    for i, iv in enumerate((0.20, 0.25, 0.30)):
        assert h.write_underlying(report(T0 + timedelta(days=i), iv))
    assert not h.write_underlying(report(T0, 0.20))  # same (symbol, provider, as_of): ignored
    known_day1 = h.iv30_history("SPY", T0 + timedelta(days=1, hours=1))
    assert len(known_day1) == 2  # the day-2 snapshot is not yet known (no look-ahead)
    assert all(t <= T0 + timedelta(days=1, hours=1) for t, _ in known_day1)
    assert len(h.iv30_history("SPY", T0 + timedelta(days=5))) == 3
    with pytest.raises(DBAPIError), options_engine.begin() as c:
        c.execute(text("UPDATE options.underlying_snapshots SET iv30 = 0.9"))
    with pytest.raises(DBAPIError), options_engine.begin() as c:
        c.execute(text("DELETE FROM options.underlying_snapshots"))
    ov = {"as_of": T0, "groups": {"sp500": {}}, "answers": {}, "rule_version": "x"}
    assert h.write_market(ov) and not h.write_market(ov)


def test_database_rejects_implausible_iv(options_engine: Engine) -> None:
    with pytest.raises(DBAPIError), options_engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO options.underlying_snapshots (as_of, symbol, provider, status, iv30, "
                "metrics, components, flags, rule_version) VALUES (now(), 'X', 'p', 'OK', 7.0, "
                "'{}', '{}', '{}', 'r')"
            )
        )
