# ruff: noqa: E501 - long literals
"""Phase 3B-F2-2b-2: age key handling and streamed-backup safety (no database).

Keys used here are throw-away test keys in pytest's tmp_path, never the real backup key."""

import importlib.util
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("f22", ROOT / "scripts" / "f22.py")
assert _spec and _spec.loader
f22 = importlib.util.module_from_spec(_spec)
sys.modules["f22"] = f22
_spec.loader.exec_module(f22)


def test_real_key_location_is_outside_the_repository() -> None:
    assert Path.home() / ".config" / "pqp" / "age" == f22.AGE_DIR
    assert ROOT not in f22.AGE_IDENTITY.parents and ROOT not in f22.AGE_RECIPIENTS.parents


@pytest.mark.parametrize("argv", [
    ["pg_dump", "-d", "x", "-Fc", "-f", "out.dump"], ["pg_dump", "-d", "x", "-Fc", "--file=out.dump"],
    ["pg_dump", "-d", "x", "-Fc", "--file", "out.dump"], ["pg_dump", "-d", "x", "-Fc", "-fout.dump"],
    ["pg_dump", "-d", "x"],  # plain format
    ["pg_dump", "--dbname=postgresql://u:p@h/pqp", "-Fc"],
])  # fmt: skip
def test_backup_producers_must_stream_custom_format_to_stdout(argv: list[str]) -> None:
    with pytest.raises(f22.GuardError):
        f22.validate_dump_argv(argv)


def test_planned_producers() -> None:
    dump = f22.backup_argv("00000003-0000001B-1")
    assert dump[:7] == ("pg_dump", "-h", "/tmp", "-U", "pqp_audit_ro", "-d", "pqp")
    assert (
        "--snapshot=00000003-0000001B-1" in dump
        and "--format=custom" in dump
        and "--lock-wait-timeout=10s" in dump
    )
    assert "--no-role-passwords" in f22.globals_argv() and "--globals-only" in f22.globals_argv()
    for s in f22.plan_stage_b2():
        assert not (
            s.argv and any(a in ("-f", "--file") or a.startswith("--file") for a in s.argv)
        ), s.render()
        assert s.mutates in ("none", "file"), s.render()  # b2 never modifies any database


def test_toc_counts_parsing() -> None:
    listing = """;
; Archive created at 2026-11-14 11:30:00 UTC
;     dbname: pqp_test
5; 3079 16385 EXTENSION - btree_gist
3765; 0 0 COMMENT - EXTENSION btree_gist
6; 2615 16386 SCHEMA - md pqp
216; 1259 16397 TABLE md bars pqp
217; 1259 16398 SEQUENCE md bar_revisions_revision_id_seq pqp
3632; 0 16397 TABLE DATA md bars pqp
3700; 0 0 SEQUENCE SET md bar_revisions_revision_id_seq pqp
3460; 2606 16420 CONSTRAINT md bars pk_bars pqp
3470; 2606 16430 FK CONSTRAINT md bars fk_bars_source_data_sources pqp
3480; 1259 16440 INDEX md ix_bars_x pqp
3490; 2620 16450 TRIGGER md bars trg_10_archive_revision pqp
3500; 1255 16460 FUNCTION public pqp_forbid_modification() pqp
"""
    assert f22.toc_counts(listing) == {
        "EXTENSION": 1, "COMMENT": 1, "SCHEMA": 1, "TABLE": 1, "SEQUENCE": 1, "TABLE DATA": 1, "SEQUENCE SET": 1,
        "CONSTRAINT": 1, "FK CONSTRAINT": 1, "INDEX": 1, "TRIGGER": 1, "FUNCTION": 1,
    }  # fmt: skip


