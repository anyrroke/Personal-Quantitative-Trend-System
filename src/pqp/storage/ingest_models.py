"""Phase 3D-P tables (schema `ingest`, LOCAL application database) - query definitions only.

The DDL is the reviewed proposal docs/migrations/ingest_0001/ (independent branch); a test
checks that these definitions match the applied schema. Separate metadata: never part of the
market-data models, never created in `pqp`."""

from __future__ import annotations

from typing import Final

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    Text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

INGEST_REVISION: Final = "ingest_0001"
ingest_metadata = MetaData()
TS = DateTime(timezone=True)

schema_version = Table("schema_version", ingest_metadata,
                       Column("revision", String(32), primary_key=True),
                       Column("applied_at", TS, nullable=False), schema="ingest")  # fmt: skip

tasks = Table(
    "tasks", ingest_metadata,
    Column("task_id", String(64), primary_key=True),
    Column("idempotency_key", String(160), nullable=False),
    Column("provider", String(32), nullable=False),
    Column("timeframe", String(8), nullable=False),
    Column("instruments", JSONB, nullable=False),
    Column("window_start", TS), Column("window_end", TS),
    Column("state", String(12), nullable=False),
    Column("attempts", Integer, nullable=False),
    Column("max_attempts", Integer, nullable=False),
    Column("lease_owner", String(64)), Column("lease_expires_at", TS),
    Column("next_attempt_at", TS, nullable=False),
    Column("cancel_requested", Boolean, nullable=False),
    Column("last_error", String(200)),
    Column("created_by", String(32), nullable=False),
    Column("created_at", TS, nullable=False), Column("updated_at", TS, nullable=False),
    schema="ingest",
)  # fmt: skip

runs = Table(
    "runs", ingest_metadata,
    Column("run_id", String(80), primary_key=True),
    Column("task_id", String(64), nullable=False),
    Column("attempt", Integer, nullable=False),
    Column("worker_id", String(64), nullable=False),
    Column("boot_id", String(32), nullable=False),
    Column("started_at", TS, nullable=False), Column("finished_at", TS),
    Column("outcome", String(12)), Column("fetch_summary", JSONB),
    Column("error_code", String(200)),
    schema="ingest",
)  # fmt: skip

provider_health_events = Table(
    "provider_health_events", ingest_metadata,
    Column("event_id", BigInteger, primary_key=True, autoincrement=True),
    Column("provider", String(32), nullable=False), Column("origin", String(80), nullable=False),
    Column("seq", BigInteger, nullable=False), Column("kind", String(16), nullable=False),
    Column("occurred_at", TS, nullable=False), Column("detail", Text, nullable=False),
    schema="ingest",
)  # fmt: skip

provider_health_snapshots = Table(
    "provider_health_snapshots", ingest_metadata,
    Column("snapshot_id", BigInteger, primary_key=True, autoincrement=True),
    Column("provider", String(32), nullable=False),
    Column("observed_at", TS, nullable=False), Column("valid_until", TS, nullable=False),
    Column("status", String(12), nullable=False),
    Column("conditions", ARRAY(String(32)), nullable=False),
    Column("metrics", JSONB, nullable=False),
    schema="ingest",
)  # fmt: skip

watchdog_events = Table(
    "watchdog_events", ingest_metadata,
    Column("event_id", BigInteger, primary_key=True, autoincrement=True),
    Column("occurred_at", TS, nullable=False), Column("kind", String(32), nullable=False),
    Column("subject", String(120), nullable=False), Column("severity", String(8), nullable=False),
    Column("detail", Text, nullable=False), Column("boot_id", String(32), nullable=False),
    schema="ingest",
)  # fmt: skip

recovery_records = Table(
    "recovery_records", ingest_metadata,
    Column("record_id", BigInteger, primary_key=True, autoincrement=True),
    Column("boot_id", String(32), nullable=False), Column("occurred_at", TS, nullable=False),
    Column("task_id", String(64), nullable=False),
    Column("previous_state", String(12), nullable=False),
    Column("new_state", String(12), nullable=False), Column("action", String(24), nullable=False),
    Column("reason", Text, nullable=False),
    schema="ingest",
)  # fmt: skip

news_articles = Table(
    "news_articles", ingest_metadata,
    Column("provider", String(32), primary_key=True),
    Column("provider_article_id", String(128), primary_key=True),
    Column("headline", Text, nullable=False), Column("summary", Text),
    Column("article_url", Text), Column("canonical_url", Text),
    Column("source_name", String(200)), Column("published_at", TS), Column("updated_at", TS),
    Column("fetched_at", TS, nullable=False), Column("first_seen_at", TS, nullable=False),
    Column("time_basis", String(24), nullable=False),
    Column("content_hash", String(64), nullable=False),
    Column("title_key", Text, nullable=False),
    Column("cluster_id", String(170), nullable=False),
    Column("is_primary", Boolean, nullable=False),
    Column("categories", ARRAY(String(32)), nullable=False),
    Column("associations", JSONB, nullable=False),
    Column("sentiment", Float), Column("sentiment_label", String(32), nullable=False),
    Column("sentiment_provider", String(32)),
    Column("quality", String(12), nullable=False),
    Column("quality_flags", ARRAY(String(40)), nullable=False),
    Column("raw_metadata", JSONB, nullable=False),
    schema="ingest",
)  # fmt: skip

TABLES: Final = (tasks, runs, provider_health_events, provider_health_snapshots, watchdog_events,
                 recovery_records, news_articles)  # fmt: skip
