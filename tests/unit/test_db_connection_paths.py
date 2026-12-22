"""The application can only reach the database through the guarded runtime path; owner
access (MIGRATION_DATABASE_URL) is confined to Alembic and the approved maintenance commands.
Static checks over src/ + alembic/ and the pure guard logic (no database)."""

import ast
from pathlib import Path
from typing import Any

import pytest

from pqp.storage.db import app_role_problems, owner_role_problems

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "pqp"


def _calls(path: Path) -> list[tuple[str, str]]:
    """(enclosing function, called name) for every call in a module."""
    out: list[tuple[str, str]] = []
    tree = ast.parse(path.read_text())
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            for node in ast.walk(fn):
                if isinstance(node, ast.Call):
                    f = node.func
                    name = f.id if isinstance(f, ast.Name) else getattr(f, "attr", "")
                    out.append((fn.name, name))
    return out


def _all_calls() -> dict[str, list[tuple[str, str]]]:
    files = [*SRC.rglob("*.py"), ROOT / "alembic" / "env.py"]
    return {p.relative_to(ROOT).as_posix(): _calls(p) for p in files}


def test_unguarded_engine_builder_is_only_used_by_the_guarded_factories() -> None:
    users = {
        (f, fn) for f, calls in _all_calls().items() for fn, name in calls
        if name == "create_db_engine"
    }  # fmt: skip
    assert users == {
        ("src/pqp/storage/db.py", "app_engine"),
        ("src/pqp/storage/db.py", "owner_engine"),
    }


def test_owner_engine_only_in_alembic_and_approved_maintenance() -> None:
    users = {
        (f, fn) for f, calls in _all_calls().items() for fn, name in calls
        if name == "owner_engine"
    }  # fmt: skip
    assert users == {
        ("src/pqp/cli/market_data_cli.py", "quality_adjusted_apply"),
        ("src/pqp/cli/market_data_cli.py", "quality_adjusted_rollback"),
        ("alembic/env.py", "run_migrations_online"),
    }


def test_every_other_cli_command_uses_the_app_engine() -> None:
    cli = {
        (f, fn) for f, calls in _all_calls().items() if f.startswith("src/pqp/cli/")
        for fn, name in calls if name == "app_engine"
    }  # fmt: skip
    assert len(cli) >= 8
    assert not {fn for _, fn in cli} & {"quality_adjusted_apply", "quality_adjusted_rollback"}


def test_migration_url_is_only_read_by_the_owner_path() -> None:
    readers = sorted(
        p.relative_to(ROOT).as_posix()
        for p in [*SRC.rglob("*.py"), ROOT / "alembic" / "env.py"]
        if "migration_database_url" in p.read_text()
    )
    assert readers == ["alembic/env.py", "src/pqp/cli/main.py", "src/pqp/core/config.py",
                       "src/pqp/storage/__init__.py", "src/pqp/storage/db.py"]  # fmt: skip
    env = (ROOT / "alembic" / "env.py").read_text()
    assert "database_url()" not in env.replace("migration_database_url()", "")
    assert 'x_args.get("url")' not in env  # no URL on the command line


# ---- guard logic ----------------------------------------------------------------------------

CLEAN: dict[str, Any] = {
    "login": "pqp_app", "acting": "pqp_app", "db": "pqp", "rolsuper": False,
    "rolcreaterole": False, "rolcreatedb": False, "rolbypassrls": False, "rolreplication": False,
    "member_of_db_owner": False, "member_of_schema_owner": False,
    "member_of_object_owner": False, "owns_bars": False,
}  # fmt: skip
OWNER = {
    **CLEAN, "login": "pqp", "acting": "pqp", "member_of_db_owner": True,
    "member_of_schema_owner": True, "member_of_object_owner": True, "owns_bars": True,
}  # fmt: skip


def test_runtime_role_is_accepted() -> None:
    assert app_role_problems(CLEAN, "pqp_app", app_env="prod") == []


@pytest.mark.parametrize(("change", "fragment"), [
    ({"login": "pqp", "acting": "pqp"}, "is not the runtime role 'pqp_app'"),
    ({"acting": "pqp"}, "SET ROLE"),
    ({"rolcreaterole": True}, "CREATEROLE"),
    ({"rolcreatedb": True}, "CREATEDB"),
    ({"rolbypassrls": True}, "BYPASSRLS"),
    ({"rolreplication": True}, "REPLICATION"),
    ({"member_of_db_owner": True}, "database owner"),
    ({"member_of_schema_owner": True}, "schema owner"),
    ({"member_of_object_owner": True}, "object owner"),
])  # fmt: skip
def test_privileged_or_foreign_logins_are_refused(change: dict[str, Any], fragment: str) -> None:
    problems = app_role_problems({**CLEAN, **change}, "pqp_app", app_env="prod")
    assert problems and fragment in "; ".join(problems)


def test_owner_is_refused_for_the_application_outside_tests() -> None:
    for env, db in (("dev", "pqp"), ("prod", "pqp"), ("dev", "pqp_test"), ("test", "pqp")):
        assert app_role_problems({**OWNER, "db": db}, "pqp_app", app_env=env), (env, db)


def test_test_escape_hatch_is_limited_to_test_env_on_test_database() -> None:
    assert app_role_problems({**OWNER, "db": "pqp_test"}, "pqp_app", app_env="test") == []
    # never for a superuser, not even in tests
    su = {**OWNER, "db": "pqp_test", "rolsuper": True}
    assert app_role_problems(su, "pqp_app", app_env="test") == ["login 'pqp' is a superuser"]


def test_owner_path_refuses_the_runtime_role_and_non_owners() -> None:
    assert owner_role_problems(OWNER, "pqp_app") == []
    assert owner_role_problems({**OWNER, "owns_bars": None}, "pqp_app") == []  # fresh database
    assert "is the runtime role" in owner_role_problems(CLEAN, "pqp_app")[0]
    other = {**CLEAN, "login": "someone"}
    assert owner_role_problems(other, "pqp_app") == ["login 'someone' does not own md.bars"]