def test_key_generation_is_private_and_never_overwrites(tmp_path: Path) -> None:
    ident, rec = tmp_path / "age" / "k.agekey", tmp_path / "age" / "recipients.txt"
    public = f22.generate_age_key(ident, rec)
    assert public.startswith("age1") and rec.read_text() == public + "\n"
    assert oct(ident.parent.stat().st_mode & 0o777) == "0o700"
    assert (
        oct(ident.stat().st_mode & 0o777) == "0o600" and oct(rec.stat().st_mode & 0o777) == "0o600"
    )
    assert (
        public not in ident.read_text().split("AGE-SECRET-KEY-")[1]
    )  # file holds the secret, output only the public key
    assert f22.age_key_problems(ident, rec) == []
    before = ident.read_bytes()
    with pytest.raises(f22.GuardError, match="refusing to overwrite"):
        f22.generate_age_key(ident, rec)
    assert ident.read_bytes() == before


def test_key_problems_are_detected(tmp_path: Path) -> None:
    ident, rec = tmp_path / "age" / "k.agekey", tmp_path / "age" / "recipients.txt"
    assert f22.age_key_problems(ident, rec) == ["age identity or recipients file missing"]
    f22.generate_age_key(ident, rec)
    ident.chmod(0o644)
    ident.parent.chmod(0o755)
    other = f22.generate_age_key(tmp_path / "o" / "k", tmp_path / "o" / "r")
    rec.write_text(other + "\n")
    problems = "; ".join(f22.age_key_problems(ident, rec))
    assert (
        "k.agekey: mode 0o644" in problems
        and "age: mode 0o755" in problems
        and "does not hold exactly" in problems
    )


def test_encrypt_refuses_to_overwrite(tmp_path: Path) -> None:
    out = tmp_path / "x.age"
    out.write_bytes(b"")
    with pytest.raises(f22.GuardError, match="already exists"):
        f22.encrypt_stream(["pg_dump", "-Fc", "-d", "x"], out, tmp_path / "r")


def test_streamed_encryption_round_trip_without_database(tmp_path: Path) -> None:
    """A deterministic producer stands in for pg_dump: no plaintext file appears anywhere."""
    ident, rec = tmp_path / "age" / "k", tmp_path / "age" / "r"
    f22.generate_age_key(ident, rec)
    out_dir = tmp_path / "backup"
    out_dir.mkdir(mode=0o700)
    payload = "import sys; sys.stdout.buffer.write(bytes(range(256)) * 20000)"
    res = f22.encrypt_stream([sys.executable, "-c", payload], out_dir / "x.age", rec)
    assert res.plaintext_bytes == 256 * 20000 and sorted(os.listdir(out_dir)) == ["x.age"]
    assert oct((out_dir / "x.age").stat().st_mode & 0o777) == "0o600"
    back = f22.decrypt_stream(out_dir / "x.age", ident)
    assert (back.plaintext_sha256, back.plaintext_bytes) == (
        res.plaintext_sha256,
        res.plaintext_bytes,
    )
    assert res.ciphertext_sha256 == f22.file_sha256(out_dir / "x.age")


def test_failed_producer_leaves_no_final_file(tmp_path: Path) -> None:
    ident, rec = tmp_path / "age" / "k", tmp_path / "age" / "r"
    f22.generate_age_key(ident, rec)
    out = tmp_path / "x.age"
    with pytest.raises(f22.F22Error, match="producer exit 3"):
        f22.encrypt_stream(
            [sys.executable, "-c", "import sys; sys.stdout.write('partial'); sys.exit(3)"], out, rec
        )
    assert (
        not out.exists() and out.with_suffix(".age.partial").exists()
    )  # kept for inspection, never final


def test_tampered_or_wrongly_keyed_files_do_not_decrypt(tmp_path: Path) -> None:
    ident, rec = tmp_path / "a" / "k", tmp_path / "a" / "r"
    f22.generate_age_key(ident, rec)
    out = tmp_path / "x.age"
    f22.encrypt_stream([sys.executable, "-c", "print('x' * 100000)"], out, rec)
    other = tmp_path / "b" / "k"
    f22.generate_age_key(other, tmp_path / "b" / "r")
    with pytest.raises(f22.F22Error, match="wrong key or damaged"):
        f22.decrypt_stream(out, other)
    data = bytearray(out.read_bytes())
    data[len(data) // 2] ^= 0x01
    out.write_bytes(bytes(data))
    with pytest.raises(f22.F22Error, match="wrong key or damaged"):
        f22.decrypt_stream(out, ident)
