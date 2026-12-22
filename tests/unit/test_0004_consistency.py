"""Migration 0004 proposal vs ORM vs Python enums vs privilege matrix (no database).

The DB-backed counterparts are: alembic check against the applied draft
(integration/test_migration_0004_alembic.py), view vs classify() exhaustively and
evidence trigger vs validate_evidence (integration/test_migration_0004_and_admission.py),
effective role privileges (integration/test_permissions_0004.py).
"""

import re
from enum import StrEnum
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Index, Table

from pqp.core.enums import (
    Admission,
    EvidenceType,
    Interval,
    MaintenanceOperation,
    PriceAdjustment,
    Purpose,
    QualityStatus,
    ReviewDecision,
)
from pqp.market_data.quality.rules import ACTIVE_BAR_RULES, BARS_V1, BARS_V2
from pqp.storage import privileges as pv
from pqp.storage.models import Base

ROOT = Path(__file__).resolve().parents[2]
UP = (ROOT / "docs/migrations/0004/upgrade.sql").read_text()
DOWN = (ROOT / "docs/migrations/0004/downgrade.sql").read_text()
TABLES: dict[str, Table] = dict(Base.metadata.tables)
PENDING = {n: t for n, t in TABLES.items() if t.info.get("pending_revision") == "0004"}


def _in_list(body: str) -> set[str]:
    return set(re.findall(r"'([^']+)'", body))


def sql_checks() -> dict[str, set[str]]:
    return {
        m.group(1): _in_list(m.group(2))
        for m in re.finditer(r"CONSTRAINT (\w+)\s+CHECK \(\w+ IN \(([^)]*)\)\)", UP)
    }


@pytest.mark.parametrize(("constraint", "enum"), [
    ("ck_reviews_interval", Interval),
    ("ck_reviews_priceadjustment", PriceAdjustment),
    ("ck_reviews_reviewdecision", ReviewDecision),
    ("ck_admission_manifests_purpose", Purpose),
    ("ck_maintenance_runs_maintenanceoperation", MaintenanceOperation),
    ("ck_status_snapshot_rows_interval", Interval),
    ("ck_status_snapshot_rows_priceadjustment", PriceAdjustment),
    ("ck_status_snapshot_rows_qualitystatus", QualityStatus),
])  # fmt: skip
def test_sql_enum_checks_equal_python_enums(constraint: str, enum: type[StrEnum]) -> None:
    assert sql_checks()[constraint] == {m.value for m in enum}


def test_every_sql_enum_check_is_covered() -> None:
    assert len(sql_checks()) == 8


def test_evidence_types_in_trigger_equal_python() -> None:
    m = re.search(r"etype NOT IN\s*\(([^)]*)\)", UP)
    assert m and _in_list(m.group(1)) == {e.value for e in EvidenceType}


def test_view_admission_values_equal_python() -> None:
    case = UP[UP.index("CREATE VIEW curated.v_bar_admission") :]
    case = case[: case.index("END AS admission,")]
    assert set(re.findall(r"THEN '(\w+)'", case)) == {a.value for a in Admission}


def _orm_names(table: Table) -> set[str]:
    names = {str(c.name) for c in table.constraints if c.name is not None}
    return names | {str(i.name) for i in table.indexes}


def _sql_names(table: Table) -> set[str]:
    start = UP.index(f"CREATE TABLE {table.schema}.{table.name} (")
    body = UP[start : UP.index("\n);", start)]
    names = set(re.findall(r"CONSTRAINT (\w+)", body))
    names |= set(
        re.findall(rf"CREATE (?:UNIQUE )?INDEX (\w+) ON {table.schema}\.{table.name}\b", UP)
    )
    return names


@pytest.mark.parametrize("name", sorted(PENDING))
def test_orm_constraint_and_index_names_equal_sql(name: str) -> None:
    """Primary keys, foreign keys, checks and indexes carry the same names in the ORM and
    in the proposal SQL (alembic check compares structure; this pins the names, too)."""
    assert _orm_names(PENDING[name]) == _sql_names(PENDING[name])


@pytest.mark.parametrize("name", sorted(PENDING))
def test_orm_columns_equal_sql(name: str) -> None:
    table = PENDING[name]
    start = UP.index(f"CREATE TABLE {name} (")
    body = UP[start : UP.index("\n);", start)]
    cols = re.findall(
        r"^    (\w+)\s+(?:bigint|uuid|varchar|timestamptz|jsonb|text|char|smallint)", body, re.M
    )
    assert cols == list(table.c.keys())


