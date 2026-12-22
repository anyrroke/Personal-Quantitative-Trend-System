# ruff: noqa: E501 - long SQL literals
"""Role model of migration 0004 (roles.sql + grants.sql) with REAL roles on the *_test DB.

Everything runs in a TEST_SUPERUSER_URL transaction that is ALWAYS rolled back: the roles
zz_perm_app / zz_* (and pqp_reviewer, only if absent) are created inside it and never committed.
Objects are created as the owner role `pqp` (SET ROLE), exactly as in production.
"""

import importlib.util
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from pqp.core.enums import Interval, PriceAdjustment, QualityStatus
from pqp.market_data.history import store
from pqp.storage import privileges as pv
from pqp.storage.locks import acquire_xact_lock
from pqp.storage.models import md
from tests.integration.conftest import ROOT
from tests.integration.test_migration_0004_and_admission import (
    FILING,
    REVIEW_SQL,
    T0,
    UPGRADE,
    as_user,
    review_params,
    run_script,
)

pytestmark = pytest.mark.integration

# The runtime role is a dedicated test name; the reviewer group must stay `pqp_reviewer`
# because the 0004 evidence trigger checks that name for CONFIRMED_REAL. It is only created
# (if absent) inside the rolled-back transaction and is never committed, altered or dropped.
PERM_APP = "zz_perm_app"
REVIEWER = pv.REVIEWER


def _render() -> tuple[str, str]:
    spec = importlib.util.spec_from_file_location("gen0004", ROOT / "scripts/gen_migration_0004.py")
    assert spec and spec.loader
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    return gen.roles_sql(pv.OWNER, PERM_APP, REVIEWER), gen.grants_sql(pv.OWNER, PERM_APP, REVIEWER)


ROLES, GRANTS = _render()
ALL_PRIVS = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
AUDIT_TABLES = (
    "dq.reviews", "dq.rule_sets", "dq.admission_manifests", "dq.maintenance_runs",
    "dq.status_snapshot_rows", "dq.events", "dq.quality_scores", "dq.provider_status",
    "dq.cross_validations", "raw.payloads", "md.bar_revisions", "ref.registry_events",
)  # fmt: skip


def denied(conn: Connection, sql: str, params: dict[str, Any] | None = None) -> str:
    """Run `sql` in a savepoint; it must fail. Returns 'SQLSTATE message'."""
    sp = conn.begin_nested()
    try:
        conn.execute(text(sql), params or {})
    except DBAPIError as exc:
        sp.rollback()
        return f"{getattr(exc.orig, 'sqlstate', '')} {exc.orig}"
    sp.rollback()
    raise AssertionError(f"unexpectedly allowed: {sql}")


@pytest.fixture
def db(su: Connection) -> Iterator[dict[str, Any]]:
    """Roles + 0004 objects (owned by pqp) + grants + one instrument with a bar, all inside
    the always-rolled-back superuser transaction."""
    run_script(su, ROLES)
    su.execute(text("SET ROLE pqp"))
    run_script(su, UPGRADE)
    run_script(su, GRANTS)
    run_script(su, GRANTS)  # re-runnable
    iid = su.execute(
        text(
            "INSERT INTO ref.instruments (canonical_symbol, market, asset_type, currency, value_unit, is_tradable, "
            "has_financial_statements) VALUES ('ZZPRM', 'US', 'STOCK', 'USD', 'PRICE', true, true) RETURNING instrument_id"
        )
    ).scalar_one()
    raw = su.execute(
        text(
            "INSERT INTO raw.payloads (source, endpoint, received_at, payload_text, payload_sha256) "
            "VALUES ('yfinance', 'test', now(), 'test', repeat('0', 64)) RETURNING raw_id"
        )
    ).scalar_one()
    su.execute(text("SELECT pg_advisory_xact_lock(7301000001)"))  # 0004 md.bars write guard
    su.execute(
        text(
            "INSERT INTO md.bars (instrument_id, source, interval, adjustment, bar_start_ts, open, high, low, close, "
            "volume, source_ts, received_at, quality_status, is_final, raw_ref_id) VALUES (:i, 'yfinance', '1d', "
            "'SPLIT', :ts, 10, 11, 9, 10, 100, :ts, :ts, 'SUSPECT', true, :r)"
        ),
        {"i": iid, "ts": T0, "r": raw},
    )
    su.execute(text("RESET ROLE"))
    su.execute(text("CREATE ROLE zz_rev_member LOGIN IN ROLE pqp_reviewer"))
    su.execute(text("CREATE ROLE zz_rev_outsider LOGIN"))
    yield {"iid": iid, "raw": raw}
    as_user(su, None)


# ---- the matrix as PostgreSQL sees it ---------------------------------------------------------


