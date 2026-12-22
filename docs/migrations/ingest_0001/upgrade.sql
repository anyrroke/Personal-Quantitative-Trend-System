-- ingest_0001 (PROPOSAL): Phase 3D-P persistent ingestion state in the LOCAL APPLICATION
-- database. Independent branch (no dependency on app_0001 or on the market-data lineage).
CREATE SCHEMA ingest;

CREATE TABLE ingest.schema_version (
    revision VARCHAR(32) NOT NULL,
    applied_at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT pk_ingest_schema_version PRIMARY KEY (revision)
);

CREATE TABLE ingest.tasks (
    task_id VARCHAR(64) NOT NULL,
    idempotency_key VARCHAR(160) NOT NULL,
    provider VARCHAR(32) NOT NULL,
    timeframe VARCHAR(8) NOT NULL,
    instruments JSONB NOT NULL,
    window_start TIMESTAMP WITH TIME ZONE,
    window_end TIMESTAMP WITH TIME ZONE,
    state VARCHAR(12) NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL,
    lease_owner VARCHAR(64),
    lease_expires_at TIMESTAMP WITH TIME ZONE,
    next_attempt_at TIMESTAMP WITH TIME ZONE NOT NULL,
    cancel_requested BOOLEAN NOT NULL DEFAULT false,
    last_error VARCHAR(200),
    created_by VARCHAR(32) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT pk_tasks PRIMARY KEY (task_id),
    CONSTRAINT ck_tasks_state CHECK (state IN ('PENDING','RUNNING','COMPLETED','PARTIAL','FAILED','CANCELLED')),
    CONSTRAINT ck_tasks_attempts CHECK (attempts >= 0 AND max_attempts BETWEEN 1 AND 10 AND attempts <= max_attempts),
    CONSTRAINT ck_tasks_lease CHECK ((state = 'RUNNING') = (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)),
    CONSTRAINT ck_tasks_window CHECK (window_start IS NULL OR window_end IS NULL OR window_start < window_end)
);
CREATE UNIQUE INDEX uq_tasks_active_key ON ingest.tasks (idempotency_key) WHERE state IN ('PENDING','RUNNING');
CREATE INDEX ix_tasks_claimable ON ingest.tasks (state, next_attempt_at);
CREATE INDEX ix_tasks_lease ON ingest.tasks (lease_expires_at) WHERE state = 'RUNNING';
CREATE INDEX ix_tasks_provider_state ON ingest.tasks (provider, state);

CREATE TABLE ingest.runs (
    run_id VARCHAR(80) NOT NULL,
    task_id VARCHAR(64) NOT NULL,
    attempt INTEGER NOT NULL,
    worker_id VARCHAR(64) NOT NULL,
    boot_id VARCHAR(32) NOT NULL,
    started_at TIMESTAMP WITH TIME ZONE NOT NULL,
    finished_at TIMESTAMP WITH TIME ZONE,
    outcome VARCHAR(12),
    fetch_summary JSONB,
    error_code VARCHAR(200),
    CONSTRAINT pk_runs PRIMARY KEY (run_id),
    CONSTRAINT fk_runs_task_id_tasks FOREIGN KEY (task_id) REFERENCES ingest.tasks (task_id),
    CONSTRAINT uq_runs_task_id_attempt UNIQUE (task_id, attempt),
    CONSTRAINT ck_runs_outcome CHECK (outcome IS NULL OR outcome IN ('COMPLETED','PARTIAL','FAILED','CANCELLED','ABANDONED')),
    CONSTRAINT ck_runs_finished CHECK ((outcome IS NULL) = (finished_at IS NULL))
);
CREATE INDEX ix_runs_task ON ingest.runs (task_id, attempt);

CREATE TABLE ingest.provider_health_events (
    event_id BIGSERIAL NOT NULL,
    provider VARCHAR(32) NOT NULL,
    origin VARCHAR(80) NOT NULL,
    seq BIGINT NOT NULL,
    kind VARCHAR(16) NOT NULL,
    occurred_at TIMESTAMP WITH TIME ZONE NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    CONSTRAINT pk_provider_health_events PRIMARY KEY (event_id),
    CONSTRAINT uq_provider_health_events_seq UNIQUE (provider, origin, seq),
    CONSTRAINT ck_provider_health_events_kind CHECK (kind IN ('CONNECTED','DISCONNECTED','RECONNECTED','FAILED','STOPPED'))
);
CREATE INDEX ix_provider_health_events_time ON ingest.provider_health_events (provider, occurred_at);

CREATE TABLE ingest.provider_health_snapshots (
    snapshot_id BIGSERIAL NOT NULL,
    provider VARCHAR(32) NOT NULL,
    observed_at TIMESTAMP WITH TIME ZONE NOT NULL,
    valid_until TIMESTAMP WITH TIME ZONE NOT NULL,
    status VARCHAR(12) NOT NULL,
    conditions VARCHAR(32)[] NOT NULL,
    metrics JSONB NOT NULL,
    CONSTRAINT pk_provider_health_snapshots PRIMARY KEY (snapshot_id),
    CONSTRAINT ck_provider_health_snapshots_status CHECK (status IN ('HEALTHY','DEGRADED','UNAVAILABLE','UNKNOWN')),
    CONSTRAINT ck_provider_health_snapshots_valid CHECK (valid_until > observed_at)
);
CREATE INDEX ix_provider_health_snapshots_latest ON ingest.provider_health_snapshots (provider, observed_at DESC);

