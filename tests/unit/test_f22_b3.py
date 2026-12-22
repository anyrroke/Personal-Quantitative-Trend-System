# ruff: noqa: E501 - long literals
"""Phase 3B-F2-2b-3: restore and verification logic of scripts/f22.py (no database, no restore)."""

import importlib.util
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

RUN = "3f1b2c4d-0000-4000-8000-00000000f22b"
REF, REH = f22.TARGETS["ref"], f22.TARGETS["rehearsal"]


def state() -> Any:
    return f22.RunState(run_id=RUN, created_at="x", cluster_id=f22.CLUSTER_ID, data_directory="/d", port="5432",
                        prod_oid=f22.PROD_OID, superuser_login="local_superuser",
                        databases={"ref": {"name": REF, "oid": 91001}, "rehearsal": {"name": REH, "oid": 91002}})  # fmt: skip


# ---- restore arguments and the two-pass restore ----------------------------------------------------


def test_restore_reads_stdin_and_preserves_ownership() -> None:
    argv = f22.restore_stream_argv(REH)
    assert argv[-1] == "--no-password" and not any(
        a.endswith((".dump", ".age")) for a in argv
    )  # stdin, no file
    assert {"--role=pqp", "--single-transaction", "--exit-on-error"} <= set(argv) and argv[
        argv.index("-d") + 1
    ] == REH
    for bad in ("pqp", "pqp_test", "postgres"):
        with pytest.raises(f22.GuardError):
            f22.restore_stream_argv(bad)


def _fake_decrypt(monkeypatch: pytest.MonkeyPatch, digests: list[str]) -> list[Any]:
    calls: list[Any] = []

    def fake(encrypted: Path, identity: Path, consumer: Any = None) -> Any:
        calls.append(consumer)
        return f22.StreamResult(digests[len(calls) - 1], 10)

    monkeypatch.setattr(f22, "decrypt_stream", fake)
    return calls