def test_effective_privileges_equal_the_matrix(su: Connection, db: dict[str, Any]) -> None:
    rels = {
        f"{r.nspname}.{r.relname}"
        for r in su.execute(
            text(
                "SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relkind IN ('r', 'v', 'p') AND n.nspname = ANY(:s)"
            ),
            {"s": list(pv.SCHEMAS)},
        )
    }
    assert rels == set(pv.APP_PRIVILEGES)  # every table/view is covered, nothing extra
    for role, matrix in (
        (PERM_APP, pv.APP_PRIVILEGES),
        ("zz_rev_member", pv.REVIEWER_PRIVILEGES),  # inherited through pqp_reviewer
    ):
        for rel in sorted(rels):
            for p in ALL_PRIVS:
                has = su.execute(
                    text("SELECT has_table_privilege(:r, :t, :p)"), {"r": role, "t": rel, "p": p}
                ).scalar_one()
                assert has == (p in matrix.get(rel, ())), (role, rel, p)
    for rel in pv.PENDING_0004:  # nothing on the new objects for PUBLIC
        acl = su.execute(
            text(
                "SELECT count(*) FROM pg_class c, aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) a "
                "WHERE c.oid = CAST(:t AS regclass) AND a.grantee = 0"
            ),
            {"t": rel},
        ).scalar_one()
        assert acl == 0, rel
    for fn in ("dq.pqp_validate_review()", "dq.pqp_rule_set_immutable()"):
        assert not su.execute(
            text("SELECT has_function_privilege('zz_rev_outsider', :f, 'EXECUTE')"), {"f": fn}
        ).scalar_one()
    roles = {
        r.rolname: r
        for r in su.execute(
            text(
                "SELECT rolname, rolsuper, rolcreaterole, rolcreatedb, rolbypassrls, rolcanlogin FROM pg_roles "
                "WHERE rolname IN ('pqp', 'zz_perm_app', 'pqp_reviewer')"
            )
        )
    }
    assert not any(r.rolsuper or r.rolcreaterole or r.rolbypassrls for r in roles.values())
    assert roles[PERM_APP].rolcanlogin and not roles["pqp_reviewer"].rolcanlogin
    for who in ("pqp", PERM_APP):
        assert not su.execute(
            text("SELECT pg_has_role(:w, 'pqp_reviewer', 'MEMBER')"), {"w": who}
        ).scalar_one()


def test_grants_refuse_when_app_is_a_reviewer(su: Connection, db: dict[str, Any]) -> None:
    su.execute(text(f"GRANT pqp_reviewer TO {PERM_APP}"))
    su.execute(text("SET ROLE pqp"))
    sp = su.begin_nested()
    with pytest.raises(psycopg.Error, match="must not be members of pqp_reviewer"):
        run_script(su, GRANTS)
    sp.rollback()
    su.execute(text("RESET ROLE"))


# ---- application account ----------------------------------------------------------------------


def test_app_cannot_forge_reviews_or_audit_rows(su: Connection, db: dict[str, Any]) -> None:
    as_user(su, PERM_APP)
    params = review_params(db["iid"], T0, "CONFIRMED_REAL", FILING)
    assert denied(su, REVIEW_SQL, params).startswith("42501")  # no INSERT at all
    assert denied(su, REVIEW_SQL, {**params, "d": "NEEDS_SECOND_SOURCE", "e": "{}"}).startswith(
        "42501"
    )
    assert denied(
        su,
        "INSERT INTO dq.maintenance_runs (run_id, operation, operator, reason, source, snapshot_rows, snapshot_sha256) "
        "VALUES (gen_random_uuid(), 'APPLY_ADJUSTED_STATUS', 'x', 'x', 'yfinance', 0, repeat('0', 64))",
    ).startswith("42501")
    assert denied(
        su,
        "INSERT INTO dq.status_snapshot_rows VALUES (gen_random_uuid(), :i, 'yfinance', '1d', 'SPLIT', now(), 'VALID', 1, now())",
        {"i": db["iid"]},
    ).startswith("42501")
    assert denied(
        su,
        "INSERT INTO dq.rule_sets (version, kind, description, definition) VALUES ('bars-v9', 'bars', 'x', '{}')",
    ).startswith("42501")
    assert denied(
        su, "UPDATE dq.rule_sets SET retired_at = now() WHERE version = 'bars-v2'"
    ).startswith("42501")
    # even with an INSERT grant (misconfiguration), the trigger still refuses CONFIRMED_REAL
    as_user(su, None)
    su.execute(text(f"GRANT INSERT ON dq.reviews TO {PERM_APP}"))
    as_user(su, PERM_APP)
    assert "requires membership in role pqp_reviewer" in denied(su, REVIEW_SQL, params)


@pytest.mark.parametrize("table", AUDIT_TABLES)
def test_app_cannot_update_delete_truncate_audit_tables(
    su: Connection, db: dict[str, Any], table: str
) -> None:
    schema, name = table.split(".")
    col = su.execute(
        text(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = :s "
            "AND table_name = :t AND ordinal_position = 2"
        ),
        {"s": schema, "t": name},
    ).scalar_one()
    as_user(su, PERM_APP)
    for sql in (
        f"UPDATE {table} SET {col} = {col}",
        f"DELETE FROM {table}",
        f"TRUNCATE {table}",
    ):
        assert denied(su, sql).startswith("42501"), sql


