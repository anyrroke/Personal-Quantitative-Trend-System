# ruff: noqa: E501 - long literals
"""Phase 3B-F2-2b-1: audit-login building blocks of scripts/f22.py (no database)."""

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("f22", ROOT / "scripts" / "f22.py")
assert _spec and _spec.loader
f22 = importlib.util.module_from_spec(_spec)
sys.modules["f22"] = f22
_spec.loader.exec_module(f22)


def test_role_attributes_are_minimal() -> None:
    sql = f22.audit_role_create_sql("zz_x")
    assert (
        "LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT CONNECTION LIMIT 3"
        in sql
    )
    assert "default_transaction_read_only = on" in sql and "PASSWORD" not in sql


def test_predefined_model_sql() -> None:
    sql = f22.audit_grants_sql("predefined", "pqp", "zz_x")
    assert sql.splitlines() == [
        "GRANT pg_read_all_data TO zz_x WITH INHERIT TRUE, SET FALSE, ADMIN FALSE;",
        "GRANT CONNECT ON DATABASE pqp TO zz_x;",
    ]


def test_scoped_model_sql_grants_only_read_privileges() -> None:
    sql = f22.audit_grants_sql("scoped", "pqp", "zz_x")
    assert "pg_read_all_data" not in sql and "DEFAULT PRIVILEGES" not in sql and "PUBLIC" not in sql
    for line in sql.splitlines():
        assert re.match(
            r"GRANT (CONNECT ON DATABASE pqp|USAGE ON SCHEMA [\w, ]+|SELECT ON ALL (TABLES|SEQUENCES) IN SCHEMA [\w, ]+) TO zz_x;$",
            line,
        ), line
    assert (
        "public" not in sql.split("USAGE ON SCHEMA")[1].split("\n")[0]
    )  # public USAGE comes from PUBLIC


@pytest.mark.parametrize("model", ["predefined", "scoped"])
def test_revoke_is_the_inverse(model: str) -> None:
    grant, revoke = (
        f22.audit_grants_sql(model, "pqp", "zz_x"),
        f22.audit_revoke_sql(model, "pqp", "zz_x"),
    )
    assert all(
        line.startswith("REVOKE ") and line.endswith("FROM zz_x;") for line in revoke.splitlines()
    )
    if model == "predefined":
        assert "REVOKE pg_read_all_data FROM zz_x;" in revoke
    for kind in ("TABLES", "SEQUENCES") if model == "scoped" else ():
        assert f"ALL {kind} IN SCHEMA" in grant and f"ALL {kind} IN SCHEMA" in revoke
    assert "DATABASE pqp" in revoke


GOOD = {"rolsuper": False, "rolcreaterole": False, "rolcreatedb": False, "rolreplication": False, "rolbypassrls": False,
        "rolinherit": True, "rolconnlimit": 3, "member_of": [], "db_create": False, "db_temp": False, "schemas_create": 0}  # fmt: skip
ROWS = [{"rel": "md.bars", "kind": "r", "sel": True, "write": False}]


def test_audit_problems_accepts_a_correct_login() -> None:
    assert f22.audit_role_problems(GOOD, ROWS, "scoped") == []
    assert (
        f22.audit_role_problems({**GOOD, "member_of": ["pg_read_all_data"]}, ROWS, "predefined")
        == []
    )


@pytest.mark.parametrize(("change", "fragment"), [
    ({"rolsuper": True}, "rolsuper"), ({"rolcreaterole": True}, "rolcreaterole"), ({"rolcreatedb": True}, "rolcreatedb"),
    ({"rolreplication": True}, "rolreplication"), ({"rolbypassrls": True}, "rolbypassrls"), ({"rolinherit": False}, "rolinherit"),
    ({"rolconnlimit": -1}, "connection limit"), ({"member_of": ["pqp"]}, "memberships"), ({"member_of": ["pg_read_all_data"]}, "memberships"),
    ({"db_create": True}, "CREATE / TEMP"), ({"db_temp": True}, "CREATE / TEMP"), ({"schemas_create": 1}, "CREATE / TEMP"),
])  # fmt: skip
def test_audit_problems_flags_each_violation(change: dict[str, Any], fragment: str) -> None:
    assert fragment in "; ".join(f22.audit_role_problems({**GOOD, **change}, ROWS, "scoped"))


