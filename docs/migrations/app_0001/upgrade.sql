-- app_0001 upgrade (PROPOSAL - NOT APPLIED to pqp / pqp_test)
CREATE SCHEMA auth;

CREATE SCHEMA app;

CREATE TABLE app.schema_version (
	revision VARCHAR(32) NOT NULL, 
	applied_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	CONSTRAINT pk_schema_version PRIMARY KEY (revision)
);

CREATE TABLE auth.events (
	event_id BIGSERIAL NOT NULL, 
	ts TIMESTAMP WITH TIME ZONE NOT NULL, 
	kind VARCHAR(64) NOT NULL, 
	username VARCHAR(128), 
	user_id VARCHAR(64), 
	client VARCHAR(128), 
	family_id VARCHAR(64), 
	token_hint VARCHAR(16), 
	detail TEXT DEFAULT '' NOT NULL, 
	CONSTRAINT pk_events PRIMARY KEY (event_id)
);

CREATE INDEX ix_events_ts ON auth.events (ts);

CREATE TABLE auth.users (
	user_id VARCHAR(64) NOT NULL, 
	username VARCHAR(128) NOT NULL, 
	username_canonical VARCHAR(128) NOT NULL, 
	password_hash TEXT NOT NULL, 
	permissions VARCHAR(32)[] NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	disabled BOOLEAN DEFAULT false NOT NULL, 
	CONSTRAINT pk_users PRIMARY KEY (user_id), 
	CONSTRAINT uq_users_username_canonical UNIQUE (username_canonical)
);

CREATE TABLE app.backtest_runs (
	run_id VARCHAR(64) NOT NULL, 
	owner_id VARCHAR(64) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	status VARCHAR(32) NOT NULL, 
	trust VARCHAR(16) NOT NULL, 
	sources VARCHAR(128)[] NOT NULL, 
	flags VARCHAR(256)[] NOT NULL, 
	view JSONB NOT NULL, 
	record JSONB NOT NULL, 
	CONSTRAINT pk_backtest_runs PRIMARY KEY (run_id), 
	CONSTRAINT fk_backtest_runs_owner_id_users FOREIGN KEY(owner_id) REFERENCES auth.users (user_id)
);

CREATE INDEX ix_backtest_runs_owner_id_created_at ON app.backtest_runs (owner_id, created_at);

CREATE TABLE app.jobs (
	id VARCHAR(64) NOT NULL, 
	owner_id VARCHAR(64) NOT NULL, 
	kind VARCHAR(64) NOT NULL, 
	params JSONB NOT NULL, 
	state VARCHAR(16) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	started_at TIMESTAMP WITH TIME ZONE, 
	finished_at TIMESTAMP WITH TIME ZONE, 
	error TEXT, 
	report_id VARCHAR(64), 
	result_status VARCHAR(32), 
	result_trust VARCHAR(16), 
	idempotency_key VARCHAR(64), 
	CONSTRAINT pk_jobs PRIMARY KEY (id), 
	CONSTRAINT ck_jobs_state CHECK (state IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED')), 
	CONSTRAINT fk_jobs_owner_id_users FOREIGN KEY(owner_id) REFERENCES auth.users (user_id)
);

CREATE INDEX ix_jobs_owner_id_created_at ON app.jobs (owner_id, created_at);

CREATE UNIQUE INDEX uq_jobs_active_key ON app.jobs (owner_id, idempotency_key) WHERE state IN ('QUEUED', 'RUNNING');

CREATE TABLE app.reports (
	id VARCHAR(64) NOT NULL, 
	owner_id VARCHAR(64) NOT NULL, 
	kind VARCHAR(32) NOT NULL, 
	subject VARCHAR(256) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	status VARCHAR(32) NOT NULL, 
	trust VARCHAR(16) NOT NULL, 
	fingerprint VARCHAR(64) NOT NULL, 
	flags VARCHAR(128)[] NOT NULL, 
	content JSONB NOT NULL, 
	CONSTRAINT pk_reports PRIMARY KEY (id), 
	CONSTRAINT fk_reports_owner_id_users FOREIGN KEY(owner_id) REFERENCES auth.users (user_id)
);

CREATE INDEX ix_reports_owner_id_created_at ON app.reports (owner_id, created_at);

CREATE TABLE auth.session_families (
	family_id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	revoked_at TIMESTAMP WITH TIME ZONE, 
	revoke_reason VARCHAR(64), 
	CONSTRAINT pk_session_families PRIMARY KEY (family_id), 
	CONSTRAINT fk_session_families_user_id_users FOREIGN KEY(user_id) REFERENCES auth.users (user_id)
);

CREATE TABLE auth.tokens (
	digest VARCHAR(64) NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	family_id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64) NOT NULL, 
	issued_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	used_at TIMESTAMP WITH TIME ZONE, 
	CONSTRAINT pk_tokens PRIMARY KEY (digest), 
	CONSTRAINT ck_tokens_kind CHECK (kind IN ('ACCESS', 'REFRESH')), 
	CONSTRAINT ck_tokens_digest_len CHECK (char_length(digest) = 64), 
	CONSTRAINT fk_tokens_family_id_session_families FOREIGN KEY(family_id) REFERENCES auth.session_families (family_id), 
	CONSTRAINT fk_tokens_user_id_users FOREIGN KEY(user_id) REFERENCES auth.users (user_id)
);

CREATE INDEX ix_tokens_family_id ON auth.tokens (family_id);

-- Append-only audit log: no UPDATE / DELETE / TRUNCATE (CLAUDE.md 4.4 pattern).
CREATE FUNCTION auth.pqp_forbid_modification() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    RAISE EXCEPTION '% on %.% is not allowed (append-only)', TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';
END $$;
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON auth.events
    FOR EACH ROW EXECUTE FUNCTION auth.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON auth.events
    FOR EACH STATEMENT EXECUTE FUNCTION auth.pqp_forbid_modification();

-- Reports are immutable once written; only the retention purge may DELETE them.
CREATE TRIGGER trg_reports_immutable BEFORE UPDATE ON app.reports
    FOR EACH ROW EXECUTE FUNCTION auth.pqp_forbid_modification();
CREATE TRIGGER trg_reports_no_truncate BEFORE TRUNCATE ON app.reports
    FOR EACH STATEMENT EXECUTE FUNCTION auth.pqp_forbid_modification();

-- Nothing is granted to PUBLIC.
REVOKE ALL ON SCHEMA auth, app FROM PUBLIC;
