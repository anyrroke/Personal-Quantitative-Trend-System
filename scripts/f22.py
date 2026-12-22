# ruff: noqa: E501 - SQL and command text are kept verbatim
"""Phase 3B-F2-2 rehearsal tool: backup/restore validation, migration 0004 rehearsal and
temporary-role lifecycle on ISOLATED rehearsal databases (never on production).

Safety model
------------
* Default is a DRY RUN: `plan --stage b|c|d|e` prints every step (target, login, SQL or
  argv, what it modifies) and opens NO database connection.
* A mutating step runs only via `execute --stage S --step N --run <RUN_UUID> --execute`, one
  step at a time, and only after the seven identity checks pass for THAT step:
    1. target name is on the write whitelist (pqp_f22_ref_test / pqp_f22_rehearsal_test),
       ends with _test and is not a forbidden name (pqp, pqp_test, postgres, templates);
    2. target OID equals the OID recorded for this run and is not the production OID;
    3. cluster system identifier, data directory and port equal the recorded ones;
    4. the database comment carries this run's UUID and the database's role (ref/rehearsal);
    5. the database owner is pqp;
    6. the login is the one the step requires (superuser socket or owner pqp) and no
       SET ROLE is in effect (current_user = session_user);
    7. the run-state file is unmodified (SHA-256 sidecar).
* Production (pqp) can only be READ, by the read-only subcommands, and only with an explicit
  `--prod-access audit-role|superuser-readonly` (decision P0-1 is the user's). In
  superuser-readonly mode the read-only flag is an accident guard, not a privilege.
* Forbidden everywhere: pg_restore -C/--create, -c/--clean, --no-owner, --no-acl, any
  target named pqp; DROP OWNED; advisory-lock functions; database URLs on the command line.

Credentials come from .env (TEST_SUPERUSER_URL: superuser over the local socket, no
password; TEST_DATABASE_URL: the owner login pqp) and are never printed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

ROOT = Path(__file__).resolve().parents[1]
MIG = ROOT / "docs" / "migrations" / "0004"

# ---- fixed facts of the audited cluster (Phase 3B-F1 / recovery audit 2026-11-14) ----------
PROD_DB = "pqp"
PROD_OID = 16385
CLUSTER_ID = "7705355354125171496"
DB_OWNER = "pqp"
TARGETS: dict[str, str] = {"ref": "pqp_f22_ref_test", "rehearsal": "pqp_f22_rehearsal_test"}
FORBIDDEN_NAMES = frozenset({"pqp", "pqp_test", "postgres", "template0", "template1"})
PRODUCTION_ROLES = frozenset({"pqp", "pqp_app", "pqp_reviewer", "pqp_audit_ro"})
ZZ_APP = "zz_f22_app"
ZZ_REVIEWER = "zz_f22_reviewer"
DATA_SCHEMAS = ("ref", "raw", "md", "fund", "macro", "dq", "curated", "public")
CHUNK_ROWS = 65_536
MIN_FREE_BYTES = 20 * 1024**3
SPACE_FACTOR = 10
RUN_ROOT = ROOT / "data" / "f22"
BACKUP_ROOT = ROOT / "data" / "backups" / "f22"

FORBIDDEN_RESTORE_FLAGS = (
    "-C",
    "--create",
    "-c",
    "--clean",
    "--no-owner",
    "-O",
    "--no-acl",
    "-x",
    "--no-privileges",
)
SESSION_SETTINGS = (
    "SET TimeZone = 'UTC'",
    "SET DateStyle = 'ISO, YMD'",
    "SET IntervalStyle = 'iso_8601'",
    "SET extra_float_digits = 1",
    "SET bytea_output = 'hex'",
    "SET client_encoding = 'UTF8'",
    "SET standard_conforming_strings = on",
    "SET statement_timeout = '30min'",
    "SET lock_timeout = '10s'",
)

Login = Literal["superuser", "owner", "prod-read", "audit", "none"]
Mutates = Literal["none", "file", "cluster-catalog", "database", "prod-acl"]


class GuardError(Exception):
    """An identity / whitelist check failed: nothing was executed."""


class F22Error(Exception):
    """A step failed after its checks passed (the step's transaction was rolled back)."""


# ---- steps and plans ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Step:
    stage: str
    number: int
    title: str
    login: Login
    target: str  # database name, "cluster", "files" or "-"
    mutates: Mutates
    sql: str | None = None
    argv: tuple[str, ...] | None = None
    action: str | None = None  # name of a built-in action (see ACTIONS)
    expect: str = ""

    def render(self) -> str:
        head = f"[{self.stage}:{self.number}] {self.title}\n    login={self.login} target={self.target} modifies={self.mutates}"
        body = []
        if self.sql:
            body.append(
                "    SQL:\n" + "\n".join("      " + line for line in self.sql.strip().splitlines())
            )
        if self.argv:
            body.append("    argv: " + " ".join(self.argv))
        if self.action:
            body.append(f"    action: {self.action}")
        if self.expect:
            body.append(f"    expect: {self.expect}")
        return "\n".join([head, *body])


def _db_comment(run: str, role: str) -> str:
    return f"PQP-F22 {run} {role}"


def plan_stage_c() -> list[Step]:
    r = TARGETS["rehearsal"]
    pre = "assert the four 0004 data tables are empty and dq.rule_sets is in its seeded state"
    return [
        Step(
            "c",
            1,
            "upgrade 0003 -> 0004 (draft loaded from a temporary versions dir)",
            "owner",
            r,
            "database",
            action="migrate_up",
            expect="version 0004; 6 relations, 3 functions, write-lock trigger; alembic check clean; pre-existing tables' fingerprint = REF",
        ),
        Step(
            "c",
            2,
            "downgrade 0004 -> 0003 without references (E1)",
            "owner",
            r,
            "database",
            action="migrate_down",
            expect="version 0003; schema, data AND sequences identical to REF",
        ),
        Step(
            "c",
            3,
            "upgrade again for the reference tests (E2)",
            "owner",
            r,
            "database",
            action="migrate_up",
            expect="version 0004",
        ),
        Step(
            "c",
            4,
            "E3a: committed dq.events reference to bars-v2",
            "owner",
            r,
            "database",
            sql=REF_INSERT_EVENT,
            expect="1 row; event_id recorded",
        ),
        Step(
            "c",
            5,
            "E3b: committed dq.quality_scores reference to bars-v2",
            "owner",
            r,
            "database",
            sql=REF_INSERT_SCORE,
            expect="1 row; score_id recorded",
        ),
        Step(
            "c",
            6,
            f"E3: downgrade must be refused by the events check ({pre})",
            "owner",
            r,
            "database",
            action="migrate_down_expect_refusal:events",
            expect="SQLSTATE 23001 'downgrade 0004 refused: dq.events reference rule versions in dq.rule_sets'; still 0004",
        ),
        Step(
            "c",
            7,
            "E4: clear the events reference (REQUIRES SEPARATE APPROVAL: append-only trigger bypass in REHEARSAL only)",
            "owner",
            r,
            "database",
            sql=ref_clear_sql("dq.events", "event_id", "details"),
            expect="exactly 1 row deleted; trigger re-enabled (tgenabled = O)",
        ),
        Step(
            "c",
            8,
            f"E4: downgrade must be refused by the scores check ({pre})",
            "owner",
            r,
            "database",
            action="migrate_down_expect_refusal:scores",
            expect="SQLSTATE 23001 'downgrade 0004 refused: dq.quality_scores reference rule versions in dq.rule_sets'",
        ),
        Step(
            "c",
            9,
            "E5: clear the scores reference (REQUIRES SEPARATE APPROVAL)",
            "owner",
            r,
            "database",
            sql=ref_clear_sql("dq.quality_scores", "score_id", "components"),
            expect="exactly 1 row deleted; trigger re-enabled",
        ),
        Step(
            "c",
            10,
            "E5: downgrade succeeds",
            "owner",
            r,
            "database",
            action="migrate_down",
            expect="version 0003",
        ),
        Step(
            "c",
            11,
            "E6: compare with REF",
            "superuser",
            r,
            "none",
            action="verify_against_ref:seq+1",
            expect="identical except dq.events_event_id_seq and dq.quality_scores_score_id_seq each +1",
        ),
        Step(
            "c",
            12,
            "F: final upgrade 0003 -> 0004",
            "owner",
            r,
            "database",
            action="migrate_up",
            expect="schema equal to the c1 result except rule_sets timestamps",
        ),
        Step(
            "c",
            13,
            "I: catalog check (constraints, indexes, triggers, functions, write-lock behaviour)",
            "owner",
            r,
            "none",
            action="catalog_check",
            expect="all as in the R1.2 / R1.2.1 reports",
        ),
    ]


def plan_stage_d() -> list[Step]:
    r = TARGETS["rehearsal"]
    gen = load_generator()
    return [
        Step(
            "d",
            0,
            "H0: temporary roles do not exist and are not production names",
            "superuser",
            "cluster",
            "none",
            action="roles_absent",
        ),
        Step(
            "d",
            1,
            "H1: create temporary roles (CONNECT on REHEARSAL only)",
            "superuser",
            r,
            "cluster-catalog",
            sql=gen.roles_sql(DB_OWNER, ZZ_APP, ZZ_REVIEWER),
            expect="roles exist; CONNECT only on REHEARSAL (+ PUBLIC defaults of postgres/template1)",
        ),
        Step(
            "d",
            2,
            "H1: random in-memory password for the app login",
            "superuser",
            "cluster",
            "cluster-catalog",
            action="set_password",
        ),
        Step(
            "d",
            3,
            "H2: grants (owner)",
            "owner",
            r,
            "database",
            sql=gen.grants_sql(DB_OWNER, ZZ_APP, ZZ_REVIEWER),
            expect="matrix applied",
        ),
        Step(
            "d",
            4,
            "H3: verify privilege matrix, app_engine login, probes in rolled-back transactions",
            "superuser",
            r,
            "none",
            action="roles_verify",
        ),
        Step(
            "d",
            5,
            "H4: revoke (owner)",
            "owner",
            r,
            "database",
            sql=gen.revoke_sql(DB_OWNER, ZZ_APP, ZZ_REVIEWER),
            expect="no privileges left",
        ),
        Step(
            "d",
            6,
            "H5: revoke verification (pg_shdepend in all databases, has_* false, schema dump = pre-H1)",
            "superuser",
            r,
            "none",
            action="roles_revoked",
        ),
        Step(
            "d",
            7,
            "H6: drop roles (never DROP OWNED)",
            "superuser",
            "cluster",
            "cluster-catalog",
            sql=f"DROP ROLE {ZZ_APP};\nDROP ROLE {ZZ_REVIEWER};",
        ),
        Step(
            "d",
            8,
            "H7: residue check",
            "superuser",
            "cluster",
            "none",
            action="roles_residue",
            expect="pg_roles / pg_auth_members / pg_shdepend / pg_db_role_setting: nothing",
        ),
    ]


def plan_stage_e(run: str = "<RUN_UUID>") -> list[Step]:
    steps = [
        Step(
            "e",
            1,
            "production final fingerprint, compared with the backup snapshot",
            "prod-read",
            PROD_DB,
            "none",
            action="prod_final_check",
            expect="identical: production was not modified",
        ),
    ]
    for n, (role, name) in enumerate(TARGETS.items(), start=2):
        steps.append(
            Step(
                "e",
                n,
                f"drop {role} database (REQUIRES SEPARATE APPROVAL, by recorded OID)",
                "superuser",
                "cluster",
                "cluster-catalog",
                sql=f"DROP DATABASE {name};  -- only after the OID / marker checks of this run",
                expect="gone",
            )
        )
    return steps


PLANS: dict[str, Callable[[], list[Step]]] = {
    "c": plan_stage_c,
    "d": plan_stage_d,
    "e": plan_stage_e,
}


def create_db_sql(name: str, run: str, role: str) -> str:
    check_target_name(name)
    return (
        f"CREATE DATABASE {name} OWNER {DB_OWNER} TEMPLATE template0 ENCODING 'UTF8' "
        f"LC_COLLATE 'en_US.UTF-8' LC_CTYPE 'en_US.UTF-8' LOCALE_PROVIDER libc;\n"
        f"COMMENT ON DATABASE {name} IS '{_db_comment(run, role)}';\n"
        f"REVOKE ALL ON DATABASE {name} FROM PUBLIC;\n"
        f"ALTER DATABASE {name} SET TimeZone = 'UTC';"
    )


def validate_restore_argv(argv: Sequence[str]) -> None:
    bad = [
        a
        for a in argv
        if a in FORBIDDEN_RESTORE_FLAGS or a.split("=")[0] in FORBIDDEN_RESTORE_FLAGS
    ]
    if bad:
        raise GuardError(f"forbidden pg_restore flags: {bad}")
    if "-d" not in argv:
        raise GuardError("pg_restore needs an explicit -d target")
    check_target_name(argv[argv.index("-d") + 1])
    if any("://" in a for a in argv):
        raise GuardError("no connection URL on the command line")


REF_INSERT_EVENT = (
    "INSERT INTO dq.events (check_type, severity, data_category, message, details)\n"
    "VALUES ('PRICE_ANOMALY', 'INFO', 'BAR', 'F22 rehearsal reference',\n"
    "        jsonb_build_object('rule_version', 'bars-v2', 'f22_run', :run))\nRETURNING event_id;"
)
REF_INSERT_SCORE = (
    "INSERT INTO dq.quality_scores (source, data_category, window_start, window_end, score, components)\n"
    "VALUES ('yfinance', 'BAR', '2026-01-01T00:00Z', '2026-01-02T00:00Z', 100,\n"
    "        jsonb_build_object('rule_version', 'bars-v2', 'f22_run', :run))\nRETURNING score_id;"
)


def ref_clear_sql(table: str, key: str, payload: str) -> str:
    return (
        "BEGIN;\nSET LOCAL lock_timeout = '10s';\n"
        f"ALTER TABLE {table} DISABLE TRIGGER trg_append_only_row;\n"
        f"DELETE FROM {table} WHERE {key} = :id AND {payload} ->> 'f22_run' = :run;  -- must be exactly 1 row, else ROLLBACK\n"
        f"ALTER TABLE {table} ENABLE TRIGGER trg_append_only_row;\nCOMMIT;"
    )


# ---- F2-2b-1: read-only audit login --------------------------------------------------------------
#
# Two candidate privilege models (decision pending, see docs/audits/phase3b-f2-2b-1/README.md):
#   "predefined": membership in pg_read_all_data - SELECT on every table/view/sequence and USAGE
#                 on every schema of EVERY database the login can CONNECT to (cluster-wide,
#                 includes future tables and databases with PUBLIC CONNECT: postgres, template1);
#   "scoped":     explicit grants inside the target database only - USAGE on the data schemas,
#                 SELECT on the tables and sequences that exist at grant time (re-run after every
#                 migration; no ALTER DEFAULT PRIVILEGES, so pg_default_acl stays empty).

AUDIT_ROLE = "pqp_audit_ro"
AUDIT_SCHEMAS = ("ref", "raw", "md", "fund", "macro", "dq", "curated", "public")
AuditModel = Literal["predefined", "scoped"]


def audit_role_create_sql(role: str = AUDIT_ROLE) -> str:
    """Superuser, connected to the maintenance database `postgres` (cluster catalog only)."""
    return (
        f"CREATE ROLE {role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT CONNECTION LIMIT 3;\n"
        f"ALTER ROLE {role} SET default_transaction_read_only = on;\n"
        f"ALTER ROLE {role} SET statement_timeout = '30min';\n"
        f"ALTER ROLE {role} SET idle_in_transaction_session_timeout = '60min';"
    )


def audit_grants_sql(model: AuditModel, database: str, role: str = AUDIT_ROLE) -> str:
    """Privileges of the audit login. "predefined": superuser; "scoped": owner `pqp`, run while
    connected to `database` (the grants are objects of that database)."""
    connect = f"GRANT CONNECT ON DATABASE {database} TO {role};"
    if model == "predefined":
        return f"GRANT pg_read_all_data TO {role} WITH INHERIT TRUE, SET FALSE, ADMIN FALSE;\n{connect}"
    schemas = ", ".join(AUDIT_SCHEMAS)
    data = ", ".join(s for s in AUDIT_SCHEMAS if s != "public")  # public: USAGE already via PUBLIC
    return (
        f"{connect}\n"
        f"GRANT USAGE ON SCHEMA {data} TO {role};\n"
        f"GRANT SELECT ON ALL TABLES IN SCHEMA {schemas} TO {role};\n"
        f"GRANT SELECT ON ALL SEQUENCES IN SCHEMA {schemas} TO {role};"
    )


def audit_revoke_sql(model: AuditModel, database: str, role: str = AUDIT_ROLE) -> str:
    """Inverse of audit_grants_sql (then the DBA runs DROP ROLE after the residue check)."""
    if model == "predefined":
        return f"REVOKE CONNECT ON DATABASE {database} FROM {role};\nREVOKE pg_read_all_data FROM {role};"
    schemas = ", ".join(AUDIT_SCHEMAS)
    data = ", ".join(s for s in AUDIT_SCHEMAS if s != "public")
    return (
        f"REVOKE ALL ON ALL TABLES IN SCHEMA {schemas} FROM {role};\n"
        f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {schemas} FROM {role};\n"
        f"REVOKE ALL ON SCHEMA {data} FROM {role};\n"
        f"REVOKE ALL ON DATABASE {database} FROM {role};"
    )


AUDIT_MATRIX_SQL = """
SELECT n.nspname || '.' || c.relname AS rel, c.relkind::text AS kind,
       has_table_privilege(%(r)s, c.oid, 'SELECT') AS sel,
       has_table_privilege(%(r)s, c.oid, 'INSERT') OR has_table_privilege(%(r)s, c.oid, 'UPDATE')
         OR has_table_privilege(%(r)s, c.oid, 'DELETE') OR has_table_privilege(%(r)s, c.oid, 'TRUNCATE')
         OR has_table_privilege(%(r)s, c.oid, 'REFERENCES') OR has_table_privilege(%(r)s, c.oid, 'TRIGGER') AS write
FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = ANY(%(s)s) AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
ORDER BY 1
"""
AUDIT_ROLE_SQL = """
SELECT r.rolsuper, r.rolcreaterole, r.rolcreatedb, r.rolreplication, r.rolbypassrls, r.rolinherit, r.rolconnlimit,
       coalesce((SELECT array_agg(g.rolname::text ORDER BY g.rolname) FROM pg_catalog.pg_auth_members m
                 JOIN pg_catalog.pg_roles g ON g.oid = m.roleid WHERE m.member = r.oid), '{}') AS member_of,
       has_database_privilege(r.oid, current_database(), 'CREATE') AS db_create,
       has_database_privilege(r.oid, current_database(), 'TEMP') AS db_temp,
       (SELECT count(*) FROM pg_catalog.pg_namespace n WHERE has_schema_privilege(r.oid, n.oid, 'CREATE')) AS schemas_create
FROM pg_catalog.pg_roles r WHERE r.rolname = %(r)s
"""


def audit_role_problems(
    attrs: dict[str, Any], matrix: Sequence[dict[str, Any]], model: AuditModel
) -> list[str]:
    """What is wrong with an audit login (empty list = acceptable)."""
    p: list[str] = []
    for flag in ("rolsuper", "rolcreaterole", "rolcreatedb", "rolreplication", "rolbypassrls"):
        if attrs[flag]:
            p.append(f"{flag} must be false")
    if not attrs["rolinherit"]:
        p.append("rolinherit must be true")
    if attrs["rolconnlimit"] not in range(1, 4):
        p.append("connection limit must be 1..3")
    expected = ["pg_read_all_data"] if model == "predefined" else []
    if list(attrs["member_of"]) != expected:
        p.append(f"memberships must be exactly {expected}, got {list(attrs['member_of'])}")
    if attrs["db_create"] or attrs["db_temp"] or attrs["schemas_create"]:
        p.append("must not have CREATE / TEMP on the database or CREATE on any schema")
    for row in matrix:
        if row["write"]:
            p.append(f"write privilege on {row['rel']}")
        if not row["sel"]:
            p.append(f"cannot read {row['rel']} (pg_dump would fail)")
    return p


def scram_verifier(password: str, *, salt: bytes | None = None, iterations: int = 4096) -> str:
    """Client-side SCRAM-SHA-256 verifier (RFC 5802 / 7677, PostgreSQL format) so the server
    never receives the plain password (an ALTER ROLE that fails is logged with its text)."""
    import base64
    import hmac

    if not password.isascii():
        raise F22Error("generated passwords are ASCII (no SASLprep needed)")
    salt = salt if salt is not None else os.urandom(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()

    def b64(raw: bytes) -> str:
        return base64.b64encode(raw).decode()

    return f"SCRAM-SHA-256${iterations}:{b64(salt)}${b64(stored_key)}:{b64(server_key)}"


def new_password() -> str:
    import secrets

    return secrets.token_urlsafe(48)  # 64 ASCII characters, ~384 bits


def pgpass_line(host: str, port: int, database: str, user: str, password: str) -> str:
    def esc(v: str) -> str:
        return v.replace("\\", "\\\\").replace(":", "\\:")

    return ":".join(esc(v) for v in (host, str(port), database, user, password))


def write_pgpass_entry(
    path: Path, host: str, port: int, database: str, user: str, password: str
) -> None:
    """Add exactly one entry; never prints it. Refuses a pgpass file that is not 0600 or that
    already has an entry for the same host/port/database/user."""
    line = pgpass_line(host, port, database, user, password)
    prefix = line.rsplit(":", 1)[0] + ":"
    with private_umask():
        if path.exists():
            if path.stat().st_mode & 0o077:
                raise GuardError(f"{path} must have mode 0600")
            if any(existing.startswith(prefix) for existing in path.read_text().splitlines()):
                raise GuardError("a pgpass entry for this host/port/database/user already exists")
        with path.open("a") as fh:
            fh.write(line + "\n")
        path.chmod(0o600)


def plan_stage_b1(model: AuditModel = "scoped") -> list[Step]:
    return [
        Step(
            "b1",
            1,
            f"create the audit login {AUDIT_ROLE} (cluster catalog; connected to postgres)",
            "superuser",
            "cluster",
            "cluster-catalog",
            sql=audit_role_create_sql(),
            expect="role exists with the attributes above",
        ),
        Step(
            "b1",
            2,
            f"grant the read-only privileges (model: {model}) - CHANGES THE pqp DATABASE ACL",
            "superuser" if model == "predefined" else "owner",
            PROD_DB,
            "prod-acl",
            sql=audit_grants_sql(model, PROD_DB),
            expect="only SELECT / USAGE / CONNECT, see the privilege matrix",
        ),
        Step(
            "b1",
            3,
            "password: client-side SCRAM verifier; ALTER ROLE ... PASSWORD '<verifier>'",
            "superuser",
            "cluster",
            "cluster-catalog",
            action="audit_role_password",
        ),
        Step(
            "b1",
            4,
            "~/.pgpass entry (umask 077, mode 0600, never printed)",
            "none",
            "files",
            "file",
            action="audit_pgpass",
        ),
        Step(
            "b1",
            5,
            f"verify as {AUDIT_ROLE} itself: attributes, memberships, privilege matrix, read checks, schema-only dump",
            "audit",
            PROD_DB,
            "none",
            action="audit_role_verify",
        ),
        Step(
            "b1",
            6,
            "ROLLBACK (separate approval): revoke, drop role, remove the pgpass entry, residue check",
            "superuser",
            "cluster",
            "cluster-catalog",
            sql=audit_revoke_sql(model, PROD_DB) + f"\nDROP ROLE {AUDIT_ROLE};",
            expect="datacl back to {pqp=CTc/pqp}; no pg_shdepend / pg_auth_members rows",
        ),
    ]


PLANS["b1"] = plan_stage_b1


# ---- F2-2b-2: age file encryption, streamed backups (no plaintext on disk) -------------------------

AGE_DIR = Path.home() / ".config" / "pqp" / "age"
AGE_IDENTITY = AGE_DIR / "pqp-backup-2026.agekey"
AGE_RECIPIENTS = AGE_DIR / "recipients.txt"
CHUNK = 1 << 20
TOC_TYPES = (
    "TABLE DATA", "SEQUENCE SET", "SEQUENCE OWNED BY", "FK CONSTRAINT", "DEFAULT ACL", "SCHEMA",
    "EXTENSION", "COMMENT", "TABLE", "SEQUENCE", "INDEX", "CONSTRAINT", "TRIGGER", "FUNCTION",
    "VIEW", "ACL", "DEFAULT", "TYPE", "DOMAIN",
)  # fmt: skip


@dataclass(frozen=True)
class StreamResult:
    plaintext_sha256: str
    plaintext_bytes: int
    ciphertext_sha256: str | None = None
    consumer_output: str = ""


def age_bin(tool: str) -> str:
    found = shutil.which(tool)
    if found is None:
        raise F22Error(f"{tool} is not installed")
    return found


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def generate_age_key(identity: Path = AGE_IDENTITY, recipients: Path = AGE_RECIPIENTS) -> str:
    """Create the age identity (0600, directory 0700) and the recipients file; returns the
    PUBLIC key only. Never reads the private key into this process' output and refuses to
    overwrite an existing key."""
    if identity.exists() or recipients.exists():
        raise GuardError(f"{identity} or {recipients} already exists: refusing to overwrite a key")
    with private_umask():
        identity.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        identity.parent.chmod(0o700)
        res = subprocess.run(
            [age_bin("age-keygen"), "-o", str(identity)],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            raise F22Error(f"age-keygen failed (exit {res.returncode})")
        public = age_public_key(identity)
        recipients.write_text(public + "\n")
        identity.chmod(0o600)
        recipients.chmod(0o600)
    return public


def age_public_key(identity: Path) -> str:
    res = subprocess.run(
        [age_bin("age-keygen"), "-y", str(identity)], capture_output=True, text=True, check=False
    )
    key = res.stdout.strip()
    if res.returncode != 0 or not re.fullmatch(r"age1[0-9a-z]{58}", key):
        raise F22Error("cannot derive the public key from the identity file")
    return key


def age_key_problems(identity: Path = AGE_IDENTITY, recipients: Path = AGE_RECIPIENTS) -> list[str]:
    p: list[str] = []
    if not identity.exists() or not recipients.exists():
        return ["age identity or recipients file missing"]
    uid = os.getuid()
    for path, mode in ((identity.parent, 0o700), (identity, 0o600), (recipients, 0o600)):
        st = path.stat()
        if st.st_mode & 0o777 != mode:
            p.append(f"{path.name}: mode {oct(st.st_mode & 0o777)}, expected {oct(mode)}")
        if st.st_uid != uid:
            p.append(f"{path.name}: not owned by the current user")
    lines = [
        ln for ln in recipients.read_text().splitlines() if ln.strip() and not ln.startswith("#")
    ]
    if lines != [age_public_key(identity)]:
        p.append("recipients file does not hold exactly the identity's public key")
    return p


def _pump(src: Any, sinks: Sequence[Any]) -> tuple[str, int]:
    h, n = hashlib.sha256(), 0
    for chunk in iter(lambda: src.read(CHUNK), b""):
        h.update(chunk)
        n += len(chunk)
        for sink in sinks:
            sink.write(chunk)
    for sink in sinks:
        sink.close()
    return h.hexdigest(), n


def validate_dump_argv(argv: Sequence[str]) -> None:
    """A backup producer must write to STDOUT (custom format) so no plaintext file exists."""
    if any(
        a in ("-f", "--file") or a.startswith("--file=") or (a.startswith("-f") and len(a) > 2)
        for a in argv
    ):
        raise GuardError(
            "backup producers must write to stdout (no -f/--file): plaintext never touches disk"
        )
    if any("://" in a for a in argv):
        raise GuardError("no connection URL on the command line")
    if Path(argv[0]).name == "pg_dump" and not any(
        a in ("-Fc", "--format=custom", "--format=c") for a in argv
    ):
        raise GuardError("pg_dump must use the custom format")


def encrypt_stream(
    producer: Sequence[str], out: Path, recipients: Path, *, env: dict[str, str] | None = None
) -> StreamResult:
    """producer stdout -> (sha256) -> age -R recipients -> out. Writes `out.partial` and
    renames it only after both processes succeeded; a failed run leaves `out.partial` for
    inspection (never deleted automatically) and no final file."""
    import tempfile

    validate_dump_argv(producer)
    if out.exists() or out.with_suffix(out.suffix + ".partial").exists():
        raise GuardError(f"{out} (or its .partial) already exists")
    partial = out.with_suffix(out.suffix + ".partial")
    with private_umask(), tempfile.TemporaryFile() as perr, tempfile.TemporaryFile() as aerr:
        prod = subprocess.Popen(list(producer), stdout=subprocess.PIPE, stderr=perr, env=env)
        age = subprocess.Popen(
            [age_bin("age"), "-R", str(recipients), "-o", str(partial)],
            stdin=subprocess.PIPE,
            stderr=aerr,
        )
        assert prod.stdout is not None and age.stdin is not None
        digest, size = _pump(prod.stdout, [age.stdin])
        prc, arc = prod.wait(), age.wait()
        perr.seek(0)
        perr_text = perr.read().decode(errors="replace").strip()
    if prc != 0 or arc != 0 or perr_text or size == 0:
        raise F22Error(
            f"encryption stream failed: producer exit {prc}, age exit {arc}, bytes {size}, producer stderr: {perr_text[:200]}"
        )
    partial.rename(out)
    return StreamResult(digest, size, file_sha256(out))


def decrypt_stream(
    encrypted: Path, identity: Path, consumer: Sequence[str] | None = None
) -> StreamResult:
    """age -d -> (sha256) -> optional consumer (e.g. `pg_restore --list`, reading STDIN).
    Nothing is written to disk."""
    import tempfile

    with tempfile.TemporaryFile() as aerr, tempfile.TemporaryFile() as cout:
        age = subprocess.Popen(
            [age_bin("age"), "-d", "-i", str(identity), str(encrypted)],
            stdout=subprocess.PIPE,
            stderr=aerr,
        )
        cons = (
            subprocess.Popen(
                list(consumer), stdin=subprocess.PIPE, stdout=cout, stderr=subprocess.STDOUT
            )
            if consumer
            else None
        )
        assert age.stdout is not None
        digest, size = _pump(age.stdout, [cons.stdin] if cons and cons.stdin else [])
        arc = age.wait()
        crc = cons.wait() if cons else 0
        cout.seek(0)
        output = cout.read().decode(errors="replace")
    if arc != 0:
        raise F22Error(f"age decryption failed (exit {arc}): wrong key or damaged/tampered file")
    if crc != 0:
        raise F22Error(
            f"consumer {consumer[0] if consumer else ''} failed (exit {crc}): {output[:200]}"
        )
    return StreamResult(digest, size, None, output)


MAX_IN_MEMORY = 256 * 1024**2


def encrypt_bytes(data: bytes, out: Path, recipients: Path) -> StreamResult:
    """In-memory bytes -> age -R recipients -> out (via `out.partial`, renamed on success).
    The plaintext only ever exists in this process' memory."""
    import tempfile

    if out.exists() or out.with_suffix(out.suffix + ".partial").exists():
        raise GuardError(f"{out} (or its .partial) already exists")
    partial = out.with_suffix(out.suffix + ".partial")
    with private_umask(), tempfile.TemporaryFile() as aerr:
        age = subprocess.Popen(
            [age_bin("age"), "-R", str(recipients), "-o", str(partial)],
            stdin=subprocess.PIPE,
            stderr=aerr,
        )
        assert age.stdin is not None
        try:
            age.stdin.write(data)
        finally:
            age.stdin.close()
        rc = age.wait()
    if rc != 0:
        raise F22Error(f"age encryption failed (exit {rc})")
    partial.rename(out)
    return StreamResult(hashlib.sha256(data).hexdigest(), len(data), file_sha256(out))


def decrypt_bytes(
    encrypted: Path, identity: Path, *, max_bytes: int = MAX_IN_MEMORY
) -> tuple[bytes, StreamResult]:
    """age -d into memory (bounded); never written to disk."""
    import tempfile

    with tempfile.TemporaryFile() as aerr:
        age = subprocess.Popen(
            [age_bin("age"), "-d", "-i", str(identity), str(encrypted)],
            stdout=subprocess.PIPE,
            stderr=aerr,
        )
        assert age.stdout is not None
        data = age.stdout.read(max_bytes + 1)
        too_big = len(data) > max_bytes
        if too_big:
            age.kill()
        age.stdout.close()
        rc = age.wait()
    if too_big:
        raise F22Error(
            f"decrypted content exceeds {max_bytes} bytes: refusing to hold it in memory"
        )
    if rc != 0:
        raise F22Error(f"age decryption failed (exit {rc}): wrong key or damaged/tampered file")
    return data, StreamResult(hashlib.sha256(data).hexdigest(), len(data))


def encrypt_json(obj: Any, out: Path, recipients: Path) -> StreamResult:
    return encrypt_bytes(json.dumps(obj, sort_keys=True, default=str).encode(), out, recipients)


def decrypt_json(encrypted: Path, identity: Path) -> Any:
    data, _ = decrypt_bytes(encrypted, identity)
    return json.loads(data)


def toc_counts(listing: str) -> dict[str, int]:
    """Object counts per type from `pg_restore --list` output."""
    counts: dict[str, int] = {}
    for line in listing.splitlines():
        if not line or line.startswith(";"):
            continue
        m = re.match(r"^\d+;\s+\d+\s+\d+\s+(.*)$", line)
        if not m:
            continue
        rest = m.group(1)
        kind = next((t for t in TOC_TYPES if rest.startswith(t + " ")), rest.split(" ")[0])
        counts[kind] = counts.get(kind, 0) + 1
    return counts


def backup_argv(snapshot: str = "<SNAPSHOT_ID>") -> tuple[str, ...]:
    argv = ("pg_dump", "-h", "/tmp", "-U", AUDIT_ROLE, "-d", PROD_DB, f"--snapshot={snapshot}", "--format=custom",
            "--compress=6", "--lock-wait-timeout=10s", "--no-password")  # fmt: skip
    validate_dump_argv(argv)
    return argv


def globals_argv() -> tuple[str, ...]:
    argv = (
        "pg_dumpall",
        "-h",
        "/tmp",
        "-U",
        AUDIT_ROLE,
        "--globals-only",
        "--no-role-passwords",
        "--no-password",
    )
    validate_dump_argv(argv)
    return argv


def plan_stage_b2() -> list[Step]:
    run_dir = "data/backups/f22/<RUN>"
    return [
        Step(
            "b2",
            1,
            "preflight as the audit login: production idle, no mdata, disk gate, age present, key files 0700/0600 and matching",
            "audit",
            PROD_DB,
            "none",
            action="preflight",
        ),
        Step(
            "b2",
            2,
            f"create {run_dir} (umask 077, mode 0700)",
            "none",
            "files",
            "file",
            action="backup_dir",
        ),
        Step(
            "b2",
            3,
            "open consistent_snapshot(export=True): REPEATABLE READ, READ ONLY; pg_current_snapshot() + now() recorded; pg_export_snapshot(); stays open through steps 4 and 5",
            "audit",
            PROD_DB,
            "none",
            action="export_snapshot",
        ),
        Step(
            "b2",
            4,
            "pg_dump (stdout) | sha256 | age -R recipients -> pqp-0003.dump.age   (NO plaintext file)",
            "audit",
            PROD_DB,
            "file",
            argv=backup_argv(),
            expect="exit 0, empty stderr; plaintext sha256 + size recorded; .partial renamed only on success",
        ),
        Step(
            "b2",
            5,
            "inside the SAME open snapshot: capture_checks (facts, fingerprint + sequences, ACL/ownership, special checks) -> encrypt_json -> snapshot.json.age (no plaintext file); then close the snapshot (id and start time re-checked)",
            "audit",
            PROD_DB,
            "file",
            action="snapshot_fingerprint",
        ),
        Step(
            "b2",
            6,
            "pg_dumpall --globals-only --no-role-passwords (stdout) | age -> globals.sql.age",
            "audit",
            PROD_DB,
            "file",
            argv=globals_argv(),
        ),
        Step(
            "b2",
            7,
            "verify: age -d | sha256 must equal the recorded plaintext sha256 (all three files); age -d pqp-0003.dump.age | pg_restore --list (archive listing only, no database) -> TOC counts vs catalog counts",
            "none",
            "files",
            "none",
            action="verify_backup",
        ),
        Step(
            "b2",
            8,
            "backup-manifest.json (hashes, sizes, snapshot time, TOC counts, recipient public key) - no data values; modes 0700/0600; git check-ignore",
            "none",
            "files",
            "file",
            action="backup_manifest",
        ),
    ]


PLANS["b2"] = plan_stage_b2


# ---- F2-2b-3: REF / REHEARSAL restore and verification (not executed in this sub-phase) -------------


def restore_stream_argv(target: str) -> tuple[str, ...]:
    """pg_restore reading the decrypted archive from STDIN (no plaintext file); the owner pqp
    executes everything (--role) so the trusted extension keeps pqp as its owner."""
    argv = (
        "pg_restore",
        "-h",
        "/tmp",
        "-d",
        target,
        "--role=pqp",
        "--single-transaction",
        "--exit-on-error",
        "--no-password",
    )
    validate_restore_argv(argv)
    return argv


def restore_from_backup(
    encrypted: Path, identity: Path, target: str, expected_sha256: str
) -> StreamResult:
    """Two passes: (1) decrypt-and-hash only - abort before touching the database if the
    archive does not match the recorded hash; (2) decrypt straight into pg_restore."""
    check_target_name(target)
    first = decrypt_stream(encrypted, identity)
    if first.plaintext_sha256 != expected_sha256:
        raise GuardError("backup does not match the recorded SHA-256: nothing restored")
    second = decrypt_stream(
        encrypted, identity, [pg_bin("pg_restore"), *restore_stream_argv(target)[1:]]
    )
    if second.plaintext_sha256 != expected_sha256:
        raise F22Error(
            "archive changed between verification and restore: treat the target as failed"
        )
    return second


def new_run_state(cluster: Facts, prod_oid: int) -> RunState:
    if cluster.system_identifier != CLUSTER_ID or prod_oid != PROD_OID or not cluster.rolsuper:
        raise GuardError("run state can only be created by the superuser on the audited cluster")
    from datetime import UTC, datetime

    return RunState(
        run_id=str(uuid.uuid4()), created_at=datetime.now(UTC).isoformat(), cluster_id=CLUSTER_ID,
        data_directory=str(cluster.data_directory), port=cluster.port, prod_oid=prod_oid, superuser_login=cluster.login,
    )  # fmt: skip


def drop_db_sql(name: str) -> str:
    check_target_name(name)
    return f"DROP DATABASE {name};"  # never WITH (FORCE): other sessions make it fail instead


DROP_PRECHECK_SQL = "SELECT d.oid::bigint, pg_catalog.shobj_description(d.oid, 'pg_database'), (SELECT count(*) FROM pg_catalog.pg_stat_activity a WHERE a.datid = d.oid) FROM pg_catalog.pg_database d WHERE d.datname = %s"


def drop_problems(
    name: str, oid: int | None, comment: str | None, sessions: int, state: RunState
) -> list[str]:
    """Rollback of F2-2b-3: only a database THIS run created (name, OID and marker) and only
    when nobody is connected to it."""
    p: list[str] = []
    try:
        check_target_name(name)
    except GuardError as exc:
        return [str(exc)]
    role = next(r for r, n in TARGETS.items() if n == name)
    rec = state.databases.get(role)
    if rec is None or oid is None or oid != rec["oid"] or oid in (PROD_OID, state.prod_oid):
        p.append("OID is not the one recorded by this run")
    if comment != _db_comment(state.run_id, role):
        p.append("database marker does not belong to this run")
    if sessions:
        p.append(f"{sessions} session(s) connected: refusing (no FORCE)")
    return p


def compare_snapshots(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    """ACL / ownership snapshot or special checks: every category must be identical."""
    return [
        f"{k} differs"
        for k in sorted(set(expected) | set(actual))
        if expected.get(k) != actual.get(k)
    ]


def compare_schema_dumps(expected: str, actual: str, *, limit: int = 20) -> list[str]:
    import difflib

    if expected == actual:
        return []
    diff = list(
        difflib.unified_diff(
            expected.splitlines(), actual.splitlines(), "expected", "actual", lineterm="", n=0
        )
    )
    return diff[:limit] + (
        [f"... {len(diff) - limit} more diff lines"] if len(diff) > limit else []
    )


def restore_verification(
    expected: dict[str, Any],
    actual: dict[str, Any],
    *,
    allowed_sequence_deltas: dict[str, int] | None = None,
) -> list[str]:
    """Layers 4 and 5 for a restored database. `expected` comes from the backup snapshot,
    `actual` from the restored database; keys: schema, acl, fingerprint, special."""
    p = [f"schema: {line}" for line in compare_schema_dumps(expected["schema"], actual["schema"])]
    p += [f"acl: {d}" for d in compare_snapshots(expected["acl"], actual["acl"])]
    p += [
        f"data: {d}"
        for d in compare_fingerprints(
            expected["fingerprint"],
            actual["fingerprint"],
            allowed_sequence_deltas=allowed_sequence_deltas,
        )
    ]
    p += [f"special: {d}" for d in compare_snapshots(expected["special"], actual["special"])]
    p += [
        f"special vs audited baseline: {d}"
        for d in compare_snapshots(EXPECTED_SPECIAL, actual["special"])
    ]
    return p


def plan_stage_b3(run: str = "<RUN_UUID>") -> list[Step]:
    steps = [
        Step(
            "b3",
            1,
            "run state: cluster facts as superuser (connected to postgres, read-only); state file 0600 + SHA-256 sidecar",
            "superuser",
            "-",
            "file",
            action="init_run_state",
        ),
    ]
    n = 2
    for role, name in TARGETS.items():
        steps.append(
            Step(
                "b3",
                n,
                f"create {role} (marker, database ACL and TimeZone as production)",
                "superuser",
                "cluster",
                "cluster-catalog",
                sql=create_db_sql(name, run, role),
                expect=f"{name} exists; OID recorded",
            )
        )
        n += 1
    for role, name in TARGETS.items():
        steps.append(
            Step(
                "b3",
                n,
                f"restore {role}: (1) age -d | sha256 must equal the recorded hash; (2) age -d | pg_restore (stdin)",
                "superuser",
                name,
                "database",
                argv=restore_stream_argv(name),
                action="restore_from_backup",
                expect="exit 0; single transaction; no plaintext file",
            )
        )
        n += 1
    for role, name in TARGETS.items():
        steps.append(
            Step(
                "b3",
                n,
                f"verify {role}: schema dump (production side read by {AUDIT_ROLE}), ACL/ownership/extension owner, database ACL + TimeZone, fingerprint + sequences vs snapshot.json, MRNA / 171,116 baseline",
                "superuser",
                name,
                "none",
                action="restore_verification",
            )
        )
        n += 1
    steps.append(
        Step(
            "b3",
            n,
            "REF and REHEARSAL identical (fingerprint, schema, ACL)",
            "superuser",
            "-",
            "none",
            action="compare_ref_rehearsal",
        )
    )
    for role, name in TARGETS.items():
        n += 1
        steps.append(
            Step(
                "b3",
                n,
                f"ROLLBACK on failure (REQUIRES SEPARATE APPROVAL): drop {role} only if OID + marker match this run and no session is connected",
                "superuser",
                "cluster",
                "cluster-catalog",
                sql=drop_db_sql(name),
                expect="dropped; then restart from step 2",
            )
        )
    return steps


PLANS["b3"] = plan_stage_b3


# ---- identity checks -----------------------------------------------------------------------------


def check_target_name(name: str) -> None:
    """Check 1 (name part): only the two rehearsal databases can ever be written."""
    if name in FORBIDDEN_NAMES or name == PROD_DB:
        raise GuardError(f"{name!r} is a forbidden write target")
    if name not in TARGETS.values():
        raise GuardError(f"{name!r} is not on the write whitelist {sorted(TARGETS.values())}")
    if not name.endswith("_test"):
        raise GuardError(f"{name!r} does not end with _test")


@dataclass
class RunState:
    run_id: str
    created_at: str
    cluster_id: str
    data_directory: str
    port: str
    prod_oid: int
    superuser_login: str
    databases: dict[str, dict[str, Any]] = field(default_factory=dict)  # role -> {name, oid}
    backup: dict[str, Any] = field(default_factory=dict)

    @staticmethod
    def path(run_id: str) -> Path:
        uuid.UUID(run_id)  # must be a UUID
        return RUN_ROOT / run_id / "state.json"

    def save(self) -> None:
        p = self.path(self.run_id)
        with private_umask():
            p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            body = json.dumps(asdict(self), sort_keys=True, indent=1)
            p.write_text(body)
            p.with_suffix(".sha256").write_text(hashlib.sha256(body.encode()).hexdigest())

    @classmethod
    def load(cls, run_id: str) -> RunState:
        try:
            p = cls.path(run_id)
        except ValueError as exc:
            raise GuardError(f"check 7: {run_id!r} is not a run UUID") from exc
        if not p.exists():
            raise GuardError(f"check 7: no run state for {run_id!r}")
        body = p.read_text()
        side = p.with_suffix(".sha256")
        if (
            not side.exists()
            or side.read_text().strip() != hashlib.sha256(body.encode()).hexdigest()
        ):
            raise GuardError("check 7: run-state file was modified or its checksum is missing")
        return cls(**json.loads(body))


@dataclass(frozen=True)
class Facts:
    datname: str
    oid: int
    comment: str | None
    owner: str
    login: str
    acting: str
    rolsuper: bool
    port: str
    read_only: str
    system_identifier: str | None = None
    data_directory: str | None = None


FACTS_SQL = """
SELECT current_database() AS datname, d.oid::bigint AS oid,
       pg_catalog.shobj_description(d.oid, 'pg_database') AS comment,
       pg_catalog.pg_get_userbyid(d.datdba) AS owner,
       session_user::text AS login, current_user::text AS acting, r.rolsuper,
       pg_catalog.current_setting('port') AS port,
       pg_catalog.current_setting('transaction_read_only') AS read_only
FROM pg_catalog.pg_database d, pg_catalog.pg_roles r
WHERE d.datname = current_database() AND r.rolname = session_user
"""
CLUSTER_SQL = """
SELECT (SELECT system_identifier::text FROM pg_catalog.pg_control_system()) AS system_identifier,
       pg_catalog.current_setting('data_directory') AS data_directory,
       (SELECT oid::bigint FROM pg_catalog.pg_database WHERE datname = 'pqp') AS prod_oid
"""


def write_target_problems(facts: Facts, state: RunState, role: str, login: Login) -> list[str]:
    """The seven checks for a step that writes `role`'s database (check 7 is RunState.load)."""
    p: list[str] = []
    expected = state.databases.get(role)
    try:
        check_target_name(facts.datname)
    except GuardError as exc:
        p.append(f"check 1: {exc}")
    if expected is None or facts.datname != expected["name"] or facts.datname != TARGETS.get(role):
        p.append(f"check 1: connected to {facts.datname!r}, step targets {role!r}")
    if expected is None or facts.oid != expected["oid"] or facts.oid in (PROD_OID, state.prod_oid):
        p.append(f"check 2: OID {facts.oid} is not the OID recorded for {role}")
    if (facts.system_identifier, facts.data_directory, facts.port) != (
        state.cluster_id,
        state.data_directory,
        state.port,
    ) or state.cluster_id != CLUSTER_ID:
        p.append("check 3: cluster identity (system identifier / data directory / port) differs")
    if facts.comment != _db_comment(state.run_id, role):
        p.append("check 4: database marker does not carry this run's UUID and role")
    if facts.owner != DB_OWNER:
        p.append(f"check 5: database owner is {facts.owner!r}, expected {DB_OWNER!r}")
    if facts.acting != facts.login:
        p.append("check 6: SET ROLE in effect (current_user != session_user)")
    if login == "superuser" and (not facts.rolsuper or facts.login != state.superuser_login):
        p.append(f"check 6: step needs the superuser login, got {facts.login!r}")
    if login == "owner" and (facts.rolsuper or facts.login != DB_OWNER):
        p.append(f"check 6: step needs the owner login {DB_OWNER!r}, got {facts.login!r}")
    return p


def prod_read_problems(facts: Facts, mode: str) -> list[str]:
    p: list[str] = []
    if facts.datname != PROD_DB or facts.oid != PROD_OID:
        p.append(f"not the audited production database ({facts.datname!r}, OID {facts.oid})")
    if facts.system_identifier is not None and facts.system_identifier != CLUSTER_ID:
        p.append("cluster identifier differs from the audited cluster")
    if mode == "superuser-readonly" and facts.read_only != "on":
        p.append("superuser-readonly mode but the transaction is not read-only")
    if mode == "audit-role" and (facts.login != "pqp_audit_ro" or facts.rolsuper):
        p.append(f"audit-role mode but login is {facts.login!r}")
    if facts.acting != facts.login:
        p.append("SET ROLE in effect")
    return p


# ---- connections (credentials from .env, never printed) -------------------------------------------


def _settings_url(name: str) -> Any:
    from sqlalchemy import make_url

    from pqp.core.config import get_settings

    value = getattr(get_settings(), name)
    if value is None:
        raise F22Error(f"{name.upper()} is not configured")
    return make_url(value.get_secret_value())


def socket_dir(u: Any) -> str:
    """Local socket directory of a URL: `?host=/tmp` (query) or a host starting with '/'."""
    q = u.query.get("host")
    host = q[0] if isinstance(q, tuple) else q
    for candidate in (host, u.host):
        if isinstance(candidate, str) and candidate.startswith("/"):
            return candidate
    raise GuardError("superuser login must be the passwordless local socket (no socket directory)")


def conninfo(login: Login, dbname: str, *, prod_access: str | None = None) -> dict[str, Any]:
    """psycopg keyword arguments for a login kind. Never logged."""
    if login == "superuser" or (login == "prod-read" and prod_access == "superuser-readonly"):
        u = _settings_url("test_superuser_url")
        if u.password:
            raise GuardError("superuser login must be the passwordless local socket")
        kw: dict[str, Any] = {"host": socket_dir(u), "user": u.username, "dbname": dbname}
        if login == "prod-read":
            kw["options"] = "-c default_transaction_read_only=on"
        return kw
    if login == "owner":
        u = _settings_url("test_database_url")
        if u.username != DB_OWNER or u.host not in ("localhost", "127.0.0.1"):
            raise GuardError("owner login must be pqp on localhost")
        return {
            "host": u.host,
            "port": u.port or 5432,
            "user": u.username,
            "password": u.password,
            "dbname": dbname,
        }
    if login == "prod-read" and prod_access == "audit-role":
        return {
            "host": "/tmp",
            "user": "pqp_audit_ro",
            "dbname": dbname,
            "options": "-c default_transaction_read_only=on",
        }
    raise GuardError(
        "production access needs --prod-access audit-role|superuser-readonly (decision P0-1)"
    )


def connect(
    login: Login, dbname: str, *, prod_access: str | None = None, autocommit: bool = False
) -> Any:
    import psycopg

    conn = psycopg.connect(
        **conninfo(login, dbname, prod_access=prod_access), autocommit=autocommit
    )
    for s in SESSION_SETTINGS:
        conn.execute(s)
    if not autocommit:
        conn.commit()
    return conn


def read_facts(conn: Any, *, cluster: bool, end_transaction: bool = True) -> Facts:
    row = conn.execute(FACTS_SQL).fetchone()
    names = (
        "datname",
        "oid",
        "comment",
        "owner",
        "login",
        "acting",
        "rolsuper",
        "port",
        "read_only",
    )
    data = dict(zip(names, row, strict=True))
    if cluster:
        c = conn.execute(CLUSTER_SQL).fetchone()
        data["system_identifier"], data["data_directory"] = c[0], c[1]
    if end_transaction:
        conn.rollback()
    return Facts(**data)


# ---- data fingerprint ---------------------------------------------------------------------------

SCALAR_RULES: dict[str, str] = {
    "bool": "CASE WHEN {x} THEN 't' ELSE 'f' END",
    "int2": "{x}::text",
    "int4": "{x}::text",
    "int8": "{x}::text",
    "oid": "{x}::text",
    "numeric": "{x}::text",  # exact, keeps the scale (10.500000 <> 10.5); NaN / +-Infinity as text
    "float4": "encode(float8send({x}::float8), 'hex')",  # bit-exact, distinguishes -0
    "float8": "encode(float8send({x}), 'hex')",
    "text": "{x}::text",
    "varchar": "{x}::text",
    "bpchar": "{x}::text",
    "name": "{x}::text",
    "date": "CASE WHEN isfinite({x}) THEN to_char({x}, 'YYYY-MM-DD') ELSE {x}::text END",
    "timestamptz": "CASE WHEN isfinite({x}) THEN to_char({x} AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') ELSE {x}::text END",
    "timestamp": "CASE WHEN isfinite({x}) THEN to_char({x}, 'YYYY-MM-DD\"T\"HH24:MI:SS.US') ELSE {x}::text END",
    "time": "{x}::text",
    "timetz": "{x}::text",
    "interval": "{x}::text",  # IntervalStyle iso_8601 pinned
    "jsonb": "{x}::text",  # canonical jsonb text: keys de-duplicated and ordered
    "json": "{x}::text",  # verbatim; whitespace is significant
    "uuid": "{x}::text",
    "bytea": "encode({x}, 'hex')",
    "inet": "{x}::text",
    "cidr": "{x}::text",
    "macaddr": "{x}::text",
    "enum": "{x}::text",  # the label
}


class UnsupportedType(F22Error):
    pass


def field_expr(x: str, typname: str, elem: str | None = None) -> str:
    """Length-prefixed canonical encoding: NULL -> 'N', value -> 'V<bytes>:<text>'."""
    if elem is not None:  # array: dimensions + element-wise encoding with the same rules
        inner = field_expr("e", elem)
        value = (
            f"'D' || coalesce(array_dims({x}), '') || '[' || coalesce((SELECT string_agg({inner}, ',' ORDER BY o) "
            f"FROM unnest({x}) WITH ORDINALITY AS u(e, o)), '') || ']'"
        )
    elif typname in SCALAR_RULES:
        value = SCALAR_RULES[typname].format(x=x)
    else:
        raise UnsupportedType(f"no canonical rule for type {typname!r}: refusing to guess")
    return f"(CASE WHEN {x} IS NULL THEN 'N' ELSE 'V' || octet_length(convert_to({value}, 'UTF8')) || ':' || {value} END)"


COLUMNS_SQL = """
SELECT a.attname, CASE WHEN t.typtype = 'e' THEN 'enum' ELSE t.typname END, et.typname AS elem, bt.typname AS base, format_type(a.atttypid, a.atttypmod) AS fmt
FROM pg_catalog.pg_attribute a
JOIN pg_catalog.pg_type t ON t.oid = a.atttypid
LEFT JOIN pg_catalog.pg_type et ON et.oid = t.typelem AND t.typcategory = 'A'
LEFT JOIN pg_catalog.pg_type bt ON bt.oid = t.typbasetype AND t.typtype = 'd'
WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum
"""
PK_SQL = """
SELECT a.attname FROM pg_catalog.pg_index i
JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord) ON true
JOIN pg_catalog.pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
WHERE i.indrelid = %s::regclass AND i.indisprimary ORDER BY k.ord
"""
TABLES_SQL = """
SELECT n.nspname || '.' || c.relname, c.relkind::text, c.relispartition
FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = ANY(%s) AND c.relkind IN ('r', 'p') ORDER BY 1
"""


def _quote(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def table_fingerprint_sql(
    table: str, columns: Sequence[tuple[str, str, str | None, str | None]], pk: Sequence[str]
) -> str:
    if not pk:
        raise F22Error(f"{table} has no primary key: refusing (no deterministic order)")
    by_name = {c[0]: c for c in columns}

    def enc(col: str) -> str:
        name, typ, elem, base = by_name[col]
        return field_expr(_quote(name), base or typ, elem)

    row = " || ".join(enc(c[0]) for c in columns)
    key = " || ".join(enc(c) for c in pk)
    schema, rel = table.split(".")
    src = f"{_quote(schema)}.{_quote(rel)}"
    return f"""
WITH r AS (SELECT convert_to({key}, 'UTF8') AS k, encode(sha256(convert_to({row}, 'UTF8')), 'hex') AS h FROM {src}),
o AS (SELECT k, h, row_number() OVER (ORDER BY k) AS rn FROM r),
c AS (SELECT (rn - 1) / {CHUNK_ROWS} AS chunk, string_agg(h, '' ORDER BY rn) AS hs FROM o GROUP BY 1)
SELECT (SELECT count(*) FROM r) AS rows, (SELECT count(DISTINCT k) FROM r) AS keys,
       (SELECT encode(k, 'hex') FROM o ORDER BY rn LIMIT 1) AS min_key, (SELECT encode(k, 'hex') FROM o ORDER BY rn DESC LIMIT 1) AS max_key,
       encode(sha256(convert_to(coalesce(string_agg(encode(sha256(convert_to(hs, 'UTF8')), 'hex'), '' ORDER BY chunk), ''), 'UTF8')), 'hex') AS digest
FROM c"""


def fingerprint(
    conn: Any, schemas: Sequence[str] = DATA_SCHEMAS, *, end_transaction: bool = True
) -> dict[str, Any]:
    """Deterministic, order-independent fingerprint of every table + sequences (read-only).
    `end_transaction=False` leaves the caller's transaction (and its snapshot) open."""
    tables: dict[str, Any] = {}
    parents: dict[str, list[str]] = {}
    rows = conn.execute(TABLES_SQL, (list(schemas),)).fetchall()
    for name, kind, is_partition in rows:
        if kind == "p":
            parents[name] = []
            continue
        cols = conn.execute(COLUMNS_SQL, (name,)).fetchall()
        spec = [(c[0], c[1], c[2], c[3]) for c in cols]
        signature = hashlib.sha256(",".join(f"{c[0]}:{c[4]}" for c in cols).encode()).hexdigest()
        pk = [r[0] for r in conn.execute(PK_SQL, (name,)).fetchall()]
        n, keys, kmin, kmax, digest = conn.execute(table_fingerprint_sql(name, spec, pk)).fetchone()
        if n != keys:
            raise F22Error(f"{name}: primary key not unique ({n} rows, {keys} keys)")
        tables[name] = {
            "rows": n,
            "columns": signature,
            "min_key": kmin,
            "max_key": kmax,
            "digest": digest,
            "partition": bool(is_partition),
        }
    for parent in parents:
        children = conn.execute(
            "SELECT c.oid::regclass::text FROM pg_catalog.pg_inherits i JOIN pg_catalog.pg_class c ON c.oid = i.inhrelid "
            "WHERE i.inhparent = %s::regclass ORDER BY 1",
            (parent,),
        ).fetchall()
        lines = [f"{c[0]}|{tables[c[0]]['rows']}|{tables[c[0]]['digest']}" for c in children]
        tables[parent] = {
            "rows": sum(tables[c[0]]["rows"] for c in children),
            "digest": hashlib.sha256("\n".join(lines).encode()).hexdigest(),
            "partitioned": True,
        }
    seqs = {}
    for schema, name, dtype, start, minv, maxv, inc, cycle, cache in conn.execute(
        "SELECT schemaname, sequencename, data_type::text, start_value, min_value, max_value, increment_by, cycle, cache_size "
        "FROM pg_catalog.pg_sequences WHERE schemaname = ANY(%s) ORDER BY 1, 2",
        (list(schemas),),
    ).fetchall():
        last, called = conn.execute(
            f"SELECT last_value, is_called FROM {_quote(schema)}.{_quote(name)}"
        ).fetchone()
        seqs[f"{schema}.{name}"] = {
            "definition": [dtype, start, minv, maxv, inc, cycle, cache],
            "last_value": last,
            "is_called": called,
        }
    total = hashlib.sha256(
        "\n".join(
            f"{t}|{v['rows']}|{v.get('columns', '')}|{v['digest']}"
            for t, v in sorted(tables.items())
        ).encode()
    ).hexdigest()
    if end_transaction:
        conn.rollback()
    return {"tables": tables, "sequences": seqs, "database_digest": total}


def compare_fingerprints(
    a: dict[str, Any],
    b: dict[str, Any],
    *,
    allowed_sequence_deltas: dict[str, int] | None = None,
    ignore_tables: Iterable[str] = (),
) -> list[str]:
    allowed = allowed_sequence_deltas or {}
    skip = set(ignore_tables)
    diffs = []
    for t in sorted((set(a["tables"]) | set(b["tables"])) - skip):
        if a["tables"].get(t) != b["tables"].get(t):
            diffs.append(f"table {t} differs")
    for s in sorted(set(a["sequences"]) | set(b["sequences"])):
        x, y = a["sequences"].get(s), b["sequences"].get(s)
        if x == y:
            continue
        if (
            s in allowed
            and x
            and y
            and x["definition"] == y["definition"]
            and (y["last_value"] or 0) - (x["last_value"] or 0) == allowed[s]
        ):
            continue
        diffs.append(f"sequence {s} differs")
    return diffs


@contextmanager
def consistent_snapshot(conn: Any, *, export: bool = False) -> Iterator[dict[str, Any]]:
    """One REPEATABLE READ, READ ONLY transaction = one snapshot for every check inside.

    Yields {"snapshot": pg_current_snapshot(), "xact_start": now(), "exported": id or None}.
    On exit the snapshot id and transaction start time are read again and must be unchanged
    (a check that ended the transaction early is detected). The transaction is always rolled
    back (read-only: nothing to keep) and the connection's isolation / read-only settings are
    restored, also when the body raises."""
    import psycopg

    if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
        raise F22Error("a consistent snapshot must start outside any transaction")
    previous = (conn.isolation_level, conn.read_only)
    conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    conn.read_only = True
    try:
        snap, start = conn.execute(
            "SELECT pg_catalog.pg_current_snapshot()::text, pg_catalog.now()"
        ).fetchone()
        info: dict[str, Any] = {"snapshot": snap, "xact_start": start, "exported": None}
        if export:
            info["exported"] = conn.execute("SELECT pg_catalog.pg_export_snapshot()").fetchone()[0]
        yield info
        again = conn.execute(
            "SELECT pg_catalog.pg_current_snapshot()::text, pg_catalog.now()"
        ).fetchone()
        if (again[0], again[1]) != (snap, start):
            raise F22Error(
                "the snapshot changed inside a consistent capture (a check ended the transaction early)"
            )
    finally:
        conn.rollback()
        conn.isolation_level, conn.read_only = previous


def capture_checks(conn: Any, info: dict[str, Any], *, cluster: bool = False) -> dict[str, Any]:
    """All checks inside an OPEN consistent_snapshot (no transaction handling here): used by
    b2 while pg_dump --snapshot=<info['exported']> reads the same snapshot."""
    return {
        "snapshot": {
            "id": info["snapshot"],
            "xact_start": str(info["xact_start"]),
            "exported": info["exported"],
        },
        "facts": asdict(read_facts(conn, cluster=cluster, end_transaction=False)),
        "fingerprint": fingerprint(conn, end_transaction=False),
        "acl": acl_snapshot(conn, end_transaction=False),
        "special": special_checks(conn, end_transaction=False),
    }


def consistent_capture(conn: Any, *, cluster: bool = False) -> dict[str, Any]:
    """Facts, fingerprint, ACL/ownership snapshot and special checks in ONE snapshot."""
    with consistent_snapshot(conn) as info:
        return capture_checks(conn, info, cluster=cluster)


# ---- ACL / ownership snapshot and schema dump ----------------------------------------------------

ACL_SNAPSHOT_SQL: dict[str, str] = {
    "database": "SELECT pg_get_userbyid(datdba), pg_encoding_to_char(encoding), datcollate, datctype, datlocprovider::text, datacl::text FROM pg_database WHERE datname = current_database()",
    "database_settings": "SELECT coalesce(r.rolname, '*'), s.setconfig::text FROM pg_db_role_setting s LEFT JOIN pg_roles r ON r.oid = s.setrole WHERE s.setdatabase = (SELECT oid FROM pg_database WHERE datname = current_database()) ORDER BY 1",
    "schemas": "SELECT nspname, pg_get_userbyid(nspowner), coalesce(nspacl::text, '') FROM pg_namespace WHERE nspname = ANY(%(s)s) ORDER BY 1",
    "relations": "SELECT n.nspname || '.' || c.relname, c.relkind::text, pg_get_userbyid(c.relowner), coalesce(c.relacl::text, '') FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = ANY(%(s)s) ORDER BY 1",
    "functions": "SELECT p.oid::regprocedure::text, pg_get_userbyid(p.proowner), coalesce(p.proacl::text, ''), p.prosecdef, coalesce(p.proconfig::text, '') FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = ANY(%(s)s) AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e') ORDER BY 1",
    "extensions": "SELECT e.extname, pg_get_userbyid(e.extowner), e.extversion, e.extnamespace::regnamespace::text, (SELECT string_agg(o || ':' || n, ',' ORDER BY o) FROM (SELECT pg_get_userbyid(p.proowner) o, count(*) n FROM pg_depend d JOIN pg_proc p ON p.oid = d.objid AND d.classid = 'pg_proc'::regclass WHERE d.refobjid = e.oid AND d.deptype = 'e' GROUP BY 1) m) FROM pg_extension e ORDER BY 1",
    "default_acl": "SELECT pg_get_userbyid(defaclrole), coalesce(defaclnamespace::regnamespace::text, '*'), defaclobjtype::text, defaclacl::text FROM pg_default_acl ORDER BY 1, 2, 3",
}


def acl_snapshot(conn: Any, *, end_transaction: bool = True) -> dict[str, list[list[str]]]:
    out = {}
    for name, sql in ACL_SNAPSHOT_SQL.items():
        rows = conn.execute(sql, {"s": list(DATA_SCHEMAS)}).fetchall()
        out[name] = [[str(v) for v in r] for r in rows]
    if end_transaction:
        conn.rollback()
    return out


_DUMP_NOISE = re.compile(r"^(--.*|\\restrict .*|\\unrestrict .*|)$")


def normalize_schema_dump(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not _DUMP_NOISE.match(line))


def schema_dump(dbname: str) -> str:
    """Read-only `pg_dump --schema-only` over the superuser socket, normalized."""
    u = _settings_url("test_superuser_url")
    env = {**os.environ, "PGOPTIONS": "-c default_transaction_read_only=on"}
    res = subprocess.run(
        [
            pg_bin("pg_dump"),
            "-h",
            socket_dir(u),
            "-U",
            str(u.username),
            "-d",
            dbname,
            "--schema-only",
            "--no-comments",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if res.returncode != 0 or res.stderr.strip():
        raise F22Error(f"pg_dump --schema-only failed for {dbname}: {res.stderr.strip()[:300]}")
    return normalize_schema_dump(res.stdout)


def pg_bin(tool: str) -> str:
    found = shutil.which(tool)
    for candidate in ("/opt/homebrew/opt/postgresql@16/bin", "/usr/local/opt/postgresql@16/bin"):
        if Path(candidate, tool).exists():
            return str(Path(candidate, tool))
    if found is None:
        raise F22Error(f"{tool} not found")
    return found


# ---- special checks (MRNA, adjusted rows) ------------------------------------------------------------

SPECIAL_SQL: dict[str, str] = {
    "mrna_non_valid": "SELECT b.interval, b.adjustment, b.quality_status, count(*) FROM md.bars b JOIN ref.instruments i USING (instrument_id) WHERE i.canonical_symbol = 'MRNA' AND b.quality_status <> 'VALID' GROUP BY 1, 2, 3 ORDER BY 1, 2, 3",
    "mrna_key_bars": "SELECT b.interval, b.adjustment, to_char(b.bar_start_ts AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI'), b.quality_status FROM md.bars b JOIN ref.instruments i USING (instrument_id) WHERE i.canonical_symbol = 'MRNA' AND b.adjustment = 'SPLIT' AND (b.interval, (b.bar_start_ts AT TIME ZONE 'America/New_York')::date) IN (('1d', DATE '2026-08-19'), ('1w', DATE '2026-08-17'), ('1mo', DATE '2026-08-03')) ORDER BY 1",
    "adjusted": "SELECT interval, quality_status, count(*), count(DISTINCT instrument_id) FROM md.bars WHERE adjustment = 'SPLIT_DIVIDEND' GROUP BY 1, 2 ORDER BY 1, 2",
}
EXPECTED_SPECIAL: dict[str, list[list[str]]] = {
    "mrna_non_valid": [
        ["15m", "SPLIT", "SUSPECT", "1"],
        ["1d", "SPLIT", "SUSPECT", "1"],
        ["1d", "SPLIT_DIVIDEND", "UNCHECKED", "1990"],
        ["1h", "SPLIT", "SUSPECT", "21"],
        ["1m", "SPLIT", "SUSPECT", "13"],
        ["1mo", "SPLIT", "SUSPECT", "11"],
        ["1mo", "SPLIT_DIVIDEND", "UNCHECKED", "96"],
        ["1w", "SPLIT", "SUSPECT", "4"],
        ["1w", "SPLIT_DIVIDEND", "UNCHECKED", "414"],
        ["5m", "SPLIT", "SUSPECT", "3"],
    ],
    "mrna_key_bars": [
        ["1d", "SPLIT", "2026-08-19 13:30", "SUSPECT"],
        ["1mo", "SPLIT", "2026-08-03 13:30", "SUSPECT"],
        ["1w", "SPLIT", "2026-08-17 13:30", "SUSPECT"],
    ],
    "adjusted": [
        ["1d", "UNCHECKED", "136419", "18"],
        ["1mo", "UNCHECKED", "6412", "18"],
        ["1w", "UNCHECKED", "28285", "18"],
    ],
}


def special_checks(conn: Any, *, end_transaction: bool = True) -> dict[str, list[list[str]]]:
    out = {
        k: [[str(v) for v in r] for r in conn.execute(sql).fetchall()]
        for k, sql in SPECIAL_SQL.items()
    }
    if end_transaction:
        conn.rollback()
    return out


# ---- misc helpers ------------------------------------------------------------------------------------


@contextmanager
def private_umask() -> Iterator[None]:
    old = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(old)


def free_space_ok(path: Path, need_bytes: int) -> tuple[bool, int]:
    free = shutil.disk_usage(path).free
    return free >= max(MIN_FREE_BYTES, SPACE_FACTOR * need_bytes), free


def load_generator() -> Any:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "gen0004", ROOT / "scripts" / "gen_migration_0004.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def find_step(stage: str, number: int) -> Step:
    for s in PLANS[stage]():
        if s.number == number:
            return s
    raise F22Error(f"no step {stage}{number}")


def executable_text(step: Step) -> str:
    """SQL / argv as executed, without full-line SQL comments (prose in comments, such as
    "never DROP OWNED", must not block a step; code is always scanned)."""
    sql = "\n".join(ln for ln in (step.sql or "").splitlines() if not ln.lstrip().startswith("--"))
    return sql + " " + " ".join(step.argv or ())


def guarded_execute(
    step: Step, state: RunState, facts_of: Callable[[Step], Facts], run: Callable[[Step], None]
) -> None:
    """Run ONE planned step: every applicable check first, then the step; stop on any problem."""
    text = executable_text(step)
    if re.search(r"pg_(try_)?advisory", text):
        raise GuardError("advisory-lock functions are never used by this tool")
    if re.search(r"\bDROP\s+OWNED\b", text, re.I):
        raise GuardError("DROP OWNED is never used by this tool")
    production = "|".join(sorted(re.escape(r) for r in PRODUCTION_ROLES - {DB_OWNER}))
    if (
        re.search(rf"\b({production})\b", text)
        or re.search(r"\bDATABASE\s+pqp\b(?!_)", text)
        or re.search(r"\bROLE\s+pqp\b(?!_)", text, re.I)
    ):
        raise GuardError("step text references a production role or the production database")
    if step.mutates == "file" and step.login == "none":
        raise GuardError("local file actions run only through their dedicated, approved action")
    if step.argv and step.argv[0].endswith("pg_restore"):
        validate_restore_argv(step.argv)
    facts = facts_of(step)
    if facts is None:
        raise GuardError("identity facts unavailable: refusing")
    if step.target in TARGETS.values() or step.mutates == "database":
        role = next((r for r, n in TARGETS.items() if n == step.target), None)
        if role is None:
            raise GuardError(f"{step.target!r} is not a whitelisted write target")
        problems = write_target_problems(facts, state, role, step.login)
        if problems:
            raise GuardError("; ".join(problems))
    if step.mutates == "cluster-catalog":
        if (
            facts.system_identifier != state.cluster_id
            or state.cluster_id != CLUSTER_ID
            or not facts.rolsuper
        ):
            raise GuardError("cluster-catalog step needs the superuser on the audited cluster")
        for name in re.findall(r"DATABASE\s+(\w+)", step.sql or ""):
            check_target_name(name)
    if step.login == "prod-read" and step.mutates not in ("none", "file"):
        raise GuardError("a production step can never modify a database")
    if step.mutates == "prod-acl":
        raise GuardError(
            "production ACL steps (F2-2b-1) are not enabled: they need their own approved execution path"
        )
    run(step)


# ---- CLI ------------------------------------------------------------------------------------------------


def _print_json(obj: Any) -> None:
    print(json.dumps(obj, indent=1, sort_keys=True, default=str))


def cmd_plan(args: argparse.Namespace) -> int:
    for s in PLANS[args.stage]():
        print(s.render())
        print()
    print(f"DRY RUN: {len(PLANS[args.stage]())} steps listed; no database connection was opened.")
    return 0


def _read_conn(db: str, prod_access: str | None) -> Any:
    if db == PROD_DB:
        if prod_access is None:
            raise GuardError(
                "reading production needs --prod-access audit-role|superuser-readonly (decision P0-1)"
            )
        conn = connect("prod-read", db, prod_access=prod_access)
        problems = prod_read_problems(
            read_facts(conn, cluster=prod_access == "superuser-readonly"), prod_access
        )
        if problems:
            conn.close()
            raise GuardError("; ".join(problems))
        return conn
    if db in FORBIDDEN_NAMES - {"pqp_test"}:
        raise GuardError(f"{db!r} is not readable by this tool")
    conn = connect("superuser", db)
    conn.execute("SET default_transaction_read_only = on")
    conn.commit()
    return conn


def cmd_read(args: argparse.Namespace) -> int:
    conn = _read_conn(args.db, args.prod_access)
    try:
        if args.what == "inspect":
            _print_json(asdict(read_facts(conn, cluster=True)))
        elif args.what == "fingerprint":
            _print_json(fingerprint(conn))
        elif args.what == "acl-snapshot":
            _print_json(acl_snapshot(conn))
        elif args.what == "special-checks":
            _print_json(special_checks(conn))
    finally:
        conn.close()
    return 0


def cmd_execute(args: argparse.Namespace) -> int:
    step = find_step(args.stage, args.step)
    print(step.render())
    if not args.execute:
        print(
            "\nDRY RUN (no database connection). Execution is enabled per sub-phase after approval."
        )
        return 0
    RunState.load(args.run or "")  # check 7 before anything else
    raise F22Error(
        f"step {args.stage}{args.step}: executing rehearsal steps is not enabled in Phase 3B-F2-2a; "
        "it is wired in the sub-phase the user approves (F2-2b onwards)"
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="f22", description=__doc__.split("\n")[0] if __doc__ else "")
    sub = p.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("plan", help="dry run: list every step of a sub-phase (no DB connection)")
    pl.add_argument("--stage", choices=sorted(PLANS), required=True)
    pl.set_defaults(fn=cmd_plan)
    for what in ("inspect", "fingerprint", "acl-snapshot", "special-checks"):
        r = sub.add_parser(what, help=f"read-only {what} of one database")
        r.add_argument("--db", required=True)
        r.add_argument("--prod-access", choices=("audit-role", "superuser-readonly"))
        r.set_defaults(fn=cmd_read, what=what)
    ex = sub.add_parser("execute", help="show (or, with --execute, run) ONE planned step")
    ex.add_argument("--stage", choices=sorted(PLANS), required=True)
    ex.add_argument("--step", type=int, required=True)
    ex.add_argument("--run")
    ex.add_argument("--execute", action="store_true")
    ex.set_defaults(fn=cmd_execute)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if any("://" in a for a in (argv or sys.argv[1:])):
        print("refusing: no connection URL on the command line", file=sys.stderr)
        return 2
    try:
        return int(args.fn(args))
    except GuardError as exc:
        print(f"GUARD: {exc}", file=sys.stderr)
        return 2
    except F22Error as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
