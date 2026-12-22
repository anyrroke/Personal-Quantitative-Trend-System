"""Structural rules for the ORM metadata (no database needed)."""

import importlib.util
from collections import Counter
from pathlib import Path
from types import ModuleType

import pytest
from sqlalchemy import DateTime, Table

from pqp.core.errors import MissingCredentialsError
from pqp.storage import database_url
from pqp.storage.models import SCHEMAS, Base

ROOT = Path(__file__).resolve().parents[2]
TABLES: dict[str, Table] = dict(Base.metadata.tables)
PENDING_0004 = {
    "dq.reviews", "dq.rule_sets", "dq.admission_manifests", "dq.maintenance_runs",
    "dq.status_snapshot_rows",
}  # fmt: skip
TRACE_COLUMNS = {
    "source",
    "source_ts",
    "received_at",
    "ingested_at",
    "updated_at",
    "quality_status",
    "quality_score",
    "raw_ref_id",
}
# Market / financial records that must carry full lineage (CLAUDE.md 4.5).
TRACEABLE = {
    "md.quotes",
    "md.bars",
    "md.trades",
    "md.order_book_snapshots",
    "fund.filings",
    "fund.financial_facts",
    "macro.observations",
    "ref.corporate_actions",
}


def _load_migration(name: str) -> ModuleType:
    path = next((ROOT / "alembic" / "versions").glob(f"{name}_*.py"))
    spec = importlib.util.spec_from_file_location(f"migration_{name}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_seven_data_layer_schemas() -> None:
    assert SCHEMAS == ("ref", "raw", "md", "fund", "macro", "dq", "curated")
    used = {t.schema for t in TABLES.values()}
    assert used == set(SCHEMAS)


def test_expected_core_tables() -> None:
    assert set(TABLES) == {
        "ref.data_sources", "ref.exchanges", "ref.instruments", "ref.symbol_mappings",
        "ref.watchlists", "ref.watchlist_members", "ref.source_priority",
        "ref.corporate_actions", "ref.instrument_identifiers", "ref.instrument_relations",
        "ref.symbol_history", "ref.listing_periods", "ref.derivative_contracts",
        "ref.registry_events",
        "raw.payloads",
        "md.quotes", "md.bars", "md.bar_revisions", "md.trades", "md.order_book_snapshots",
        "fund.filings", "fund.financial_facts",
        "macro.series", "macro.observations",
        "dq.provider_status", "dq.events", "dq.cross_validations", "dq.quality_scores",
        "curated.bars", "curated.latest_quotes",
    } | PENDING_0004  # fmt: skip


def test_pending_tables_are_marked_and_appended_by_0004() -> None:
    """Models of the 0004 proposal carry pending_revision (alembic/env.py filter) and their
    append-only / immutability triggers are in the proposal SQL."""
    marked = {n for n, t in TABLES.items() if t.info.get("pending_revision") == "0004"}
    assert marked == PENDING_0004
    up = (ROOT / "docs/migrations/0004/upgrade.sql").read_text()
    for name in PENDING_0004 - {"dq.rule_sets"}:
        assert f"BEFORE UPDATE OR DELETE ON {name}" in up and f"BEFORE TRUNCATE ON {name}" in up
    assert "BEFORE UPDATE OR DELETE ON dq.rule_sets" in up
    assert "BEFORE TRUNCATE ON dq.rule_sets" in up


@pytest.mark.parametrize("name", sorted(TRACEABLE))
def test_traceability_columns(name: str) -> None:
    table = TABLES[name]
    assert set(table.c.keys()) >= TRACE_COLUMNS
    for col in ("source", "source_ts", "received_at", "quality_status"):
        assert not table.c[col].nullable, f"{name}.{col} must be NOT NULL"
    assert any(fk.column.table.fullname == "raw.payloads" for fk in table.c.raw_ref_id.foreign_keys)


def test_all_timestamps_are_timezone_aware() -> None:
    for table in TABLES.values():
        for col in table.c:
            if isinstance(col.type, DateTime):
                assert col.type.timezone, f"{table.fullname}.{col.name} must be timestamptz"


def test_instrument_and_source_columns_are_foreign_keys() -> None:
    for table in TABLES.values():
        for col in table.c:
            # registry_events keeps instrument_id without FK so the audit trail survives deletes.
            if col.name == "instrument_id" and table.fullname not in (
                "ref.instruments",
                "ref.registry_events",
            ):
                targets = {fk.column.table.fullname for fk in col.foreign_keys}
                assert targets == {"ref.instruments"}, f"{table.fullname}.instrument_id"
            if col.name in ("source", "selected_source"):
                targets = {fk.column.table.fullname for fk in col.foreign_keys}
                assert targets == {"ref.data_sources"}, f"{table.fullname}.{col.name}"


def test_bars_keep_one_row_per_source() -> None:
    pk = [c.name for c in TABLES["md.bars"].primary_key.columns]
    assert pk == ["instrument_id", "source", "interval", "adjustment", "bar_start_ts"]
    curated_pk = [c.name for c in TABLES["curated.bars"].primary_key.columns]
    assert curated_pk == ["instrument_id", "interval", "bar_start_ts"]


def test_quotes_unique_per_source_and_have_latency() -> None:
    quotes = TABLES["md.quotes"]
    uniques = [
        tuple(c.name for c in con.columns)
        for con in quotes.constraints
        if con.__class__.__name__ == "UniqueConstraint"
    ]
    assert ("instrument_id", "source", "source_ts") in uniques
    assert quotes.c.latency_ms.computed is not None


def test_point_in_time_columns() -> None:
    for name in ("fund.filings", "fund.financial_facts", "macro.observations"):
        cols = TABLES[name].c
        assert "knowledge_time" in cols and not cols.knowledge_time.nullable
        assert "published_at" in cols


def test_identifier_lengths_and_uniqueness() -> None:
    names: Counter[tuple[str | None, str]] = Counter()
    for table in TABLES.values():
        for item in [*table.constraints, *table.indexes]:
            name = str(item.name)
            assert len(name) <= 63, f"{name} exceeds PostgreSQL identifier limit"
            names[(table.schema, name)] += 1
    assert not [k for k, v in names.items() if v > 1]


def test_migration_trigger_lists_cover_metadata() -> None:
    m1, m3 = _load_migration("0001"), _load_migration("0003")
    # dq.status_snapshot_rows.updated_at is a copied snapshot value, not a maintained column
    with_updated_at = {
        name for name, t in TABLES.items() if "updated_at" in t.c and name not in PENDING_0004
    }
    assert set(m1.UPDATED_AT) | set(m3.UPDATED_AT) == with_updated_at
    assert not set(m1.UPDATED_AT) & set(m3.UPDATED_AT)
    assert set(m1.APPEND_ONLY) | set(m3.APPEND_ONLY) == {
        "raw.payloads", "md.bar_revisions", "ref.registry_events",
        "dq.provider_status", "dq.events", "dq.cross_validations", "dq.quality_scores",
    }  # fmt: skip
    assert set(m1.SCHEMAS) == set(SCHEMAS)
    bar_values = set(TABLES["md.bar_revisions"].c.keys()) & set(TABLES["md.bars"].c.keys())
    assert set(m1.BAR_VALUE_COLUMNS) <= bar_values


def test_seed_priorities_reference_seeded_sources() -> None:
    m = _load_migration("0002")
    codes = {row[0] for row in m.DATA_SOURCES}
    for _, sources in m.DEFAULT_PRIORITY:
        assert set(sources) <= codes
        assert len(sources) == len(set(sources))


@pytest.mark.usefixtures("clean_env")
def test_database_url_requires_configuration() -> None:
    with pytest.raises(MissingCredentialsError, match="DATABASE_URL"):
        database_url()
