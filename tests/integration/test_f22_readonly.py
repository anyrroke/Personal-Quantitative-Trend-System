# ruff: noqa: E501 - long SQL literals
"""Phase 3B-F2-2a: f22.py building blocks against the *_test database.

Read-only parts use a superuser connection with default_transaction_read_only=on. Parts that
need data (probe table, temporary roles for revoke.sql) run inside superuser transactions
that are ALWAYS rolled back; nothing is committed, no database or role is created for real.
Production is never contacted.
"""

import importlib.util
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from sqlalchemy import Connection, text

from pqp.core.config import get_settings
from pqp.storage import privileges as pv
from pqp.storage.models import Base

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str, rel: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


f22 = _load("f22", "scripts/f22.py")
gen = _load("gen0004_f22", "scripts/gen_migration_0004.py")


@pytest.fixture(scope="module", autouse=True)
def _superuser_configured() -> None:
    if get_settings().test_superuser_url is None:
        pytest.skip("TEST_SUPERUSER_URL is required")


@pytest.fixture
def ro() -> Iterator[Any]:
    conn = f22.connect("superuser", "pqp_test")
    conn.execute("SET default_transaction_read_only = on")
    conn.commit()
    yield conn
    conn.close()


@pytest.fixture
def rw() -> Iterator[Any]:
    """Superuser on pqp_test; every test transaction is rolled back by f22.fingerprint or here."""
    conn = f22.connect("superuser", "pqp_test")
    yield conn
    conn.rollback()
    conn.close()


# ---- identity --------------------------------------------------------------------------------------


def test_facts_identify_the_test_database_and_the_audited_cluster(ro: Any) -> None:
    f = f22.read_facts(ro, cluster=True)
    assert (f.datname, f.owner, f.read_only, f.rolsuper) == ("pqp_test", "pqp", "on", True)
    assert f.system_identifier == f22.CLUSTER_ID and f.oid != f22.PROD_OID
    st = f22.RunState(run_id="00000000-0000-4000-8000-000000000000", created_at="x", cluster_id=f22.CLUSTER_ID,
                      data_directory=f.data_directory, port=f.port, prod_oid=f22.PROD_OID, superuser_login=f.login,
                      databases={"rehearsal": {"name": f22.TARGETS["rehearsal"], "oid": f.oid}})  # fmt: skip
    problems = f22.write_target_problems(f, st, "rehearsal", "superuser")
    assert any(p.startswith("check 1") for p in problems)  # pqp_test can never be a write target


# ---- fingerprint ------------------------------------------------------------------------------------


def test_fingerprint_is_deterministic_and_covers_every_table_and_sequence(ro: Any) -> None:
    a, b = f22.fingerprint(ro), f22.fingerprint(ro)
    assert a == b
    expected = {
        name
        for name in Base.metadata.tables
        if not Base.metadata.tables[name].info.get("pending_revision")
    }
    assert set(a["tables"]) == expected | {"public.alembic_version"}
    for name, entry in a["tables"].items():
        assert entry["rows"] == ro.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
    ro.rollback()
    assert len(a["sequences"]) == 23 and all(
        len(v["definition"]) == 7 for v in a["sequences"].values()
    )
    assert len(a["database_digest"]) == 64


CASES = [  # (type, elem, sql_a, sql_b, equal)
    ("numeric", None, "10.5::numeric", "10.500000::numeric", False),
    ("numeric", None, "'NaN'::numeric", "0::numeric", False),
    ("text", None, "NULL::text", "''::text", False),
    ("text", None, "'NULL'::text", "NULL::text", False),
    ("text", None, "U&'\\00E9'", "U&'e\\0301'", False),  # NFC vs NFD: never normalised
    ("text", None, "'a b'", "'a  b'", False),
    ("varchar", None, "'x'::varchar", "'x'::varchar", True),
    ("jsonb", None, '\'{"a": 1, "b": 2}\'::jsonb', '\'{"b":2,"a":1}\'::jsonb', True),
    ("jsonb", None, "'{\"a\": 1.0}'::jsonb", "'{\"a\": 1}'::jsonb", False),
    ("jsonb", None, "'null'::jsonb", "NULL::jsonb", False),
    ("_varchar", "varchar", "ARRAY['a', NULL]::varchar[]", "ARRAY['a', 'NULL']::varchar[]", False),
    ("_varchar", "varchar", "ARRAY['a,b']::varchar[]", "ARRAY['a', 'b']::varchar[]", False),
    ("_varchar", "varchar", "'{}'::varchar[]", "NULL::varchar[]", False),
    (
        "_varchar",
        "varchar",
        "ARRAY[ARRAY['a','b']]::varchar[]",
        "ARRAY['a','b']::varchar[]",
        False,
    ),  # dimensions count
    ("float8", None, "0.0::float8", "'-0'::float8", False),
    ("float8", None, "0.1::float8 + 0.2::float8", "0.3::float8", False),
    (
        "timestamptz",
        None,
        "'2026-01-01 00:00:00+00'::timestamptz",
        "'2026-01-01 09:00:00+09'::timestamptz",
        True,
    ),
    (
        "timestamptz",
        None,
        "'2026-01-01 00:00:00+00'::timestamptz",
        "'2026-01-01 00:00:00.000001+00'::timestamptz",
        False,
    ),
    (
        "timestamptz",
        None,
        "'infinity'::timestamptz",
        "'9999-12-31 23:59:59.999999+00'::timestamptz",
        False,
    ),
    ("date", None, "'infinity'::date", "'9999-12-31'::date", False),
    ("bool", None, "true", "false", False),
    ("int8", None, "1::int8", "1::int8", True),
]


