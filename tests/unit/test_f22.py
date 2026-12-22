# ruff: noqa: E501 - long literals
"""Phase 3B-F2-2a: safety logic of scripts/f22.py (no database; dry runs never connect)."""

import dataclasses
import importlib.util
import re
import sys
import uuid
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("f22", ROOT / "scripts" / "f22.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["f22"] = mod
    spec.loader.exec_module(mod)
    return mod


f22 = _load()
RUN = "3f1b2c4d-0000-4000-8000-00000000f22a"
REF, REH = f22.TARGETS["ref"], f22.TARGETS["rehearsal"]


def state(**kw: Any) -> Any:
    base = {
        "run_id": RUN, "created_at": "2026-11-14T00:00:00Z", "cluster_id": f22.CLUSTER_ID,
        "data_directory": "/opt/homebrew/var/postgresql@16", "port": "5432", "prod_oid": f22.PROD_OID,
        "superuser_login": "local_superuser",
        "databases": {"ref": {"name": REF, "oid": 90001}, "rehearsal": {"name": REH, "oid": 90002}},
    }  # fmt: skip
    base.update(kw)
    return f22.RunState(**base)


def facts(role: str = "rehearsal", **kw: Any) -> Any:
    base = {
        "datname": f22.TARGETS[role], "oid": 90002 if role == "rehearsal" else 90001,
        "comment": f"PQP-F22 {RUN} {role}", "owner": "pqp", "login": "pqp", "acting": "pqp",
        "rolsuper": False, "port": "5432", "read_only": "off",
        "system_identifier": f22.CLUSTER_ID, "data_directory": "/opt/homebrew/var/postgresql@16",
    }  # fmt: skip
    base.update(kw)
    return f22.Facts(**base)


# ---- check 1: whitelist -----------------------------------------------------------------------


@pytest.mark.parametrize("name", [REF, REH])
def test_whitelisted_targets(name: str) -> None:
    f22.check_target_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "pqp",
        "pqp_test",
        "postgres",
        "template0",
        "template1",
        "pqp_e2e_test",
        "pqp_f22_ref",
        "PQP_F22_REF_TEST",
        "pqp_f22_ref_test;",
    ],
)
def test_everything_else_is_refused(name: str) -> None:
    with pytest.raises(f22.GuardError):
        f22.check_target_name(name)


def test_whitelist_never_contains_production_or_shared_databases() -> None:
    assert not set(f22.TARGETS.values()) & f22.FORBIDDEN_NAMES
    assert all(n.endswith("_test") for n in f22.TARGETS.values())
    assert f22.PROD_DB in f22.FORBIDDEN_NAMES and f22.PROD_OID == 16385


# ---- the seven checks ----------------------------------------------------------------------------


def test_all_checks_pass_for_the_recorded_target() -> None:
    assert f22.write_target_problems(facts(), state(), "rehearsal", "owner") == []
    su = facts(login="local_superuser", acting="local_superuser", rolsuper=True)
    assert f22.write_target_problems(su, state(), "rehearsal", "superuser") == []


@pytest.mark.parametrize(("change", "check"), [
    ({"datname": "pqp_test"}, "check 1"),
    ({"datname": "pqp"}, "check 1"),
    ({"datname": REF, "oid": 90001, "comment": f"PQP-F22 {RUN} ref"}, "check 1"),  # wrong role's database
    ({"oid": 16385}, "check 2"),
    ({"oid": 90003}, "check 2"),
    ({"system_identifier": "1"}, "check 3"),
    ({"data_directory": "/elsewhere"}, "check 3"),
    ({"port": "5433"}, "check 3"),
    ({"comment": "PQP-F22 another-run rehearsal"}, "check 4"),
    ({"comment": None}, "check 4"),
    ({"owner": "local_superuser"}, "check 5"),
    ({"acting": "postgres"}, "check 6"),
    ({"login": "zz_f22_app", "acting": "zz_f22_app"}, "check 6"),
    ({"rolsuper": True}, "check 6"),
])  # fmt: skip
def test_each_check_refuses(change: dict[str, Any], check: str) -> None:
    problems = f22.write_target_problems(facts(**change), state(), "rehearsal", "owner")
    assert any(p.startswith(check) for p in problems), problems


