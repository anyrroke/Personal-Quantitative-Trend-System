-- Migration 0005 (PROPOSAL - NOT APPLIED). Phase P2 (SEC EDGAR + FRED).
-- Revises 0004 (itself still a proposal, frozen). Cannot be applied before 0004.
-- Only CREATEs two new append-only tables in the existing fund schema and revokes PUBLIC
-- access on them. No ALTER / DROP / DELETE / TRUNCATE / CASCADE; no change to existing
-- tables, columns, constraints or data. FRED needs no schema change: macro.series /
-- macro.observations already hold vintages (vintage_date = realtime_start; realtime_end is
-- the next vintage's realtime_start, derived at query time).
-- Role grants are NOT part of the migration: see grants.sql (owner, after 0004 roles.sql).
SET LOCAL lock_timeout = '10s';

-- 1) As-reported XBRL facts: one row per (filing, taxonomy, tag, unit, period) ------------
CREATE TABLE fund.xbrl_facts (
    xbrl_fact_id     bigint GENERATED ALWAYS AS IDENTITY,
    cik              char(10)     NOT NULL
        CONSTRAINT ck_xbrl_facts_cik CHECK (cik ~ '^[0-9]{10}$'),
    instrument_id    bigint,                      -- NULL until the CIK is registered
    taxonomy         varchar(32)  NOT NULL,
    tag              varchar(256) NOT NULL,
    unit             varchar(64)  NOT NULL,
    value            numeric      NOT NULL,
    period_start     date,                        -- NULL = instant fact
    period_end       date         NOT NULL,
    fiscal_year      smallint,                    -- the FILING's label (fy), not the fact's
    fiscal_period    varchar(8),                  -- the FILING's label (fp)
    form             varchar(16)  NOT NULL,
    accession_no     varchar(32)  NOT NULL,
    filed_on         date         NOT NULL,
    frame            varchar(32),
    accepted_at      timestamptz,                 -- conservative reading (see README)
    accepted_at_raw  varchar(40),
    published_at     timestamptz  NOT NULL,
    knowledge_time   timestamptz  NOT NULL,
    source           varchar(32)  NOT NULL DEFAULT 'sec_edgar',
    source_ts        timestamptz  NOT NULL,
    received_at      timestamptz  NOT NULL,
    raw_ref_id       bigint,
    ingested_at      timestamptz  NOT NULL DEFAULT now(),
    CONSTRAINT pk_xbrl_facts PRIMARY KEY (xbrl_fact_id),
    CONSTRAINT ck_xbrl_facts_period CHECK (period_start IS NULL OR period_start <= period_end),
    CONSTRAINT fk_xbrl_facts_instrument_id_instruments FOREIGN KEY (instrument_id)
        REFERENCES ref.instruments (instrument_id),
    CONSTRAINT fk_xbrl_facts_source_data_sources FOREIGN KEY (source)
        REFERENCES ref.data_sources (code),
    CONSTRAINT fk_xbrl_facts_raw_ref_id_payloads FOREIGN KEY (raw_ref_id)
        REFERENCES raw.payloads (raw_id),
    CONSTRAINT uq_xbrl_facts_version UNIQUE NULLS NOT DISTINCT
        (cik, taxonomy, tag, unit, accession_no, period_start, period_end)
);
CREATE INDEX ix_xbrl_facts_cik_tag_period_end ON fund.xbrl_facts (cik, tag, period_end);
CREATE INDEX ix_xbrl_facts_published_at ON fund.xbrl_facts (published_at);

-- 2) Standardized metric versions (reported or derived), point-in-time ---------------------
CREATE TABLE fund.standardized_facts (
    std_fact_id         bigint GENERATED ALWAYS AS IDENTITY,
    cik                 char(10)     NOT NULL
        CONSTRAINT ck_standardized_facts_cik CHECK (cik ~ '^[0-9]{10}$'),
    instrument_id       bigint,
    metric              varchar(128) NOT NULL,
    period_kind         varchar(16)  NOT NULL
        CONSTRAINT ck_standardized_facts_period_kind
        CHECK (period_kind IN ('INSTANT', 'QUARTER', 'HALF_YEAR', 'NINE_MONTHS', 'ANNUAL')),
    period_start        date,
    period_end          date         NOT NULL,
    fiscal_year         smallint,
    fiscal_quarter      smallint
        CONSTRAINT ck_standardized_facts_fiscal_quarter CHECK (fiscal_quarter BETWEEN 1 AND 4),
    value               numeric      NOT NULL,
    unit                varchar(64)  NOT NULL,
    currency            char(3),
    accession_no        varchar(32)  NOT NULL,
    form                varchar(16)  NOT NULL,
    is_amendment        boolean      NOT NULL,
    filed_on            date         NOT NULL,
    taxonomy            varchar(32)  NOT NULL,
    tag                 varchar(256) NOT NULL,
    alternates          jsonb        NOT NULL DEFAULT '[]'::jsonb,
    derivation          varchar(64)  NOT NULL DEFAULT 'reported',
    xbrl_fact_id        bigint,
    transform_version   varchar(32)  NOT NULL,
    metric_map_version  varchar(32)  NOT NULL,
    accepted_at         timestamptz,
    published_at        timestamptz  NOT NULL,
    knowledge_time      timestamptz  NOT NULL,
    ingested_at         timestamptz  NOT NULL DEFAULT now(),
    CONSTRAINT pk_standardized_facts PRIMARY KEY (std_fact_id),
    CONSTRAINT fk_standardized_facts_instrument_id_instruments FOREIGN KEY (instrument_id)
        REFERENCES ref.instruments (instrument_id),
    CONSTRAINT fk_standardized_facts_xbrl_fact_id_xbrl_facts FOREIGN KEY (xbrl_fact_id)
        REFERENCES fund.xbrl_facts (xbrl_fact_id),
    CONSTRAINT uq_standardized_facts_version UNIQUE NULLS NOT DISTINCT
        (cik, metric, period_kind, period_start, period_end, accession_no, derivation)
);
CREATE INDEX ix_standardized_facts_cik_metric_end ON fund.standardized_facts (cik, metric, period_end);
CREATE INDEX ix_standardized_facts_published_at ON fund.standardized_facts (published_at);

-- 3) Append-only: versions are never updated or deleted (reuses the 0001 function) --------
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON fund.xbrl_facts
    FOR EACH ROW EXECUTE FUNCTION public.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON fund.xbrl_facts
    FOR EACH STATEMENT EXECUTE FUNCTION public.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON fund.standardized_facts
    FOR EACH ROW EXECUTE FUNCTION public.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON fund.standardized_facts
    FOR EACH STATEMENT EXECUTE FUNCTION public.pqp_forbid_modification();

REVOKE ALL ON TABLE fund.xbrl_facts, fund.standardized_facts FROM PUBLIC;