def test_app_cannot_alter_or_bulk_remove_bars(su: Connection, db: dict[str, Any]) -> None:
    as_user(su, PERM_APP)
    for sql in (
        "ALTER TABLE md.bars DISABLE TRIGGER trg_20_set_updated_at",
        "ALTER TABLE md.bars DISABLE TRIGGER ALL",
        "ALTER TABLE dq.reviews DISABLE TRIGGER trg_10_validate_review",
        "DROP TRIGGER trg_append_only_row ON dq.reviews",
        "DELETE FROM md.bars",
        "TRUNCATE md.bars",
        "CREATE TABLE md.zz_side_table (x int)",
        "CREATE OR REPLACE FUNCTION public.pqp_forbid_modification() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END $$",
    ):
        assert denied(su, sql).startswith("42501"), sql


def test_app_runtime_write_paths_work(su: Connection, db: dict[str, Any]) -> None:
    """The real store functions, as pqp_app, under the md.bars write lock."""
    as_user(su, PERM_APP)
    with Session(bind=su, join_transaction_mode="create_savepoint") as s:
        acquire_xact_lock(s, wait=False)
        row = s.query(md.Bar).one()
        bar = store._to_bar(row).model_copy(update={"close": row.close + 1})
        counts = store.upsert_bars(s, [bar])  # value change -> revision trigger as invoker
        assert counts.updated == 1
        store.set_bar_quality(
            s,
            (db["iid"], "yfinance", Interval.D1, PriceAdjustment.SPLIT),
            {row.bar_start_ts: (QualityStatus.VALID, 90)},
        )
        s.commit()  # releases the session savepoint into the outer (rolled-back) transaction
    assert su.execute(text("SELECT count(*) FROM md.bar_revisions")).scalar_one() == 1
    su.execute(
        text(
            "INSERT INTO dq.events (check_type, severity, message) VALUES ('MISSING', 'WARNING', 'perm test')"
        )
    )
    su.execute(
        text(
            "INSERT INTO dq.admission_manifests VALUES (gen_random_uuid(), now(), 'BACKTEST', NULL, '{}', 0, 0, '[]')"
        )
    )
    assert (
        su.execute(text("SELECT admission FROM curated.v_bar_admission")).scalar_one() == "ADMITTED"
    )
    assert su.execute(text("SELECT count(*) FROM dq.rule_sets")).scalar_one() == 2


# ---- reviewers ---------------------------------------------------------------------------------


def test_reviewer_can_only_append_reviews(su: Connection, db: dict[str, Any]) -> None:
    as_user(su, "zz_rev_member")
    su.execute(text(REVIEW_SQL), review_params(db["iid"], T0, "CONFIRMED_REAL", FILING))
    assert (
        su.execute(text("SELECT admission FROM curated.v_bar_admission")).scalar_one()
        == "ADMITTED_REVIEWED"
    )
    for sql in (
        "UPDATE dq.reviews SET decision = 'CONFIRMED_ERROR'",
        "DELETE FROM dq.reviews",
        "TRUNCATE dq.reviews",
        "UPDATE md.bars SET quality_status = 'VALID'",
        "INSERT INTO dq.admission_manifests VALUES (gen_random_uuid(), now(), 'BACKTEST', NULL, '{}', 0, 0, '[]')",
        "INSERT INTO dq.maintenance_runs (run_id, operation, operator, reason, source, snapshot_rows, snapshot_sha256) "
        "VALUES (gen_random_uuid(), 'APPLY_ADJUSTED_STATUS', 'x', 'x', 'yfinance', 0, repeat('0', 64))",
        "SELECT * FROM raw.payloads",
    ):
        assert denied(su, sql).startswith("42501"), sql
    # cannot sign as somebody else
    assert "reviewer must be the login" in denied(
        su,
        REVIEW_SQL,
        {**review_params(db["iid"], T0, "CONFIRMED_REAL", FILING), "who": "zz_rev_outsider"},
    )


def test_non_member_login_cannot_confirm_real(su: Connection, db: dict[str, Any]) -> None:
    su.execute(text("GRANT USAGE ON SCHEMA dq, ref TO zz_rev_outsider"))
    su.execute(text("GRANT SELECT, INSERT ON dq.reviews TO zz_rev_outsider"))
    su.execute(text("GRANT SELECT ON ref.data_sources TO zz_rev_outsider"))
    as_user(su, "zz_rev_outsider")
    assert "requires membership in role pqp_reviewer" in denied(
        su, REVIEW_SQL, review_params(db["iid"], T0, "CONFIRMED_REAL", FILING)
    )


def test_owner_trust_boundary_is_documented(su: Connection, db: dict[str, Any]) -> None:
    """Known limit: the OWNER can disable triggers (PostgreSQL semantics). That is why the
    application must run as pqp_app, never as the owner. This test pins the fact."""
    as_user(su, pv.OWNER)
    sp = su.begin_nested()
    su.execute(text("ALTER TABLE dq.reviews DISABLE TRIGGER trg_10_validate_review"))
    sp.rollback()
    assert not su.execute(text("SELECT pg_has_role('pqp', 'pqp_reviewer', 'MEMBER')")).scalar_one()
