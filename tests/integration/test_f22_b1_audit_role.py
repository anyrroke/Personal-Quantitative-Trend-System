# ruff: noqa: E501 - long SQL literals
"""Phase 3B-F2-2b-1: the two audit-login privilege models compared on pqp_test.

Roles are created ONLY inside superuser transactions that are always rolled back; after
each test a fresh connection verifies that no role is left behind. Production is never
contacted and no production role is created.
"""

import importlib.util
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, Engine, text

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("f22", ROOT / "scripts" / "f22.py")
assert _spec and _spec.loader
f22 = importlib.util.module_from_spec(_spec)
sys.modules["f22"] = f22
_spec.loader.exec_module(f22)

ROLES = {"predefined": "zz_f22b_ro_pre", "scoped": "zz_f22b_ro_sc"}
ALL_TEST_ROLES = (*ROLES.values(), "zz_f22b_scram")


@pytest.fixture
def tx(su_engine: Engine) -> Iterator[Connection]:
    """Superuser transaction on pqp_test that is ALWAYS rolled back, then a residue check."""
    with su_engine.connect() as c:
        trans = c.begin()
        try:
            assert c.execute(text("SELECT current_database()")).scalar_one() == "pqp_test"
            pre = c.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = ANY(:r)"), {"r": list(ALL_TEST_ROLES)}
            ).first()
            assert not pre, "a test role already exists; refusing to touch it"
            yield c
        finally:
            trans.rollback()
    with su_engine.connect() as fresh:  # residue check in a new session
        left = fresh.execute(
            text("SELECT count(*) FROM pg_roles WHERE rolname = ANY(:r)"),
            {"r": list(ALL_TEST_ROLES)},
        ).scalar_one()
        assert left == 0, "test role left behind after rollback"


def make_role(c: Connection, model: str) -> str:
    role = ROLES[model]
    for stmt in f22.audit_role_create_sql(role).split(";\n"):
        c.execute(text(stmt.rstrip(";")))
    grants = f22.audit_grants_sql(model, "pqp_test", role)
    if model == "scoped":
        c.execute(text("SET ROLE pqp"))  # the owner grants, exactly as in production
    for stmt in grants.splitlines():
        c.execute(text(stmt.rstrip(";")))
    c.execute(text("RESET ROLE"))
    return role


