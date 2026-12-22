"""Application database tables (WP10-3): persistent authentication (`auth`) and owner-scoped
research records (`app`).

These tables live in a SEPARATE metadata (not `pqp.storage.models.Base`): they belong to the
local application database, not to the market-data schemas, and their migration is the
PROPOSAL docs/migrations/app_0001/ (an independent Alembic branch `app`, no dependency on the
0004 / 0005 proposals). Nothing here is created in the production database `pqp`.
"""

from __future__ import annotations

from typing import Final

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    MetaData,
    String,
    Table,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from pqp.storage.models.base import NAMING_CONVENTION

APP_REVISION: Final = "app_0001"
APP_SCHEMAS: Final = ("auth", "app")
PENDING: Final = {"pending_revision": APP_REVISION}

app_metadata = MetaData(naming_convention=NAMING_CONVENTION)

TS = DateTime(timezone=True)

users = Table(
    "users",
    app_metadata,
    Column("user_id", String(64), primary_key=True),
    Column("username", String(128), nullable=False),
    Column("username_canonical", String(128), nullable=False, unique=True),
    Column("password_hash", Text, nullable=False),
    Column("permissions", ARRAY(String(32)), nullable=False),
    Column("created_at", TS, nullable=False),
    Column("disabled", Boolean, nullable=False, server_default=text("false")),
    schema="auth",
    info=PENDING,
)

session_families = Table(
    "session_families",
    app_metadata,
    Column("family_id", String(64), primary_key=True),
    Column("user_id", String(64), ForeignKey("auth.users.user_id"), nullable=False),
    Column("created_at", TS, nullable=False),
    Column("revoked_at", TS),
    Column("revoke_reason", String(64)),
    schema="auth",
    info=PENDING,
)

tokens = Table(
    "tokens",
    app_metadata,
    Column("digest", String(64), primary_key=True),  # SHA-256 hex - never the token itself
    Column("kind", String(16), nullable=False),
    Column("family_id", String(64), ForeignKey("auth.session_families.family_id"), nullable=False),
    Column("user_id", String(64), ForeignKey("auth.users.user_id"), nullable=False),
    Column("issued_at", TS, nullable=False),
    Column("expires_at", TS, nullable=False),
    Column("used_at", TS),
    CheckConstraint("kind IN ('ACCESS', 'REFRESH')", name="kind"),
    CheckConstraint("char_length(digest) = 64", name="digest_len"),
    Index(None, "family_id"),
    schema="auth",
    info=PENDING,
)

events = Table(
    "events",
    app_metadata,
    Column("event_id", BigInteger, primary_key=True, autoincrement=True),
    Column("ts", TS, nullable=False),
    Column("kind", String(64), nullable=False),
    Column("username", String(128)),
    Column("user_id", String(64)),
    Column("client", String(128)),
    Column("family_id", String(64)),
    Column("token_hint", String(16)),
    Column("detail", Text, nullable=False, server_default=text("''")),
    Index(None, "ts"),
    schema="auth",
    info=PENDING,
)

reports = Table(
    "reports",
    app_metadata,
    Column("id", String(64), primary_key=True),
    Column("owner_id", String(64), ForeignKey("auth.users.user_id"), nullable=False),
    Column("kind", String(32), nullable=False),
    Column("subject", String(256), nullable=False),
    Column("created_at", TS, nullable=False),
    Column("status", String(32), nullable=False),
    Column("trust", String(16), nullable=False),
    Column("fingerprint", String(64), nullable=False),
    Column("flags", ARRAY(String(128)), nullable=False),
    Column("content", JSONB, nullable=False),
    Index(None, "owner_id", "created_at"),
    schema="app",
    info=PENDING,
)

jobs = Table(
    "jobs",
    app_metadata,
    Column("id", String(64), primary_key=True),
    Column("owner_id", String(64), ForeignKey("auth.users.user_id"), nullable=False),
    Column("kind", String(64), nullable=False),
    Column("params", JSONB, nullable=False),
    Column("state", String(16), nullable=False),
    Column("created_at", TS, nullable=False),
    Column("started_at", TS),
    Column("finished_at", TS),
    Column("error", Text),
    Column("report_id", String(64)),
    Column("result_status", String(32)),
    Column("result_trust", String(16)),
    Column("idempotency_key", String(64)),
    CheckConstraint("state IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED')", name="state"),
    Index(None, "owner_id", "created_at"),
    # one ACTIVE job per owner + idempotency key (no duplicate processing)
    Index(
        "uq_jobs_active_key",
        "owner_id",
        "idempotency_key",
        unique=True,
        postgresql_where=text("state IN ('QUEUED', 'RUNNING')"),
    ),
    schema="app",
    info=PENDING,
)

backtest_runs = Table(
    "backtest_runs",
    app_metadata,
    Column("run_id", String(64), primary_key=True),
    Column("owner_id", String(64), ForeignKey("auth.users.user_id"), nullable=False),
    Column("created_at", TS, nullable=False),
    Column("status", String(32), nullable=False),
    Column("trust", String(16), nullable=False),
    Column("sources", ARRAY(String(128)), nullable=False),
    Column("flags", ARRAY(String(256)), nullable=False),
    Column("view", JSONB, nullable=False),
    Column("record", JSONB, nullable=False),
    Index(None, "owner_id", "created_at"),
    schema="app",
    info=PENDING,
)

schema_version = Table(
    "schema_version",
    app_metadata,
    Column("revision", String(32), primary_key=True),
    Column("applied_at", TS, nullable=False),
    schema="app",
    info=PENDING,
)
