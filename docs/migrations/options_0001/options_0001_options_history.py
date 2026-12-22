"""Options intelligence history  (PROPOSAL - NOT ACTIVE)

2026-12-19. An INDEPENDENT Alembic branch ("options"): down_revision = None and no depends_on,
so it neither depends on nor conflicts with app_0001, ingest_0001 or the market-data lineage
(0001-0005). It creates only the new schema `options` in the LOCAL APPLICATION database:
append-only per-underlying snapshots (status, IV30, metrics, components) and market snapshots
(groups, answers) - the point-in-time IV history that IV rank / percentile need. The SQL is
embedded (identical to upgrade.sql / downgrade.sql). Validated only on throw-away clusters;
applying it anywhere needs the user's separate authorisation.

Revision ID: options_0001
Revises: (none - branch root)
"""

from collections.abc import Sequence

from alembic import op

revision: str = "options_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("options",)
depends_on: str | Sequence[str] | None = None

UPGRADE_SQL = "-- options_0001 (PROPOSAL): options intelligence history in the LOCAL APPLICATION database.\n-- Independent branch (no dependency on app_0001, ingest_0001 or the market-data lineage).\nCREATE SCHEMA options;\n\nCREATE TABLE options.schema_version (\n    revision VARCHAR(32) NOT NULL,\n    applied_at TIMESTAMP WITH TIME ZONE NOT NULL,\n    CONSTRAINT pk_options_schema_version PRIMARY KEY (revision)\n);\n\nCREATE TABLE options.underlying_snapshots (\n    snapshot_id BIGSERIAL NOT NULL,\n    as_of TIMESTAMP WITH TIME ZONE NOT NULL,\n    symbol VARCHAR(16) NOT NULL,\n    instrument_id INTEGER,\n    provider VARCHAR(32) NOT NULL,\n    status VARCHAR(16) NOT NULL,\n    underlying_price DOUBLE PRECISION,\n    iv30 DOUBLE PRECISION,\n    metrics JSONB NOT NULL,\n    components JSONB NOT NULL,\n    flags VARCHAR(48)[] NOT NULL,\n    rule_version VARCHAR(32) NOT NULL,\n    CONSTRAINT pk_underlying_snapshots PRIMARY KEY (snapshot_id),\n    CONSTRAINT uq_underlying_snapshots UNIQUE (symbol, provider, as_of),\n    CONSTRAINT ck_underlying_snapshots_status CHECK (status IN ('OK','PARTIAL_DATA','STALE_DATA','NOT_AVAILABLE','LOW_CONFIDENCE')),\n    CONSTRAINT ck_underlying_snapshots_iv CHECK (iv30 IS NULL OR (iv30 > 0 AND iv30 < 5))\n);\nCREATE INDEX ix_underlying_snapshots_pit ON options.underlying_snapshots (symbol, as_of);\n\nCREATE TABLE options.market_snapshots (\n    as_of TIMESTAMP WITH TIME ZONE NOT NULL,\n    groups JSONB NOT NULL,\n    answers JSONB NOT NULL,\n    rule_version VARCHAR(32) NOT NULL,\n    CONSTRAINT pk_market_snapshots PRIMARY KEY (as_of)\n);\n\n-- Append-only history: no UPDATE / DELETE / TRUNCATE.\nCREATE FUNCTION options.pqp_forbid_modification() RETURNS trigger LANGUAGE plpgsql\n    SET search_path = pg_catalog, pg_temp AS $$\nBEGIN\n    RAISE EXCEPTION '% on %.% is not allowed (append-only)', TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME\n        USING ERRCODE = 'restrict_violation';\nEND $$;\nCREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON options.underlying_snapshots\n    FOR EACH ROW EXECUTE FUNCTION options.pqp_forbid_modification();\nCREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON options.underlying_snapshots\n    FOR EACH STATEMENT EXECUTE FUNCTION options.pqp_forbid_modification();\nCREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON options.market_snapshots\n    FOR EACH ROW EXECUTE FUNCTION options.pqp_forbid_modification();\nCREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON options.market_snapshots\n    FOR EACH STATEMENT EXECUTE FUNCTION options.pqp_forbid_modification();\n\nREVOKE ALL ON SCHEMA options FROM PUBLIC;\n"  # noqa: E501 - fixed, reviewed SQL literal

DOWNGRADE_SQL = "DROP SCHEMA IF EXISTS options CASCADE;\n"


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
