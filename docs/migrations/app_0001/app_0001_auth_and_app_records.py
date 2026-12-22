"""Application database: persistent auth + owner-scoped research records  (PROPOSAL - NOT ACTIVE)

WP10-3 (2026-12-04). An INDEPENDENT Alembic branch ("app"): down_revision = None, so it neither
depends on nor conflicts with the 0004 / 0005 proposals (which revise 0003 / 0004 of the
market-data lineage). It creates only the new schemas `auth` and `app` and touches no existing
object. The SQL is embedded (generated once from pqp.storage.app_models and reviewed), so an
applied revision can never change.

Used today ONLY on an isolated local application database (pqp.ops.appdb, which refuses the
databases `pqp` and `pqp_test`). Activating it for any other database needs the user's
separate authorisation (copy to alembic/versions/ and `alembic upgrade app@head`).

Revision ID: app_0001
Revises: (none - branch root)
"""

from collections.abc import Sequence

from alembic import op

revision: str = "app_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("app",)
depends_on: str | Sequence[str] | None = None

UPGRADE_SQL = "CREATE SCHEMA auth;\n\nCREATE SCHEMA app;\n\nCREATE TABLE app.schema_version (\n\trevision VARCHAR(32) NOT NULL, \n\tapplied_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tCONSTRAINT pk_schema_version PRIMARY KEY (revision)\n);\n\nCREATE TABLE auth.events (\n\tevent_id BIGSERIAL NOT NULL, \n\tts TIMESTAMP WITH TIME ZONE NOT NULL, \n\tkind VARCHAR(64) NOT NULL, \n\tusername VARCHAR(128), \n\tuser_id VARCHAR(64), \n\tclient VARCHAR(128), \n\tfamily_id VARCHAR(64), \n\ttoken_hint VARCHAR(16), \n\tdetail TEXT DEFAULT '' NOT NULL, \n\tCONSTRAINT pk_events PRIMARY KEY (event_id)\n);\n\nCREATE INDEX ix_events_ts ON auth.events (ts);\n\nCREATE TABLE auth.users (\n\tuser_id VARCHAR(64) NOT NULL, \n\tusername VARCHAR(128) NOT NULL, \n\tusername_canonical VARCHAR(128) NOT NULL, \n\tpassword_hash TEXT NOT NULL, \n\tpermissions VARCHAR(32)[] NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tdisabled BOOLEAN DEFAULT false NOT NULL, \n\tCONSTRAINT pk_users PRIMARY KEY (user_id), \n\tCONSTRAINT uq_users_username_canonical UNIQUE (username_canonical)\n);\n\nCREATE TABLE app.backtest_runs (\n\trun_id VARCHAR(64) NOT NULL, \n\towner_id VARCHAR(64) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tstatus VARCHAR(32) NOT NULL, \n\ttrust VARCHAR(16) NOT NULL, \n\tsources VARCHAR(128)[] NOT NULL, \n\tflags VARCHAR(256)[] NOT NULL, \n\tview JSONB NOT NULL, \n\trecord JSONB NOT NULL, \n\tCONSTRAINT pk_backtest_runs PRIMARY KEY (run_id), \n\tCONSTRAINT fk_backtest_runs_owner_id_users FOREIGN KEY(owner_id) REFERENCES auth.users (user_id)\n);\n\nCREATE INDEX ix_backtest_runs_owner_id_created_at ON app.backtest_runs (owner_id, created_at);\n\nCREATE TABLE app.jobs (\n\tid VARCHAR(64) NOT NULL, \n\towner_id VARCHAR(64) NOT NULL, \n\tkind VARCHAR(64) NOT NULL, \n\tparams JSONB NOT NULL, \n\tstate VARCHAR(16) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tstarted_at TIMESTAMP WITH TIME ZONE, \n\tfinished_at TIMESTAMP WITH TIME ZONE, \n\terror TEXT, \n\treport_id VARCHAR(64), \n\tresult_status VARCHAR(32), \n\tresult_trust VARCHAR(16), \n\tidempotency_key VARCHAR(64), \n\tCONSTRAINT pk_jobs PRIMARY KEY (id), \n\tCONSTRAINT ck_jobs_state CHECK (state IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED')), \n\tCONSTRAINT fk_jobs_owner_id_users FOREIGN KEY(owner_id) REFERENCES auth.users (user_id)\n);\n\nCREATE INDEX ix_jobs_owner_id_created_at ON app.jobs (owner_id, created_at);\n\nCREATE UNIQUE INDEX uq_jobs_active_key ON app.jobs (owner_id, idempotency_key) WHERE state IN ('QUEUED', 'RUNNING');\n\nCREATE TABLE app.reports (\n\tid VARCHAR(64) NOT NULL, \n\towner_id VARCHAR(64) NOT NULL, \n\tkind VARCHAR(32) NOT NULL, \n\tsubject VARCHAR(256) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tstatus VARCHAR(32) NOT NULL, \n\ttrust VARCHAR(16) NOT NULL, \n\tfingerprint VARCHAR(64) NOT NULL, \n\tflags VARCHAR(128)[] NOT NULL, \n\tcontent JSONB NOT NULL, \n\tCONSTRAINT pk_reports PRIMARY KEY (id), \n\tCONSTRAINT fk_reports_owner_id_users FOREIGN KEY(owner_id) REFERENCES auth.users (user_id)\n);\n\nCREATE INDEX ix_reports_owner_id_created_at ON app.reports (owner_id, created_at);\n\nCREATE TABLE auth.session_families (\n\tfamily_id VARCHAR(64) NOT NULL, \n\tuser_id VARCHAR(64) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\trevoked_at TIMESTAMP WITH TIME ZONE, \n\trevoke_reason VARCHAR(64), \n\tCONSTRAINT pk_session_families PRIMARY KEY (family_id), \n\tCONSTRAINT fk_session_families_user_id_users FOREIGN KEY(user_id) REFERENCES auth.users (user_id)\n);\n\nCREATE TABLE auth.tokens (\n\tdigest VARCHAR(64) NOT NULL, \n\tkind VARCHAR(16) NOT NULL, \n\tfamily_id VARCHAR(64) NOT NULL, \n\tuser_id VARCHAR(64) NOT NULL, \n\tissued_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\texpires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tused_at TIMESTAMP WITH TIME ZONE, \n\tCONSTRAINT pk_tokens PRIMARY KEY (digest), \n\tCONSTRAINT ck_tokens_kind CHECK (kind IN ('ACCESS', 'REFRESH')), \n\tCONSTRAINT ck_tokens_digest_len CHECK (char_length(digest) = 64), \n\tCONSTRAINT fk_tokens_family_id_session_families FOREIGN KEY(family_id) REFERENCES auth.session_families (family_id), \n\tCONSTRAINT fk_tokens_user_id_users FOREIGN KEY(user_id) REFERENCES auth.users (user_id)\n);\n\nCREATE INDEX ix_tokens_family_id ON auth.tokens (family_id);\n\n-- Append-only audit log: no UPDATE / DELETE / TRUNCATE (CLAUDE.md 4.4 pattern).\nCREATE FUNCTION auth.pqp_forbid_modification() RETURNS trigger LANGUAGE plpgsql\n    SET search_path = pg_catalog, pg_temp AS $$\nBEGIN\n    RAISE EXCEPTION '% on %.% is not allowed (append-only)', TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME\n        USING ERRCODE = 'restrict_violation';\nEND $$;\nCREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON auth.events\n    FOR EACH ROW EXECUTE FUNCTION auth.pqp_forbid_modification();\nCREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON auth.events\n    FOR EACH STATEMENT EXECUTE FUNCTION auth.pqp_forbid_modification();\n\n-- Reports are immutable once written; only the retention purge may DELETE them.\nCREATE TRIGGER trg_reports_immutable BEFORE UPDATE ON app.reports\n    FOR EACH ROW EXECUTE FUNCTION auth.pqp_forbid_modification();\nCREATE TRIGGER trg_reports_no_truncate BEFORE TRUNCATE ON app.reports\n    FOR EACH STATEMENT EXECUTE FUNCTION auth.pqp_forbid_modification();\n\n-- Nothing is granted to PUBLIC.\nREVOKE ALL ON SCHEMA auth, app FROM PUBLIC;\n"  # noqa: E501 - fixed, reviewed SQL literal

DOWNGRADE_SQL = "DROP TABLE IF EXISTS app.schema_version;\nDROP TABLE IF EXISTS app.backtest_runs;\nDROP TABLE IF EXISTS app.jobs;\nDROP TABLE IF EXISTS app.reports;\nDROP TABLE IF EXISTS auth.events;\nDROP TABLE IF EXISTS auth.tokens;\nDROP TABLE IF EXISTS auth.session_families;\nDROP TABLE IF EXISTS auth.users;\nDROP FUNCTION IF EXISTS auth.pqp_forbid_modification();\nDROP SCHEMA IF EXISTS app;\nDROP SCHEMA IF EXISTS auth;\n"  # noqa: E501 - fixed, reviewed SQL literal


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