def test_recorded_oid_equal_to_production_is_refused() -> None:
    bad = state(databases={"rehearsal": {"name": REH, "oid": 16385}})
    assert any(
        p.startswith("check 2")
        for p in f22.write_target_problems(facts(oid=16385), bad, "rehearsal", "owner")
    )


def test_state_for_another_cluster_is_refused() -> None:
    bad = state(cluster_id="42")
    assert any(
        p.startswith("check 3")
        for p in f22.write_target_problems(facts(system_identifier="42"), bad, "rehearsal", "owner")
    )


def test_check7_state_file_tamper_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f22, "RUN_ROOT", tmp_path)
    st = state()
    st.save()
    p = f22.RunState.path(RUN)
    assert (
        oct(p.stat().st_mode & 0o777) == "0o600" and oct(p.parent.stat().st_mode & 0o777) == "0o700"
    )
    assert f22.RunState.load(RUN) == st
    p.write_text(p.read_text().replace("90002", "16385"))
    with pytest.raises(f22.GuardError, match="check 7"):
        f22.RunState.load(RUN)
    with pytest.raises(f22.GuardError, match="check 7"):
        f22.RunState.load(str(uuid.uuid4()))
    with pytest.raises(f22.GuardError, match="check 7"):
        f22.RunState.load("../../etc")


@pytest.mark.parametrize(("change", "mode", "fragment"), [
    ({"datname": "pqp_test", "oid": 16386}, "superuser-readonly", "not the audited production"),
    ({"oid": 99}, "superuser-readonly", "not the audited production"),
    ({"read_only": "off"}, "superuser-readonly", "not read-only"),
    ({"system_identifier": "1"}, "superuser-readonly", "cluster identifier"),
    ({"login": "pqp", "acting": "pqp"}, "audit-role", "audit-role mode"),
    ({"acting": "pqp"}, "audit-role", "SET ROLE"),
])  # fmt: skip
def test_production_read_checks(change: dict[str, Any], mode: str, fragment: str) -> None:
    ok = {"datname": "pqp", "oid": 16385, "comment": None, "owner": "pqp", "port": "5432", "read_only": "on",
          "system_identifier": f22.CLUSTER_ID, "data_directory": "/x", "rolsuper": False,
          "login": "pqp_audit_ro" if mode == "audit-role" else "local_superuser",
          "acting": "pqp_audit_ro" if mode == "audit-role" else "local_superuser"}  # fmt: skip
    assert f22.prod_read_problems(f22.Facts(**ok), mode) == []
    assert fragment in "; ".join(f22.prod_read_problems(f22.Facts(**{**ok, **change}), mode))


# ---- pg_restore argument safety --------------------------------------------------------------------


def test_planned_restore_argv_is_safe() -> None:
    argv = f22.restore_stream_argv(REH)
    assert {"--role=pqp", "--single-transaction", "--exit-on-error"} <= set(argv)
    assert argv[argv.index("-d") + 1] == REH


@pytest.mark.parametrize(
    "extra",
    [
        "-C",
        "--create",
        "-c",
        "--clean",
        "--no-owner",
        "-O",
        "--no-acl",
        "-x",
        "--no-privileges",
        "--clean=true",
    ],
)
def test_forbidden_restore_flags(extra: str) -> None:
    with pytest.raises(f22.GuardError):
        f22.validate_restore_argv(["pg_restore", extra, "-d", REH, "x.dump"])


@pytest.mark.parametrize("target", ["pqp", "pqp_test", "postgres"])
def test_restore_into_non_whitelisted_database_is_refused(target: str) -> None:
    with pytest.raises(f22.GuardError):
        f22.validate_restore_argv(["pg_restore", "-d", target, "x.dump"])


def test_restore_without_target_or_with_url_is_refused() -> None:
    with pytest.raises(f22.GuardError):
        f22.validate_restore_argv(["pg_restore", "x.dump"])
    with pytest.raises(f22.GuardError):
        f22.validate_restore_argv(
            ["pg_restore", "-d", REH, "--dbname=postgresql://u:p@h/pqp", "x.dump"]
        )