def test_partial_unique_indexes_match() -> None:
    idx = {str(i.name): i for t in PENDING.values() for i in t.indexes if i.unique}
    assert set(idx) == {"uq_rule_sets_one_active", "uq_maintenance_runs_reverts"}
    for name, index in idx.items():
        where = str(index.dialect_options["postgresql"]["where"])
        assert re.search(rf"CREATE UNIQUE INDEX {name} ON .*\n?\s*WHERE {re.escape(where)};", UP)
        assert isinstance(index, Index)


def test_seeded_rule_sets_and_downgrade_guard_agree_with_code() -> None:
    assert ACTIVE_BAR_RULES is BARS_V2
    assert {BARS_V1.version, BARS_V2.version} == {"bars-v1", "bars-v2"}
    assert "version = 'bars-v1'" in DOWN and "version = 'bars-v2'" in DOWN
    assert "details ->> 'rule_version'" in DOWN and "components ->> 'rule_version'" in DOWN


# ---- privilege matrix ------------------------------------------------------------------------

APPEND_ONLY = {
    "raw.payloads", "md.bar_revisions", "ref.registry_events", "dq.provider_status",
    "dq.events", "dq.cross_validations", "dq.quality_scores",
}  # fmt: skip


def test_privilege_matrix_covers_every_relation() -> None:
    assert set(pv.APP_PRIVILEGES) == set(TABLES) | {"curated.v_bar_admission"}
    assert set(pv.PENDING_0004) == set(PENDING) | {"curated.v_bar_admission"}
    assert set(pv.REVIEWER_PRIVILEGES) <= set(pv.APP_PRIVILEGES)


def test_privilege_matrix_least_privilege() -> None:
    allowed = {"SELECT", "INSERT", "UPDATE", "DELETE"}
    for matrix in (pv.APP_PRIVILEGES, pv.REVIEWER_PRIVILEGES):
        assert all(set(p) <= allowed and "SELECT" in p for p in matrix.values())
    for name in APPEND_ONLY | {"dq.admission_manifests"}:
        assert set(pv.APP_PRIVILEGES[name]) <= {"SELECT", "INSERT"}, name
    for name in ("dq.reviews", "dq.rule_sets", "dq.maintenance_runs", "dq.status_snapshot_rows"):
        assert pv.APP_PRIVILEGES[name] == ("SELECT",), name
    assert "DELETE" not in pv.APP_PRIVILEGES["md.bars"]
    writes = {n for n, p in pv.REVIEWER_PRIVILEGES.items() if set(p) - {"SELECT"}}
    assert writes == {"dq.reviews"} and pv.REVIEWER_PRIVILEGES["dq.reviews"] == ("SELECT", "INSERT")


def test_grants_sql_never_grants_dangerous_privileges() -> None:
    grants = (ROOT / "docs/migrations/0004/grants.sql").read_text()
    lines = [ln for ln in grants.splitlines() if ln.startswith("GRANT")]
    assert lines and not [
        ln for ln in lines if re.search(r"TRUNCATE|REFERENCES|TRIGGER|ALL|PUBLIC", ln)
    ]
    assert "REVOKE ALL ON TABLE dq.reviews" in UP and "FROM PUBLIC" in UP


# ---- trigger function hardening (R1.2.1 review) ----------------------------------------------


def test_every_0004_function_pins_search_path_with_pg_temp_last() -> None:
    heads = re.findall(r"CREATE FUNCTION (\S+)\(\) RETURNS trigger(.*?)AS \$\$", UP, re.S)
    assert {h[0] for h in heads} == {
        "dq.pqp_validate_review", "dq.pqp_rule_set_immutable", "md.pqp_require_bars_write_lock",
    }  # fmt: skip
    for name, attrs in heads:
        assert "SET search_path = pg_catalog, pg_temp" in attrs, name
        assert "SECURITY DEFINER" not in attrs, name


def test_catalog_references_are_schema_qualified() -> None:
    bodies = "\n".join(re.findall(r"AS \$\$(.*?)\$\$;", UP, re.S))
    for obj in ("pg_locks", "pg_roles", "pg_backend_pid", "pg_has_role"):
        assert not re.search(rf"(?<!pg_catalog\.)\b{obj}\b", bodies), obj


