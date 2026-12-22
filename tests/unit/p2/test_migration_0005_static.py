"""P2-5 / R3: static checks of the migration 0005 v2 PROPOSAL (never executed: it revises the
frozen 0004, so applying it - even in a rolled-back transaction - is outside the authorization).
"""

import re
from dataclasses import fields
from pathlib import Path

import pytest

from pqp.core.fiscal import PeriodKind
from pqp.core.models.pit import XbrlFact
from pqp.market_data.fundamentals import persistence as ps
from pqp.market_data.fundamentals.normalize import StandardFact

ROOT = Path(__file__).resolve().parents[3]
DIR = ROOT / "docs" / "migrations" / "0005"
UP = (DIR / "upgrade.sql").read_text()
DOWN = (DIR / "downgrade.sql").read_text()
GRANTS = (DIR / "grants.sql").read_text()
TABLES = ["fund.xbrl_facts", "fund.filing_publication_events", "fund.fact_conflicts",
          "fund.standardized_facts", "macro.observation_conflicts"]  # fmt: skip


def code(sql: str) -> str:
    return "\n".join(line.split("--", 1)[0] for line in sql.splitlines())


def statements(sql: str) -> list[str]:
    return [s.strip() for s in code(sql).split(";") if s.strip()]


def body(table: str) -> str:
    found = re.search(rf"CREATE TABLE {re.escape(table)} \((.*?)\n\);", code(UP), re.S)
    assert found, table
    return found.group(1)


def columns(table: str) -> set[str]:
    cols = set()
    for line in body(table).splitlines():
        word = line.strip().split(" ", 1)[0]
        if word and word.upper() not in {"CONSTRAINT", "REFERENCES", "CHECK", "UNIQUE"} and \
                re.fullmatch(r"[a-z_]+", word):  # fmt: skip
            cols.add(word)
    return cols


def not_null(table: str, column: str) -> bool:
    line = next(ln for ln in body(table).splitlines() if ln.strip().startswith(column + " "))
    return "NOT NULL" in line


# ---- R3-04 chain -------------------------------------------------------------------------------


def test_chain_and_status() -> None:
    readme = (DIR / "README.md").read_text()
    assert "`0005` / **`0004`**" in readme and "没有执行" in readme and "v1/" in readme
    assert not list((ROOT / "alembic" / "versions").glob("0005*"))
    assert not list((ROOT / "alembic" / "versions").glob("0004*"))  # 0004 still frozen
    assert (DIR / "v1" / "upgrade.sql").exists()  # the v1 proposal is kept, not overwritten


# ---- R3-03 objects, append-only, privileges -------------------------------------------------


def test_upgrade_only_creates_and_revokes() -> None:
    for stmt in statements(UP):
        assert stmt.split()[0].upper() in {"SET", "CREATE", "REVOKE"}, stmt[:60]
    assert "CASCADE" not in code(UP).upper()
    assert re.findall(r"CREATE TABLE (\S+)", code(UP)) == TABLES
    revoke = re.search(r"REVOKE ALL ON TABLE (.*?) FROM PUBLIC", code(UP), re.S)
    assert revoke and [t.strip() for t in revoke.group(1).split(",")] == TABLES


@pytest.mark.parametrize("table", TABLES)
def test_every_table_is_append_only(table: str) -> None:
    assert f"BEFORE UPDATE OR DELETE ON {table}\n    FOR EACH ROW EXECUTE FUNCTION " \
           "public.pqp_forbid_modification()" in UP  # fmt: skip
    assert f"BEFORE TRUNCATE ON {table}\n    FOR EACH STATEMENT EXECUTE FUNCTION " \
           "public.pqp_forbid_modification()" in UP  # fmt: skip


def test_identifiers_fit_postgres() -> None:
    names = re.findall(r"(?:CONSTRAINT|INDEX|TRIGGER) (\w+)", code(UP))
    assert names and all(len(n) <= 63 for n in names)
    constraint_names = re.findall(r"CONSTRAINT (\w+)", code(UP))
    assert len(constraint_names) == len(set(constraint_names))


def test_grants_are_append_only_for_the_runtime_role() -> None:
    granted = re.search(r"GRANT ([A-Z, ]+) ON TABLE (.*?) TO pqp_app", code(GRANTS), re.S)
    assert granted and granted.group(1) == "SELECT, INSERT"
    assert [t.strip() for t in granted.group(2).split(",")] == TABLES
    assert "PUBLIC" not in code(GRANTS) and "UPDATE" not in code(GRANTS).split("GRANT", 1)[1]