# ---- plans (dry run) ---------------------------------------------------------------------------------

ALL_STEPS = [s for stage in ("b1", "b2", "b3", "c", "d", "e") for s in f22.PLANS[stage]()]


def test_every_mutating_step_targets_only_the_whitelist() -> None:
    for s in ALL_STEPS:
        if s.mutates == "database":
            assert s.target in f22.TARGETS.values(), s.render()
        if s.login in ("prod-read", "audit"):
            assert s.mutates in ("none", "file") and s.target == "pqp", s.render()
        if s.target == "pqp" and s.mutates != "prod-acl":
            assert s.login in ("prod-read", "audit") and s.mutates in ("none", "file"), s.render()
    # the only step that changes anything of production is F2-2b-1's ACL grant (CONNECT/USAGE/SELECT)
    assert [f"{s.stage}:{s.number}" for s in ALL_STEPS if s.mutates == "prod-acl"] == ["b1:2"]


def test_no_step_text_uses_forbidden_constructs() -> None:
    for s in ALL_STEPS:
        if s.stage == "b1":
            continue  # the production audit login stage is checked by tests/unit/test_f22_b1.py
        text = f22.executable_text(s)
        assert not re.search(
            r"\bDROP\s+OWNED\b|\bCASCADE\b|pg_(try_)?advisory|\bpqp_app\b|\bpqp_reviewer\b|://",
            text,
            re.I,
        ), s.render()
        assert not re.search(r"\bDATABASE\s+pqp\b(?!_)", text), s.render()


def test_create_database_reproduces_production_database_properties() -> None:
    for role, name in f22.TARGETS.items():
        sql = f22.create_db_sql(name, RUN, role)
        for fragment in (f"CREATE DATABASE {name} OWNER pqp TEMPLATE template0 ENCODING 'UTF8'", "LC_COLLATE 'en_US.UTF-8'",
                         f"REVOKE ALL ON DATABASE {name} FROM PUBLIC", f"ALTER DATABASE {name} SET TimeZone = 'UTC'",
                         f"COMMENT ON DATABASE {name} IS 'PQP-F22 {RUN} {role}'"):  # fmt: skip
            assert fragment in sql
    with pytest.raises(f22.GuardError):
        f22.create_db_sql("pqp", RUN, "ref")


def test_appendonly_bypass_and_drops_are_flagged_for_separate_approval() -> None:
    flagged = [
        s
        for s in ALL_STEPS
        if "DISABLE TRIGGER" in (s.sql or "") or "DROP DATABASE" in (s.sql or "")
    ]
    assert len(flagged) == 6 and all(
        "SEPARATE APPROVAL" in s.title for s in flagged
    )  # E4, E5, 2 drops (e), 2 rollback drops (b3)
    for s in flagged:
        if "DISABLE TRIGGER" in (s.sql or ""):
            assert "ENABLE TRIGGER" in s.sql and "exactly 1 row" in s.sql and s.target == REH


def test_planned_refusal_messages_match_the_real_downgrade() -> None:
    down = (ROOT / "docs/migrations/0004/downgrade.sql").read_text()
    for s in f22.plan_stage_c():
        for msg in re.findall(r"'(downgrade 0004 refused: [^']+)'", s.expect):
            assert msg in down, msg
    assert [s.action for s in f22.plan_stage_c() if s.action and "refusal" in s.action] == [
        "migrate_down_expect_refusal:events", "migrate_down_expect_refusal:scores",
    ]  # fmt: skip


def test_role_plan_uses_only_temporary_roles_and_includes_revoke() -> None:
    sql = "\n".join(s.sql or "" for s in f22.plan_stage_d())
    assert "zz_f22_app" in sql and "zz_f22_reviewer" in sql
    assert re.search(r"REVOKE ALL ON ALL TABLES IN SCHEMA .* FROM zz_f22_app, zz_f22_reviewer", sql)
    assert not ({"zz_f22_app", "zz_f22_reviewer"} & f22.PRODUCTION_ROLES)