def facts(c: Connection, role: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    raw = c.connection.dbapi_connection
    with raw.cursor() as cur:  # type: ignore[union-attr]
        cur.execute(f22.AUDIT_ROLE_SQL, {"r": role})
        cols = [d.name for d in cur.description]
        attrs = dict(zip(cols, cur.fetchone(), strict=True))
        cur.execute(f22.AUDIT_MATRIX_SQL, {"r": role, "s": list(f22.AUDIT_SCHEMAS)})
        cols = [d.name for d in cur.description]
        matrix = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
    return attrs, matrix


def sqlstate(c: Connection, stmt: str) -> str:
    sp = c.begin_nested()
    try:
        c.execute(text(stmt))
    except Exception as exc:
        sp.rollback()
        return str(getattr(getattr(exc, "orig", exc), "sqlstate", "?"))
    sp.rollback()
    return "OK"


# ---- the two models -------------------------------------------------------------------------------


@pytest.mark.parametrize("model", ["predefined", "scoped"])
def test_both_models_give_read_only_access_to_every_data_relation(
    tx: Connection, model: str
) -> None:
    role = make_role(tx, model)
    attrs, matrix = facts(tx, role)
    assert len(matrix) >= 54 and {m["kind"] for m in matrix} >= {"r", "S"}
    assert f22.audit_role_problems(attrs, matrix, model) == []  # read everything, write nothing


def test_predefined_model_also_reads_objects_nobody_granted(tx: Connection) -> None:
    """pg_read_all_data covers FUTURE tables automatically and every database the login can
    CONNECT to (postgres and template1 through PUBLIC): reads beyond what was granted."""
    role = make_role(tx, "predefined")
    tx.execute(text("SET ROLE pqp"))
    tx.execute(text("CREATE TABLE md.zz_f22b_future (x int)"))
    tx.execute(text("RESET ROLE"))
    assert tx.execute(
        text("SELECT has_table_privilege(:r, 'md.zz_f22b_future', 'SELECT')"), {"r": role}
    ).scalar_one()
    reach = dict(
        tx.execute(
            text(
                "SELECT datname, has_database_privilege(:r, datname, 'CONNECT') FROM pg_database WHERE datallowconn ORDER BY 1"
            ),
            {"r": role},
        ).all()
    )
    assert reach == {"postgres": True, "pqp": False, "pqp_test": True, "template1": True}
    # every table in any reachable database is readable without a grant in that database
    assert tx.execute(
        text(
            "SELECT bool_and(has_table_privilege(:r, c.oid, 'SELECT')) FROM pg_class c WHERE c.relkind = 'r' AND c.relnamespace::regnamespace::text NOT IN ('pg_catalog', 'information_schema', 'pg_toast')"
        ),
        {"r": role},
    ).scalar_one()


def test_scoped_model_reads_only_what_was_granted(tx: Connection) -> None:
    role = make_role(tx, "scoped")
    tx.execute(text("SET ROLE pqp"))
    tx.execute(text("CREATE TABLE md.zz_f22b_future (x int)"))
    tx.execute(text("RESET ROLE"))
    # a table created after the grant is NOT readable: grants must be re-run after migrations
    assert not tx.execute(
        text("SELECT has_table_privilege(:r, 'md.zz_f22b_future', 'SELECT')"), {"r": role}
    ).scalar_one()
    reach = dict(
        tx.execute(
            text(
                "SELECT datname, has_database_privilege(:r, datname, 'CONNECT') FROM pg_database WHERE datallowconn ORDER BY 1"
            ),
            {"r": role},
        ).all()
    )
    assert reach == {
        "postgres": True,
        "pqp": False,
        "pqp_test": True,
        "template1": True,
    }  # PUBLIC CONNECT unchanged
    # outside the granted database the scoped login has only what PUBLIC has: no membership,
    # so a table owned by another role elsewhere is unreadable (shown here with a fresh schema)
    tx.execute(text("CREATE SCHEMA zz_f22b_other"))
    tx.execute(text("CREATE TABLE zz_f22b_other.secret (x int)"))
    assert not tx.execute(
        text("SELECT has_table_privilege(:r, 'zz_f22b_other.secret', 'SELECT')"), {"r": role}
    ).scalar_one()
    assert not tx.execute(
        text("SELECT pg_has_role(:r, 'pg_read_all_data', 'MEMBER')"), {"r": role}
    ).scalar_one()


# ---- what pg_dump needs, and nothing else ------------------------------------------------------------


@pytest.mark.parametrize("model", ["predefined", "scoped"])
def test_login_can_do_what_pg_dump_needs_and_cannot_write(tx: Connection, model: str) -> None:
    role = make_role(tx, model)
    tables = [r[0] for r in tx.execute(text(
        "SELECT format('%I.%I', n.nspname, c.relname) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = ANY(:s) AND c.relkind = 'r' ORDER BY 1"), {"s": list(f22.AUDIT_SCHEMAS)})]  # fmt: skip
    seqs = [r[0] for r in tx.execute(text(
        "SELECT format('%I.%I', schemaname, sequencename) FROM pg_sequences WHERE schemaname = ANY(:s) ORDER BY 1"), {"s": list(f22.AUDIT_SCHEMAS)})]  # fmt: skip
    tx.execute(text(f"SET SESSION AUTHORIZATION {role}"))
    for t in tables:  # pg_dump: LOCK TABLE ... ACCESS SHARE, then read
        tx.execute(text(f"LOCK TABLE {t} IN ACCESS SHARE MODE"))
        tx.execute(text(f"SELECT * FROM {t} LIMIT 0"))
    for s in seqs:  # pg_dump: sequence state
        tx.execute(text(f"SELECT last_value, is_called FROM {s}"))
    assert tx.execute(text("SELECT pg_export_snapshot()")).scalar_one()
    for stmt in (
        "INSERT INTO ref.exchanges (mic, name, country, timezone) VALUES ('ZZZZ', 'x', 'US', 'UTC')",
        "UPDATE md.bars SET close = close",
        "DELETE FROM raw.payloads",
        "TRUNCATE dq.events",
        "CREATE TABLE md.zz_f22b_t (x int)",
        "CREATE TEMP TABLE zz_f22b_tmp (x int)",
        "SELECT nextval('dq.events_event_id_seq')",
        "SELECT setval('dq.events_event_id_seq', 1)",
        "ALTER TABLE md.bars DISABLE TRIGGER trg_05_require_write_lock",
        "CREATE SCHEMA zz_f22b_s",
    ):
        assert sqlstate(tx, stmt) in ("42501", "42P01"), (
            stmt
        )  # permission denied (or object absent at 0003)
    # known residual: advisory locks need no privilege (the tool never calls them)
    assert sqlstate(tx, "SELECT pg_advisory_xact_lock(424242)") == "OK"
    tx.execute(text("RESET SESSION AUTHORIZATION"))


# ---- client-side SCRAM verifier ----------------------------------------------------------------------


def test_scram_verifier_matches_libpq_and_is_stored_verbatim(tx: Connection) -> None:
    raw = tx.connection.dbapi_connection
    libpq = raw.pgconn.encrypt_password(
        b"Zz-f22b-test-password", b"zz_f22b_scram", b"scram-sha-256"
    ).decode()  # type: ignore[union-attr]
    m = re.fullmatch(r"SCRAM-SHA-256\$(\d+):([^$]+)\$.+", libpq)
    assert m
    import base64

    ours = f22.scram_verifier(
        "Zz-f22b-test-password", salt=base64.b64decode(m.group(2)), iterations=int(m.group(1))
    )
    assert ours == libpq  # identical to libpq's PQencryptPasswordConn
    verifier = f22.scram_verifier("Zz-f22b-test-password")
    with raw.cursor() as cur:  # type: ignore[union-attr]
        from psycopg import sql

        cur.execute(
            sql.SQL("CREATE ROLE zz_f22b_scram LOGIN PASSWORD {}").format(sql.Literal(verifier))
        )
    assert (
        tx.execute(
            text("SELECT rolpassword FROM pg_authid WHERE rolname = 'zz_f22b_scram'")
        ).scalar_one()
        == verifier
    )