def test_write_guard_predicate_equals_code_guard() -> None:
    import inspect

    from pqp.storage import locks

    body = re.search(r"md\.pqp_require_bars_write_lock\(\).*?AS \$\$(.*?)\$\$;", UP, re.S)
    assert body
    sql_pred = " ".join(body.group(1).split())
    code = " ".join(inspect.getsource(locks.assert_xact_lock_held).replace('"', "").split())
    for part in ("locktype = 'advisory'", "mode = 'ExclusiveLock'", "granted",
                 "pid = pg_catalog.pg_backend_pid()", "objsubid = 1"):  # fmt: skip
        assert part in sql_pred and part in code, part
    assert "classid = 1 AND objid = 3006032705" in sql_pred
    assert (
        "FOR EACH STATEMENT" in UP
        and "BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON md.bars" in UP
    )


# ---- bounded lock waits (Phase 3B-F2-1) -------------------------------------------------------


def _first_statement(sql: str) -> str:
    lines = [
        ln.strip() for ln in sql.splitlines() if ln.strip() and not ln.strip().startswith("--")
    ]
    return lines[0]


@pytest.mark.parametrize("name", ["upgrade.sql", "downgrade.sql"])
def test_lock_timeout_is_the_first_statement(name: str) -> None:
    sql = (ROOT / "docs/migrations/0004" / name).read_text()
    assert _first_statement(sql) == "SET LOCAL lock_timeout = '10s';"
    assert len(re.findall(r"^SET ", sql, re.M)) == 1  # nothing else changes session settings


def test_draft_embeds_the_bounded_scripts() -> None:
    draft = (ROOT / "docs/migrations/0004/0004_reviews_rules_admission.py.draft").read_text()
    assert draft.count("SET LOCAL lock_timeout = '10s';") == 2


# ---- revoke.sql is the exact inverse of grants.sql + roles.sql (Phase 3B-F2-2a) -----------------


def _gen() -> Any:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "gen0004_rev", ROOT / "scripts" / "gen_migration_0004.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize(
    ("app", "reviewer"), [("pqp_app", "pqp_reviewer"), ("zz_f22_app", "zz_f22_reviewer")]
)
def test_revoke_covers_every_grant(app: str, reviewer: str) -> None:
    gen = _gen()
    grants, roles, revoke = (
        gen.grants_sql("pqp", app, reviewer),
        gen.roles_sql("pqp", app, reviewer),
        gen.revoke_sql("pqp", app, reviewer),
    )
    executable = "\n".join(ln for ln in revoke.splitlines() if not ln.lstrip().startswith("--"))
    covered_schemas = set(
        re.search(r"REVOKE ALL ON ALL TABLES IN SCHEMA ([\w, ]+) FROM", executable)
        .group(1)
        .split(", ")
    )  # type: ignore[union-attr]
    for line in grants.splitlines():
        m = re.match(r"GRANT ([A-Z, ]+) ON (TABLE|SCHEMA) ([\w., ]+) TO (\w+);", line)
        if not m:
            continue
        assert m.group(4) in (app, reviewer)
        objects = [o.strip() for o in m.group(3).split(",")]
        if m.group(2) == "TABLE":
            assert {o.split(".")[0] for o in objects} <= covered_schemas, line
        else:
            assert re.search(rf"REVOKE ALL ON SCHEMA [\w, ]*\b{objects[0]}\b", executable), line
    assert "GRANT CONNECT ON DATABASE %I" in roles and "REVOKE ALL ON DATABASE %I" in executable
    for kind in ("TABLES", "SEQUENCES", "FUNCTIONS"):
        assert f"REVOKE ALL ON ALL {kind} IN SCHEMA" in executable
    assert f"FROM {app}, {reviewer}" in executable
    assert not re.search(
        r"\bDROP\b|\bPUBLIC\b|\bCASCADE\b", executable
    )  # revokes only; never drops or touches PUBLIC


def test_revoke_sql_file_is_rendered_for_the_production_names() -> None:
    revoke = (ROOT / "docs/migrations/0004/revoke.sql").read_text()
    assert "FROM pqp_app, pqp_reviewer" in revoke and "zz_" not in revoke