def test_publication_basis_check_matches_the_code() -> None:
    check = re.search(r"basis IN \((.*?)\)\)", code(UP), re.S)
    assert check
    allowed = {b.value for b in ps.SEC_PUBLICATION_BASES}
    assert set(re.findall(r"'(\w+)'", check.group(1))) == allowed
    kinds = re.search(r"period_kind IN \((.*?)\)\)", code(UP), re.S)
    assert kinds
    assert set(re.findall(r"'(\w+)'", kinds.group(1))) == {
        k.value for k in PeriodKind if k is not PeriodKind.OTHER
    }


# ---- R3-01 / R3-02 option A structure ---------------------------------------------------------


def test_standardized_facts_hold_reported_values_only() -> None:
    cols = columns("fund.standardized_facts")
    assert not_null("fund.standardized_facts", "xbrl_fact_id")
    removed = {"derivation", "taxonomy", "tag", "accession_no", "form", "is_amendment",
               "filed_on", "published_at", "accepted_at"}  # fmt: skip
    assert not cols & removed
    assert "UNIQUE (xbrl_fact_id, metric, transform_version, metric_map_version)" in UP
    assert "CONSTRAINT uq_standardized_facts_std_key UNIQUE (std_key)" in UP


def test_xbrl_facts_keyed_by_fact_key_without_publication_columns() -> None:
    cols = columns("fund.xbrl_facts")
    assert "CONSTRAINT uq_xbrl_facts_fact_key UNIQUE (fact_key)" in UP
    assert not cols & {"published_at", "accepted_at", "accepted_at_raw"}
    assert {"knowledge_time", "raw_ref_id"} <= cols
    assert "UNIQUE (accession_no, published_at, basis)" in UP
    assert "UNIQUE (fact_key, observed_value)" in UP
    assert "REFERENCES fund.xbrl_facts (fact_key)" in UP


# ---- R3-05 code models vs tables --------------------------------------------------------------


@pytest.mark.parametrize(("row", "table"), [
    (ps.XbrlFactRow, "fund.xbrl_facts"),
    (ps.FilingPublicationEventRow, "fund.filing_publication_events"),
    (ps.FactConflictRow, "fund.fact_conflicts"),
    (ps.StandardizedFactRow, "fund.standardized_facts"),
    (ps.ObservationConflictRow, "macro.observation_conflicts"),
])  # fmt: skip
def test_row_models_match_the_tables_column_for_column(row: type, table: str) -> None:
    generated = {"ingested_at"}  # DEFAULT now() audit column, never written by the code
    assert {f.name for f in fields(row)} == columns(table) - generated


def test_every_xbrl_fact_field_is_stored_or_moved_to_events() -> None:
    moved = {"published_at", "accepted_at", "accepted_at_raw"}  # filing_publication_events
    xbrl = columns("fund.xbrl_facts")
    events = columns("fund.filing_publication_events")
    for name in XbrlFact.model_fields:
        assert name in xbrl or (name in moved and name in events), name


def test_standard_fact_fields_are_stored_or_derivable() -> None:
    derivable = {  # from the source xbrl fact or its publication events
        "accession_no", "form", "is_amendment", "filed_on", "accepted_at", "published_at",
        "taxonomy", "tag", "derivation", "alternates",
    }  # fmt: skip
    renamed = {"kind": "period_kind", "retrieved_at": "knowledge_time",
               "source_fact_key": "xbrl_fact_id", "alternate_fact_keys": "alternates"}  # fmt: skip
    cols = columns("fund.standardized_facts")
    for f in fields(StandardFact):
        if f.name in derivable:
            continue
        assert renamed.get(f.name, f.name) in cols, f.name


# ---- downgrade safety --------------------------------------------------------------------------


def test_downgrade_refuses_with_data_in_any_table_and_drops_children_first() -> None:
    assert "contains data" in DOWN and "CASCADE" not in code(DOWN).upper()
    guarded = re.search(r"ARRAY\[(.*?)\]", code(DOWN), re.S)
    assert guarded and set(re.findall(r"'([\w.]+)'", guarded.group(1))) == set(TABLES)
    drops = re.findall(r"DROP TABLE (\S+);", code(DOWN))
    assert set(drops) == set(TABLES) and len(drops) == len(TABLES)
    # every table is dropped before any table it references
    for table in TABLES:
        for parent in re.findall(r"REFERENCES (fund\.\w+|macro\.\w+)", body(table)):
            if parent in TABLES:
                assert drops.index(table) < drops.index(parent), (table, parent)