# ---- execution guard (with fakes: no database) --------------------------------------------------------


def _run_guard(step: Any, fct: Any) -> list[str]:
    calls: list[str] = []
    f22.guarded_execute(
        step, state(), lambda s: (calls.append("facts"), fct)[1], lambda s: calls.append("run")
    )
    return calls


def test_guard_runs_the_step_only_after_checks_pass() -> None:
    step = f22.find_step("c", 4)
    assert _run_guard(step, facts()) == ["facts", "run"]


@pytest.mark.parametrize(
    "bad", [{"datname": "pqp_test"}, {"oid": 16385}, {"comment": "x"}, "wrong-login"]
)
def test_guard_blocks_every_database_step_on_wrong_identity(bad: dict[str, Any] | str) -> None:
    for s in ALL_STEPS:
        if s.mutates == "database":
            ran: list[str] = []

            def record(_s: Any, sink: list[str] = ran) -> None:
                sink.append("run")

            if bad == "wrong-login":  # the opposite of what the step requires
                su = {"login": "local_superuser", "acting": "local_superuser", "rolsuper": True}
                wrong = facts() if s.login == "superuser" else facts(**su)
            else:
                wrong = facts(**bad)
            with pytest.raises(f22.GuardError):
                f22.guarded_execute(s, state(), lambda _s, w=wrong: w, record)
            assert ran == [], s.render()


def test_guard_refuses_forbidden_text_before_touching_the_database() -> None:
    evil = dataclasses.replace(f22.find_step("c", 4), sql="DROP OWNED BY pqp_app")
    calls: list[str] = []
    with pytest.raises(f22.GuardError):
        f22.guarded_execute(
            evil,
            state(),
            lambda s: (calls.append("facts"), facts())[1],
            lambda s: calls.append("run"),
        )
    assert calls == []
    lock = dataclasses.replace(
        f22.find_step("c", 4), sql="SELECT pg_advisory_xact_lock(7301000001)"
    )
    with pytest.raises(f22.GuardError, match="advisory"):
        f22.guarded_execute(lock, state(), lambda s: facts(), lambda s: None)
    prod_write = dataclasses.replace(f22.find_step("b2", 1), mutates="database")
    with pytest.raises(f22.GuardError):
        f22.guarded_execute(prod_write, state(), lambda s: facts(), lambda s: None)


def test_cluster_catalog_steps_need_the_superuser_on_the_audited_cluster() -> None:
    create = f22.find_step("b3", 2)
    su = facts(
        datname="postgres", oid=5, login="local_superuser", acting="local_superuser", rolsuper=True
    )
    calls: list[str] = []
    f22.guarded_execute(create, state(), lambda s: su, lambda s: calls.append("run"))
    assert calls == ["run"]
    for bad in ({"rolsuper": False}, {"system_identifier": "1"}):
        with pytest.raises(f22.GuardError):
            f22.guarded_execute(
                create, state(), lambda s, b=bad: dataclasses.replace(su, **b), lambda s: None
            )


# ---- CLI: dry runs never connect ------------------------------------------------------------------------


@pytest.fixture
def no_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    import psycopg

    def boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("a dry run opened a database connection")

    monkeypatch.setattr(psycopg, "connect", boom)
    monkeypatch.setattr(f22.subprocess, "run", boom)


