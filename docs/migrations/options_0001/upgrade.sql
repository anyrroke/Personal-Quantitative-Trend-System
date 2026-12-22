-- options_0001 (PROPOSAL): options intelligence history in the LOCAL APPLICATION database.
-- Independent branch (no dependency on app_0001, ingest_0001 or the market-data lineage).
CREATE SCHEMA options;

CREATE TABLE options.schema_version (
    revision VARCHAR(32) NOT NULL,
    applied_at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT pk_options_schema_version PRIMARY KEY (revision)
);

CREATE TABLE options.underlying_snapshots (
    snapshot_id BIGSERIAL NOT NULL,
    as_of TIMESTAMP WITH TIME ZONE NOT NULL,
    symbol VARCHAR(16) NOT NULL,
    instrument_id INTEGER,
    provider VARCHAR(32) NOT NULL,
    status VARCHAR(16) NOT NULL,
    underlying_price DOUBLE PRECISION,
    iv30 DOUBLE PRECISION,
    metrics JSONB NOT NULL,
    components JSONB NOT NULL,
    flags VARCHAR(48)[] NOT NULL,
    rule_version VARCHAR(32) NOT NULL,
    CONSTRAINT pk_underlying_snapshots PRIMARY KEY (snapshot_id),
    CONSTRAINT uq_underlying_snapshots UNIQUE (symbol, provider, as_of),
    CONSTRAINT ck_underlying_snapshots_status CHECK (status IN ('OK','PARTIAL_DATA','STALE_DATA','NOT_AVAILABLE','LOW_CONFIDENCE')),
    CONSTRAINT ck_underlying_snapshots_iv CHECK (iv30 IS NULL OR (iv30 > 0 AND iv30 < 5))
);
CREATE INDEX ix_underlying_snapshots_pit ON options.underlying_snapshots (symbol, as_of);

CREATE TABLE options.market_snapshots (
    as_of TIMESTAMP WITH TIME ZONE NOT NULL,
    groups JSONB NOT NULL,
    answers JSONB NOT NULL,
    rule_version VARCHAR(32) NOT NULL,
    CONSTRAINT pk_market_snapshots PRIMARY KEY (as_of)
);

-- Append-only history: no UPDATE / DELETE / TRUNCATE.
CREATE FUNCTION options.pqp_forbid_modification() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    RAISE EXCEPTION '% on %.% is not allowed (append-only)', TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';
END $$;
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON options.underlying_snapshots
    FOR EACH ROW EXECUTE FUNCTION options.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON options.underlying_snapshots
    FOR EACH STATEMENT EXECUTE FUNCTION options.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON options.market_snapshots
    FOR EACH ROW EXECUTE FUNCTION options.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON options.market_snapshots
    FOR EACH STATEMENT EXECUTE FUNCTION options.pqp_forbid_modification();

REVOKE ALL ON SCHEMA options FROM PUBLIC;