@pytest.mark.parametrize(("typ", "elem", "a", "b", "equal"), CASES)
def test_canonical_encoding(
    ro: Any, typ: str, elem: str | None, a: str, b: str, equal: bool
) -> None:
    expr = f22.field_expr("x", typ, elem)
    va = ro.execute(f"SELECT {expr} FROM (SELECT {a} AS x) v").fetchone()[0]
    vb = ro.execute(f"SELECT {expr} FROM (SELECT {b} AS x) v").fetchone()[0]
    ro.rollback()
    assert (va == vb) is equal, (va, vb)
    assert va == "N" or va.startswith("V")


def test_timestamps_do_not_depend_on_the_session_time_zone(ro: Any) -> None:
    expr = f22.field_expr("x", "timestamptz")
    out = []
    for tz in ("UTC", "Asia/Tokyo", "America/New_York"):
        ro.execute(f"SET TimeZone = '{tz}'")
        out.append(
            ro.execute(
                f"SELECT {expr} FROM (SELECT '2026-08-19 13:30:00+00'::timestamptz AS x) v"
            ).fetchone()[0]
        )
    ro.rollback()
    assert len(set(out)) == 1 and out[0] == "V27:2026-08-19T13:30:00.000000Z"


def _probe(conn: Any, rows: list[tuple[int, str | None]]) -> dict[str, Any]:
    conn.execute("CREATE TABLE public.zz_f22_probe (id int PRIMARY KEY, v text)")
    for r in rows:
        conn.execute("INSERT INTO public.zz_f22_probe VALUES (%s, %s)", r)
    return dict(
        f22.fingerprint(conn, schemas=("public",))["tables"]["public.zz_f22_probe"]
    )  # rolls back


def test_fingerprint_ignores_physical_order_and_detects_every_change(rw: Any) -> None:
    base = _probe(rw, [(1, "a"), (2, "b"), (3, None)])
    assert _probe(rw, [(3, None), (2, "b"), (1, "a")]) == base  # insertion order irrelevant
    rw.execute("CREATE TABLE public.zz_f22_probe (id int PRIMARY KEY, v text)")
    rw.execute("INSERT INTO public.zz_f22_probe VALUES (1, 'a'), (2, 'b'), (3, NULL)")
    rw.execute("UPDATE public.zz_f22_probe SET v = v WHERE id = 1")  # new tuple version, same value
    assert dict(f22.fingerprint(rw, schemas=("public",))["tables"]["public.zz_f22_probe"]) == base
    for rows in (
        [(1, "a"), (2, "B"), (3, None)],
        [(1, "a"), (2, "b"), (3, "")],
        [(1, "a"), (2, "b")],
        [(1, "a"), (2, "b"), (4, None)],
    ):
        assert _probe(rw, rows)["digest"] != base["digest"], rows


def test_fingerprint_spans_chunks_deterministically(rw: Any) -> None:
    rw.execute("CREATE TABLE public.zz_f22_probe (id int PRIMARY KEY, v text)")
    rw.execute(
        f"INSERT INTO public.zz_f22_probe SELECT g, md5(g::text) FROM generate_series(1, {f22.CHUNK_ROWS + 5}) g"
    )
    a = dict(f22.fingerprint(rw, schemas=("public",))["tables"]["public.zz_f22_probe"])
    rw.execute("CREATE TABLE public.zz_f22_probe (id int PRIMARY KEY, v text)")
    rw.execute(
        f"INSERT INTO public.zz_f22_probe SELECT g, md5(g::text) FROM generate_series({f22.CHUNK_ROWS + 5}, 1, -1) g"
    )
    b = dict(f22.fingerprint(rw, schemas=("public",))["tables"]["public.zz_f22_probe"])
    assert a == b and a["rows"] == f22.CHUNK_ROWS + 5


# ---- ACL / ownership, schema dump, special checks ----------------------------------------------------