@pytest.mark.usefixtures("no_connections")
@pytest.mark.parametrize("stage", ["b1", "b2", "b3", "c", "d", "e"])
def test_plan_is_a_pure_dry_run(stage: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert f22.main(["plan", "--stage", stage]) == 0
    out = capsys.readouterr().out
    assert "no database connection was opened" in out
    assert len(re.findall(r"^\[" + stage + r":\d+\]", out, re.M)) == len(f22.PLANS[stage]())


@pytest.mark.usefixtures("no_connections")
def test_execute_without_flag_is_a_dry_run_and_with_flag_is_not_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert f22.main(["execute", "--stage", "c", "--step", "4"]) == 0
    assert "DRY RUN" in capsys.readouterr().out
    assert (
        f22.main(["execute", "--stage", "c", "--step", "4", "--execute", "--run", RUN]) == 2
    )  # no state: check 7
    monkeypatch.setattr(f22, "RUN_ROOT", tmp_path)
    state().save()
    assert f22.main(["execute", "--stage", "c", "--step", "4", "--execute", "--run", RUN]) == 1
    assert "not enabled in Phase 3B-F2-2a" in capsys.readouterr().err


@pytest.mark.usefixtures("no_connections")
def test_production_reads_need_an_explicit_access_mode(capsys: pytest.CaptureFixture[str]) -> None:
    for what in ("inspect", "fingerprint", "acl-snapshot", "special-checks"):
        assert f22.main([what, "--db", "pqp"]) == 2
        assert "P0-1" in capsys.readouterr().err


@pytest.mark.usefixtures("no_connections")
def test_urls_on_the_command_line_are_refused(capsys: pytest.CaptureFixture[str]) -> None:
    assert f22.main(["inspect", "--db", "postgresql://pqp:secret@localhost/pqp"]) == 2
    assert "no connection URL" in capsys.readouterr().err


@pytest.mark.usefixtures("no_connections")
@pytest.mark.parametrize("db", ["postgres", "template1"])
def test_shared_databases_are_not_readable(db: str) -> None:
    assert f22.main(["inspect", "--db", db]) == 2


# ---- fingerprint building blocks ---------------------------------------------------------------------


def test_unknown_types_are_refused_not_guessed() -> None:
    for typ in ("money", "point", "tsvector", "xml", "int4range", "my_composite"):
        with pytest.raises(f22.UnsupportedType):
            f22.field_expr("x", typ)


def test_every_production_column_type_has_a_rule() -> None:
    # types found in production (recovery audit): bigint, integer, smallint, boolean, varchar,
    # varchar[], text, date, timestamptz, numeric, jsonb (+ char(64) after 0004)
    for typ in (
        "int8",
        "int4",
        "int2",
        "bool",
        "varchar",
        "text",
        "date",
        "timestamptz",
        "numeric",
        "jsonb",
        "bpchar",
    ):
        assert "CASE WHEN x IS NULL THEN 'N'" in f22.field_expr("x", typ)
    assert "unnest(x) WITH ORDINALITY" in f22.field_expr("x", "_varchar", "varchar")


def test_table_without_primary_key_is_refused() -> None:
    with pytest.raises(f22.F22Error, match="no primary key"):
        f22.table_fingerprint_sql("s.t", [("a", "int4", None, None)], [])


def test_fingerprint_comparison_allows_only_declared_sequence_deltas() -> None:
    seq = {"definition": ["bigint", 1, 1, 9, 1, False, 1], "last_value": 10, "is_called": True}
    a = {"tables": {"t": {"rows": 1, "digest": "x"}}, "sequences": {"dq.s": seq}}
    b = {
        "tables": {"t": {"rows": 1, "digest": "x"}},
        "sequences": {"dq.s": {**seq, "last_value": 11}},
    }
    assert f22.compare_fingerprints(a, b) == ["sequence dq.s differs"]
    assert f22.compare_fingerprints(a, b, allowed_sequence_deltas={"dq.s": 1}) == []
    assert f22.compare_fingerprints(a, b, allowed_sequence_deltas={"dq.s": 2}) == [
        "sequence dq.s differs"
    ]
    c = {**b, "tables": {"t": {"rows": 1, "digest": "y"}}}
    assert f22.compare_fingerprints(a, c, allowed_sequence_deltas={"dq.s": 1}) == [
        "table t differs"
    ]


def test_schema_dump_normalisation_removes_only_noise() -> None:
    raw = "--\n-- PostgreSQL database dump\n\\restrict abc\nCREATE TABLE t (a int);\n\nALTER TABLE t OWNER TO pqp;\n\\unrestrict abc\n"
    assert f22.normalize_schema_dump(raw) == "CREATE TABLE t (a int);\nALTER TABLE t OWNER TO pqp;"


def test_disk_space_gate(tmp_path: Path) -> None:
    ok, free = f22.free_space_ok(tmp_path, 1)
    assert free > 0 and ok == (free >= f22.MIN_FREE_BYTES)
    assert f22.free_space_ok(tmp_path, free)[0] is False  # 10x need can never fit


def test_expected_special_baseline_is_the_audited_one() -> None:
    adjusted = f22.EXPECTED_SPECIAL["adjusted"]
    assert sum(int(r[2]) for r in adjusted) == 171_116 and {r[1] for r in adjusted} == {"UNCHECKED"}
    assert ["1d", "SPLIT", "2026-08-19 13:30", "SUSPECT"] in f22.EXPECTED_SPECIAL["mrna_key_bars"]


def test_comments_do_not_block_but_code_is_always_scanned() -> None:
    """Regression for F2-2a issue #1: the revoke step's comment says 'never DROP OWNED' and
    was refused by the guard, which would have made H4 impossible."""
    revoke = f22.find_step("d", 5)
    assert "DROP OWNED" in revoke.sql and "DROP OWNED" not in f22.executable_text(revoke)
    assert _run_guard(revoke, facts()) == ["facts", "run"]
    for code in ("DROP OWNED BY zz_f22_app;", "SELECT 1; -- harmless\nDROP OWNED BY zz_f22_app;",
                 "  DROP OWNED BY zz_f22_app;", "SELECT 1 /* x */; DROP OWNED BY zz_f22_app;"):  # fmt: skip
        evil = dataclasses.replace(revoke, sql=code)
        with pytest.raises(f22.GuardError, match="DROP OWNED"):
            f22.guarded_execute(evil, state(), lambda s: facts(), lambda s: None)


# ---- F2-2b-2 v2: one snapshot for every check (P1 fix) ------------------------------------------
#
# Unit tests only (no database). The tests against real PostgreSQL snapshot identifiers live in
# tests/integration/test_f22_snapshot.py (moved there in F2-2b-2 v3, logic unchanged).

import json as _json  # noqa: E402

import psycopg  # noqa: E402


class _Cursor:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[Any]:
        return self._rows


class _FakeConn:
    """Records rollbacks; answers the catalog queries of the four check functions with
    empty / fixed results, and the snapshot query with configurable values."""

    def __init__(self, snapshots: list[tuple[str, str]] | None = None) -> None:
        self.rollbacks = 0
        self.isolation_level: Any = None
        self.read_only: Any = None
        self.snapshots = list(snapshots or [("100:100:", "t0"), ("100:100:", "t0")])
        self.info = type("Info", (), {"transaction_status": psycopg.pq.TransactionStatus.IDLE})()

    def execute(self, sql: str, params: Any = None) -> _Cursor:
        if "pg_current_snapshot" in sql:
            return _Cursor([self.snapshots.pop(0)])
        if "pg_export_snapshot" in sql:
            return _Cursor([("00000003-00000002-1",)])
        if "FROM pg_catalog.pg_database d, pg_catalog.pg_roles r" in sql:
            return _Cursor([("pqp_test", 16386, None, "pqp", "u", "u", True, "5432", "on")])
        return _Cursor([])

    def rollback(self) -> None:
        self.rollbacks += 1


@pytest.mark.parametrize("call", [
    lambda c, end: f22.read_facts(c, cluster=False, end_transaction=end),
    lambda c, end: f22.fingerprint(c, end_transaction=end),
    lambda c, end: f22.acl_snapshot(c, end_transaction=end),
    lambda c, end: f22.special_checks(c, end_transaction=end),
])  # fmt: skip
def test_checks_keep_the_callers_transaction_when_asked(call: Any) -> None:
    keep, end = _FakeConn(), _FakeConn()
    call(keep, False)
    call(end, True)
    assert (keep.rollbacks, end.rollbacks) == (0, 1)  # default behaviour unchanged


def test_consistent_snapshot_sets_and_restores_the_connection() -> None:
    c = _FakeConn()
    with f22.consistent_snapshot(c, export=True) as info:
        assert (c.isolation_level, c.read_only) == (psycopg.IsolationLevel.REPEATABLE_READ, True)
        assert info == {
            "snapshot": "100:100:",
            "xact_start": "t0",
            "exported": "00000003-00000002-1",
        }
    assert c.rollbacks == 1 and (c.isolation_level, c.read_only) == (None, None)


def test_consistent_snapshot_detects_a_changed_snapshot_and_still_cleans_up() -> None:
    c = _FakeConn([("100:100:", "t0"), ("100:101:", "t1")])
    with pytest.raises(f22.F22Error, match="snapshot changed"), f22.consistent_snapshot(c):
        pass
    assert c.rollbacks == 1 and (c.isolation_level, c.read_only) == (None, None)


def test_consistent_snapshot_rolls_back_on_errors_inside() -> None:
    c = _FakeConn()
    with pytest.raises(RuntimeError, match="boom"), f22.consistent_snapshot(c):
        raise RuntimeError("boom")
    assert c.rollbacks == 1 and (c.isolation_level, c.read_only) == (None, None)


def test_consistent_snapshot_refuses_to_start_inside_a_transaction() -> None:
    c = _FakeConn()
    c.info.transaction_status = psycopg.pq.TransactionStatus.INTRANS
    with pytest.raises(f22.F22Error, match="outside any transaction"), f22.consistent_snapshot(c):
        pass
    assert c.rollbacks == 0


def test_capture_checks_does_not_end_the_snapshot() -> None:
    c = _FakeConn()
    with f22.consistent_snapshot(c) as info:
        out = f22.capture_checks(c, info)
        assert c.rollbacks == 0
    assert set(out) == {"snapshot", "facts", "fingerprint", "acl", "special"} and c.rollbacks == 1


# ---- in-memory JSON encryption ---------------------------------------------------------------------


def _test_keys(tmp_path: Path) -> tuple[Path, Path]:
    ident, rec = tmp_path / "age" / "k", tmp_path / "age" / "r"
    f22.generate_age_key(ident, rec)
    return ident, rec


def test_json_round_trip_never_writes_plaintext(tmp_path: Path) -> None:
    ident, rec = _test_keys(tmp_path)
    out_dir = tmp_path / "b"
    out_dir.mkdir(mode=0o700)
    obj = {"fingerprint": {"md.bars": {"rows": 808520}}, "unicode": "é/é", "n": None}
    res = f22.encrypt_json(obj, out_dir / "snapshot.json.age", rec)
    assert sorted(p.name for p in out_dir.iterdir()) == ["snapshot.json.age"]
    assert b"808520" not in (out_dir / "snapshot.json.age").read_bytes()
    assert oct((out_dir / "snapshot.json.age").stat().st_mode & 0o777) == "0o600"
    assert f22.decrypt_json(out_dir / "snapshot.json.age", ident) == obj
    data, back = f22.decrypt_bytes(out_dir / "snapshot.json.age", ident)
    assert data == _json.dumps(obj, sort_keys=True).encode()
    assert (
        back.plaintext_sha256
        == res.plaintext_sha256
        == f22.hashlib.sha256(_json.dumps(obj, sort_keys=True).encode()).hexdigest()
    )


def test_json_encryption_refuses_overwrite_and_detects_tampering(tmp_path: Path) -> None:
    ident, rec = _test_keys(tmp_path)
    out = tmp_path / "s.age"
    f22.encrypt_json({"a": 1}, out, rec)
    with pytest.raises(f22.GuardError, match="already exists"):
        f22.encrypt_json({"a": 2}, out, rec)
    raw = bytearray(out.read_bytes())
    raw[-5] ^= 0xFF
    out.write_bytes(bytes(raw))
    with pytest.raises(f22.F22Error, match="wrong key or damaged"):
        f22.decrypt_json(out, ident)


def test_in_memory_decryption_is_bounded(tmp_path: Path) -> None:
    ident, rec = _test_keys(tmp_path)
    out = tmp_path / "big.age"
    f22.encrypt_bytes(b"x" * 5000, out, rec)
    with pytest.raises(f22.F22Error, match="exceeds 1000 bytes"):
        f22.decrypt_bytes(out, ident, max_bytes=1000)