CREATE TABLE ingest.watchdog_events (
    event_id BIGSERIAL NOT NULL,
    occurred_at TIMESTAMP WITH TIME ZONE NOT NULL,
    kind VARCHAR(32) NOT NULL,
    subject VARCHAR(120) NOT NULL,
    severity VARCHAR(8) NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    boot_id VARCHAR(32) NOT NULL,
    CONSTRAINT pk_watchdog_events PRIMARY KEY (event_id)
);
CREATE INDEX ix_watchdog_events_subject ON ingest.watchdog_events (subject, kind, occurred_at);

CREATE TABLE ingest.recovery_records (
    record_id BIGSERIAL NOT NULL,
    boot_id VARCHAR(32) NOT NULL,
    occurred_at TIMESTAMP WITH TIME ZONE NOT NULL,
    task_id VARCHAR(64) NOT NULL,
    previous_state VARCHAR(12) NOT NULL,
    new_state VARCHAR(12) NOT NULL,
    action VARCHAR(24) NOT NULL,
    reason TEXT NOT NULL,
    CONSTRAINT pk_recovery_records PRIMARY KEY (record_id),
    CONSTRAINT fk_recovery_records_task_id_tasks FOREIGN KEY (task_id) REFERENCES ingest.tasks (task_id),
    CONSTRAINT ck_recovery_records_action CHECK (action IN ('RECLAIMED','FAILED_ABANDONED','CANCELLED'))
);

CREATE TABLE ingest.news_articles (
    provider VARCHAR(32) NOT NULL,
    provider_article_id VARCHAR(128) NOT NULL,
    headline TEXT NOT NULL,
    summary TEXT,
    article_url TEXT,
    canonical_url TEXT,
    source_name VARCHAR(200),
    published_at TIMESTAMP WITH TIME ZONE,
    updated_at TIMESTAMP WITH TIME ZONE,
    fetched_at TIMESTAMP WITH TIME ZONE NOT NULL,
    first_seen_at TIMESTAMP WITH TIME ZONE NOT NULL,
    time_basis VARCHAR(24) NOT NULL,
    content_hash CHAR(64) NOT NULL,
    title_key TEXT NOT NULL,
    cluster_id VARCHAR(170) NOT NULL,
    is_primary BOOLEAN NOT NULL,
    categories VARCHAR(32)[] NOT NULL,
    associations JSONB NOT NULL,
    sentiment DOUBLE PRECISION,
    sentiment_label VARCHAR(32) NOT NULL,
    sentiment_provider VARCHAR(32),
    quality VARCHAR(12) NOT NULL,
    quality_flags VARCHAR(40)[] NOT NULL,
    raw_metadata JSONB NOT NULL,
    CONSTRAINT pk_news_articles PRIMARY KEY (provider, provider_article_id),
    CONSTRAINT ck_news_articles_quality CHECK (quality IN ('UNCHECKED','VALID','SUSPECT','INVALID'))
);
CREATE INDEX ix_news_articles_published ON ingest.news_articles (published_at DESC);
CREATE INDEX ix_news_articles_cluster ON ingest.news_articles (cluster_id);
CREATE INDEX ix_news_articles_canonical_url ON ingest.news_articles (canonical_url);
CREATE INDEX ix_news_articles_hash ON ingest.news_articles (content_hash);
CREATE INDEX ix_news_articles_title ON ingest.news_articles (title_key);

-- Append-only history (CLAUDE.md 4.4 pattern): no UPDATE / DELETE / TRUNCATE.
CREATE FUNCTION ingest.pqp_forbid_modification() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    RAISE EXCEPTION '% on %.% is not allowed (append-only)', TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';
END $$;
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON ingest.provider_health_events
    FOR EACH ROW EXECUTE FUNCTION ingest.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON ingest.provider_health_events
    FOR EACH STATEMENT EXECUTE FUNCTION ingest.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON ingest.provider_health_snapshots
    FOR EACH ROW EXECUTE FUNCTION ingest.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON ingest.provider_health_snapshots
    FOR EACH STATEMENT EXECUTE FUNCTION ingest.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON ingest.watchdog_events
    FOR EACH ROW EXECUTE FUNCTION ingest.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON ingest.watchdog_events
    FOR EACH STATEMENT EXECUTE FUNCTION ingest.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON ingest.recovery_records
    FOR EACH ROW EXECUTE FUNCTION ingest.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON ingest.recovery_records
    FOR EACH STATEMENT EXECUTE FUNCTION ingest.pqp_forbid_modification();
-- runs: rows are written at claim and completed once; never deleted
CREATE TRIGGER trg_no_delete_runs BEFORE DELETE ON ingest.runs
    FOR EACH ROW EXECUTE FUNCTION ingest.pqp_forbid_modification();
CREATE TRIGGER trg_no_truncate_runs BEFORE TRUNCATE ON ingest.runs
    FOR EACH STATEMENT EXECUTE FUNCTION ingest.pqp_forbid_modification();

REVOKE ALL ON SCHEMA ingest FROM PUBLIC;