def test_audit_problems_flags_write_and_missing_read() -> None:
    assert "write privilege on md.bars" in f22.audit_role_problems(
        GOOD, [{**ROWS[0], "write": True}], "scoped"
    )
    assert "cannot read md.bars (pg_dump would fail)" in f22.audit_role_problems(
        GOOD, [{**ROWS[0], "sel": False}], "scoped"
    )


def test_scram_verifier_format_and_determinism() -> None:
    salt = bytes(range(16))
    v = f22.scram_verifier("correct horse", salt=salt)
    assert re.fullmatch(
        r"SCRAM-SHA-256\$4096:[A-Za-z0-9+/=]{24}\$[A-Za-z0-9+/=]{44}:[A-Za-z0-9+/=]{44}", v
    )
    assert (
        v
        == f22.scram_verifier("correct horse", salt=salt)
        != f22.scram_verifier("correct horsf", salt=salt)
    )
    assert f22.scram_verifier("x") != f22.scram_verifier("x")  # random salt
    with pytest.raises(f22.F22Error):
        f22.scram_verifier("pässword")


def test_generated_passwords() -> None:
    a, b = f22.new_password(), f22.new_password()
    assert a != b and len(a) == 64 and a.isascii() and ":" not in a and "\\" not in a


def test_pgpass_line_escaping() -> None:
    assert f22.pgpass_line("/tmp", 5432, "pqp", "u", "a:b\\c") == "/tmp:5432:pqp:u:a\\:b\\\\c"


def test_pgpass_written_privately_and_never_duplicated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = tmp_path / "pgpass"
    f22.write_pgpass_entry(p, "/tmp", 5432, "pqp", "zz_x", "s3cret-value")
    assert oct(p.stat().st_mode & 0o777) == "0o600"
    assert p.read_text() == "/tmp:5432:pqp:zz_x:s3cret-value\n"
    assert "s3cret" not in capsys.readouterr().out
    with pytest.raises(f22.GuardError, match="already exists"):
        f22.write_pgpass_entry(p, "/tmp", 5432, "pqp", "zz_x", "other")
    f22.write_pgpass_entry(p, "/tmp", 5432, "pqp_test", "zz_x", "v2")  # different database: allowed
    assert len(p.read_text().splitlines()) == 2
    p.chmod(0o644)
    with pytest.raises(f22.GuardError, match="0600"):
        f22.write_pgpass_entry(p, "/tmp", 5432, "x", "zz_x", "v3")


def test_b1_plan_and_guard() -> None:
    steps = f22.plan_stage_b1()
    acl = [s for s in steps if s.mutates == "prod-acl"]
    assert len(acl) == 1 and acl[0].target == "pqp"
    assert all(re.match(r"GRANT (CONNECT|USAGE|SELECT) ", ln) for ln in acl[0].sql.splitlines())
    for s in steps:  # nothing of F2-2b-1 can run through the generic executor yet
        if s.mutates != "none":
            with pytest.raises(f22.GuardError):
                f22.guarded_execute(s, None, lambda _s: None, lambda _s: None)
    assert "pg_read_all_data" not in "\n".join(s.sql or "" for s in f22.plan_stage_b1("scoped"))
    assert "pg_read_all_data" in "\n".join(s.sql or "" for s in f22.plan_stage_b1("predefined"))


@pytest.mark.parametrize("sql", [
    "CREATE ROLE pqp_audit_ro LOGIN;", "ALTER ROLE pqp_audit_ro PASSWORD 'x';", "GRANT x TO pqp_app;",
    "ALTER ROLE pqp SET search_path = x;", "DROP ROLE pqp_reviewer;", "GRANT CONNECT ON DATABASE pqp TO zz_x;",
])  # fmt: skip
def test_guard_refuses_production_roles_before_identity_checks(sql: str) -> None:
    """Regression for F2-2b-1 issue #1: a statement on the production audit role reached the
    identity checks (stopped only by the execution kill-switch)."""
    import dataclasses

    step = dataclasses.replace(f22.find_step("c", 4), sql=sql)
    called: list[str] = []
    with pytest.raises(f22.GuardError, match="production role or the production database"):
        f22.guarded_execute(
            step, None, lambda s: called.append("facts"), lambda s: called.append("run")
        )
    assert called == []


def test_guard_refuses_when_identity_facts_are_missing() -> None:
    step = f22.find_step("c", 4)
    with pytest.raises(f22.GuardError, match="facts unavailable"):
        f22.guarded_execute(step, None, lambda s: None, lambda s: None)