def test_mismatching_backup_is_never_restored(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _fake_decrypt(monkeypatch, ["bad"])
    with pytest.raises(f22.GuardError, match="nothing restored"):
        f22.restore_from_backup(Path("x.age"), Path("k"), REH, "good")
    assert calls == [None]  # only the hashing pass ran; pg_restore was never started


def test_matching_backup_is_restored_through_the_pipe(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _fake_decrypt(monkeypatch, ["good", "good"])
    f22.restore_from_backup(Path("x.age"), Path("k"), REH, "good")
    assert calls[0] is None and calls[1][0].endswith("pg_restore") and REH in calls[1]


def test_archive_changing_between_passes_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_decrypt(monkeypatch, ["good", "other"])
    with pytest.raises(f22.F22Error, match="treat the target as failed"):
        f22.restore_from_backup(Path("x.age"), Path("k"), REH, "good")


def test_restore_into_production_is_refused_before_decrypting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _fake_decrypt(monkeypatch, ["good", "good"])
    with pytest.raises(f22.GuardError):
        f22.restore_from_backup(Path("x.age"), Path("k"), "pqp", "good")
    assert calls == []


# ---- run state and rollback --------------------------------------------------------------------------


def _cluster(**kw: Any) -> Any:
    base = {"datname": "postgres", "oid": 5, "comment": None, "owner": "local_superuser", "login": "local_superuser", "acting": "local_superuser",
            "rolsuper": True, "port": "5432", "read_only": "on", "system_identifier": f22.CLUSTER_ID, "data_directory": "/d"}  # fmt: skip
    base.update(kw)
    return f22.Facts(**base)


def test_run_state_only_from_the_superuser_on_the_audited_cluster() -> None:
    st = f22.new_run_state(_cluster(), f22.PROD_OID)
    assert st.cluster_id == f22.CLUSTER_ID and st.prod_oid == 16385 and st.databases == {}
    for bad, oid in (({"rolsuper": False}, 16385), ({"system_identifier": "1"}, 16385), ({}, 99)):
        with pytest.raises(f22.GuardError):
            f22.new_run_state(_cluster(**bad), oid)


def test_rollback_drop_only_of_this_runs_databases() -> None:
    st = state()
    assert f22.drop_db_sql(REF) == f"DROP DATABASE {REF};" and "FORCE" not in f22.drop_db_sql(REH)
    assert f22.drop_problems(REH, 91002, f"PQP-F22 {RUN} rehearsal", 0, st) == []
    assert "OID" in f22.drop_problems(REH, 91003, f"PQP-F22 {RUN} rehearsal", 0, st)[0]
    assert "OID" in f22.drop_problems(REH, 16385, f"PQP-F22 {RUN} rehearsal", 0, st)[0]
    assert "marker" in f22.drop_problems(REH, 91002, "PQP-F22 other rehearsal", 0, st)[0]
    assert (
        "marker" in f22.drop_problems(REF, 91001, f"PQP-F22 {RUN} rehearsal", 0, st)[0]
    )  # marker of the other role
    assert "session" in f22.drop_problems(REH, 91002, f"PQP-F22 {RUN} rehearsal", 1, st)[0]
    assert f22.drop_problems("pqp", 16385, None, 0, st) and f22.drop_problems(
        "pqp_test", 16386, None, 0, st
    )
    for name in ("pqp", "pqp_test", "postgres"):
        with pytest.raises(f22.GuardError):
            f22.drop_db_sql(name)


# ---- comparisons -------------------------------------------------------------------------------------

FP = {
    "tables": {"md.bars": {"rows": 1, "digest": "d"}},
    "sequences": {"dq.s": {"definition": [1], "last_value": 4, "is_called": True}},
    "database_digest": "x",
}
ACL = {
    "extensions": [["btree_gist", "pqp", "1.7", "public", "local_superuser:188"]],
    "database": [["pqp", "UTF8", "en_US.UTF-8", "en_US.UTF-8", "c", "{pqp=CTc/pqp}"]],
}


def snap(**kw: Any) -> dict[str, Any]:
    base = {
        "schema": "CREATE TABLE md.bars ();",
        "acl": ACL,
        "fingerprint": FP,
        "special": f22.EXPECTED_SPECIAL,
    }
    base.update(kw)
    return base


def test_identical_restore_has_no_problems() -> None:
    assert f22.restore_verification(snap(), snap()) == []


@pytest.mark.parametrize(("actual", "fragment"), [
    (snap(schema="CREATE TABLE md.bars (x int);"), "schema: "),
    (snap(acl={**ACL, "extensions": [["btree_gist", "local_superuser", "1.7", "public", "local_superuser:188"]]}), "acl: extensions differs"),
    (snap(acl={**ACL, "database": [["pqp", "UTF8", "en_US.UTF-8", "en_US.UTF-8", "c", None]]}), "acl: database differs"),
    (snap(fingerprint={**FP, "tables": {"md.bars": {"rows": 1, "digest": "e"}}}), "data: table md.bars differs"),
    (snap(fingerprint={**FP, "sequences": {"dq.s": {"definition": [1], "last_value": 5, "is_called": True}}}), "data: sequence dq.s differs"),
    (snap(special={**f22.EXPECTED_SPECIAL, "adjusted": []}), "special: adjusted differs"),
])  # fmt: skip
def test_each_kind_of_difference_is_reported(actual: dict[str, Any], fragment: str) -> None:
    problems = f22.restore_verification(snap(), actual)
    assert any(p.startswith(fragment) for p in problems), problems


def test_baseline_mismatch_is_reported_even_if_backup_and_restore_agree() -> None:
    wrong = {**f22.EXPECTED_SPECIAL, "mrna_key_bars": []}
    problems = f22.restore_verification(snap(special=wrong), snap(special=wrong))
    assert problems == ["special vs audited baseline: mrna_key_bars differs"]


def test_schema_diff_is_bounded() -> None:
    a = "\n".join(f"line {i}" for i in range(100))
    out = f22.compare_schema_dumps(a, a.replace("line", "LINE"), limit=5)
    assert len(out) == 6 and out[-1].startswith("... ")


def test_b3_plan_shape() -> None:
    steps = f22.plan_stage_b3()
    restores = [s for s in steps if s.action == "restore_from_backup"]
    assert [s.target for s in restores] == [REF, REH]
    drops = [s for s in steps if "DROP DATABASE" in (s.sql or "")]
    assert len(drops) == 2 and all("SEPARATE APPROVAL" in s.title for s in drops)
    assert all(s.target != "pqp" for s in steps)