def test_acl_snapshot_records_extension_and_object_ownership(ro: Any) -> None:
    a, b = f22.acl_snapshot(ro), f22.acl_snapshot(ro)
    assert a == b and set(a) == set(f22.ACL_SNAPSHOT_SQL)
    gist = next(r for r in a["extensions"] if r[0] == "btree_gist")
    assert gist[1] == "pqp" and gist[4].endswith(
        ":188"
    )  # trusted extension: owner pqp, members superuser
    assert a["database"][0][0] == "pqp" and a["database"][0][5] == "{pqp=CTc/pqp}"
    assert a["database_settings"] == [["*", "{TimeZone=UTC}"]]
    assert {r[2] for r in a["relations"]} == {"pqp"} and a["default_acl"] == []


def test_schema_dump_is_read_only_and_normalised() -> None:
    a, b = f22.schema_dump("pqp_test"), f22.schema_dump("pqp_test")
    assert a == b and "CREATE TABLE md.bars" in a and "\\restrict" not in a and "\n\n" not in a
    assert "ALTER TABLE md.bars OWNER TO pqp;" in a


def test_special_checks_run_on_an_empty_test_database(ro: Any) -> None:
    assert f22.special_checks(ro) == {"mrna_non_valid": [], "mrna_key_bars": [], "adjusted": []}


# ---- revoke.sql: complete lifecycle of temporary roles (rolled back) ----------------------------------

APP, REV = "zz_f22t_app", "zz_f22t_reviewer"
UPGRADE = (ROOT / "docs/migrations/0004/upgrade.sql").read_text()


def _shdepend(su: Connection) -> int:
    return int(su.execute(text(
        "SELECT count(*) FROM pg_shdepend WHERE refobjid IN (SELECT oid FROM pg_roles WHERE rolname IN (:a, :r))"
    ), {"a": APP, "r": REV}).scalar_one())  # fmt: skip


def _privileges(su: Connection, role: str) -> int:
    return int(su.execute(text(
        "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace, "
        "unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p "
        "WHERE n.nspname = ANY(:s) AND c.relkind IN ('r','v','S') AND has_table_privilege(:r, c.oid, p)"
    ), {"s": list(pv.SCHEMAS), "r": role}).scalar_one())  # fmt: skip


def test_revoke_sql_removes_every_privilege_of_the_temporary_roles(su: Connection) -> None:
    assert not su.execute(
        text("SELECT 1 FROM pg_roles WHERE rolname IN (:a, :r)"), {"a": APP, "r": REV}
    ).first()
    cur = su.connection.dbapi_connection.cursor()  # type: ignore[union-attr]
    cur.execute(gen.roles_sql("pqp", APP, REV))
    su.execute(text("SET ROLE pqp"))
    cur.execute(UPGRADE)
    cur.execute(gen.grants_sql("pqp", APP, REV))
    su.execute(text("RESET ROLE"))
    assert _privileges(su, APP) > 0 and _privileges(su, REV) > 0 and _shdepend(su) > 0
    assert su.execute(
        text("SELECT has_database_privilege(:a, current_database(), 'CONNECT')"), {"a": APP}
    ).scalar_one()
    su.execute(text("SET ROLE pqp"))
    cur.execute(gen.revoke_sql("pqp", APP, REV))
    cur.execute(gen.revoke_sql("pqp", APP, REV))  # re-runnable
    su.execute(text("RESET ROLE"))
    assert (_privileges(su, APP), _privileges(su, REV), _shdepend(su)) == (0, 0, 0)
    schema_usage = su.execute(text(
        "SELECT count(*) FROM unnest(CAST(:s AS text[])) s WHERE has_schema_privilege(:a, s, 'USAGE') OR has_schema_privilege(:r, s, 'USAGE')"
    ), {"s": [x for x in pv.SCHEMAS], "a": APP, "r": REV}).scalar_one()  # fmt: skip
    assert schema_usage == 0
    assert not su.execute(
        text("SELECT has_database_privilege(:a, current_database(), 'CONNECT')"), {"a": APP}
    ).scalar_one()
    su.execute(
        text(f"DROP ROLE {APP}")
    )  # succeeds only because nothing depends on the roles any more
    su.execute(text(f"DROP ROLE {REV}"))
    assert not su.execute(
        text("SELECT 1 FROM pg_roles WHERE rolname IN (:a, :r)"), {"a": APP, "r": REV}
    ).first()


def test_revoke_sql_refuses_when_roles_do_not_exist(su: Connection) -> None:
    import psycopg

    sp = su.begin_nested()
    with (
        pytest.raises(psycopg.Error, match="do not exist"),
        su.connection.dbapi_connection.cursor() as cur,
    ):  # type: ignore[union-attr]
        cur.execute(gen.revoke_sql("pqp", APP, REV))
    sp.rollback()
