-- Migration 0005 v2 (PROPOSAL - NOT APPLIED). Phase P2 R3, option A (revised plan section 3).
-- Revises 0004 (itself still a proposal, frozen). Cannot be applied before 0004.
-- Only CREATEs five new append-only tables (fund x4, macro x1) and revokes PUBLIC access.
-- No ALTER / DROP / DELETE / TRUNCATE / CASCADE; no change to existing tables or data.
-- Publication times live in fund.filing_publication_events (one row per observed publication
-- of a filing; the effective time is max(published_at) of the events recorded by known_at).
-- Value conflicts are rows, never updates. FRED vintages stay in macro.observations.
-- Role grants are NOT part of the migration: see grants.sql (owner, after 0004 roles.sql).
SET LOCAL lock_timeout = '10s';

-- 1) As-reported XBRL facts: one row per fact_key (filing, taxonomy, tag, unit, period) ----
CREATE TABLE fund.xbrl_facts (
    xbrl_fact_id     bigint GENERATED ALWAYS AS IDENTITY,
    fact_key         char(64)     NOT NULL,       -- xbrl-fact-key-v1 (pqp.core.models.pit)
    cik              char(10)     NOT NULL
        CONSTRAINT ck_xbrl_facts_cik CHECK (cik ~ '^[0-9]{10}$'),
    instrument_id    bigint,                      -- NULL until the CIK is registered
    taxonomy         varchar(32)  NOT NULL,
    tag              varchar(256) NOT NULL,
    unit             varchar(64)  NOT NULL,
    value            numeric      NOT NULL,       -- exact as reported (scale kept)
    period_start     date,                        -- NULL = instant fact
    period_end       date         NOT NULL,
    fiscal_year      smallint,                    -- the FILING's label (fy), not the fact's
    fiscal_period    varchar(8),                  -- the FILING's label (fp)
    form             varchar(16)  NOT NULL,
    accession_no     varchar(32)  NOT NULL,
    filed_on         date         NOT NULL,
    frame            varchar(32),
    knowledge_time   timestamptz  NOT NULL,
    source           varchar(32)  NOT NULL DEFAULT 'sec_edgar',
    source_ts        timestamptz  NOT NULL,
    received_at      timestamptz  NOT NULL,
    raw_ref_id       bigint,
    ingested_at      timestamptz  NOT NULL DEFAULT now(),
    CONSTRAINT pk_xbrl_facts PRIMARY KEY (xbrl_fact_id),
    CONSTRAINT uq_xbrl_facts_fact_key UNIQUE (fact_key),
    CONSTRAINT ck_xbrl_facts_fact_key CHECK (fact_key ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_xbrl_facts_period CHECK (period_start IS NULL OR period_start <= period_end),
    CONSTRAINT fk_xbrl_facts_instrument_id_instruments FOREIGN KEY (instrument_id)
        REFERENCES ref.instruments (instrument_id),
    CONSTRAINT fk_xbrl_facts_source_data_sources FOREIGN KEY (source)
        REFERENCES ref.data_sources (code),
    CONSTRAINT fk_xbrl_facts_raw_ref_id_payloads FOREIGN KEY (raw_ref_id)
        REFERENCES raw.payloads (raw_id),
    CONSTRAINT uq_xbrl_facts_natural UNIQUE NULLS NOT DISTINCT
        (cik, taxonomy, tag, unit, accession_no, period_start, period_end)
);
CREATE INDEX ix_xbrl_facts_cik_tag_period_end ON fund.xbrl_facts (cik, tag, period_end);
CREATE INDEX ix_xbrl_facts_accession_no ON fund.xbrl_facts (accession_no);

-- 2) Publication observations of filings (append-only events) -----------------------------
CREATE TABLE fund.filing_publication_events (
    event_id         bigint GENERATED ALWAYS AS IDENTITY,
    cik              char(10)     NOT NULL
        CONSTRAINT ck_filing_publication_events_cik CHECK (cik ~ '^[0-9]{10}$'),
    accession_no     varchar(32)  NOT NULL,
    published_at     timestamptz  NOT NULL,
    accepted_at      timestamptz,                 -- conservative reading of acceptance time
    accepted_at_raw  varchar(40),
    basis            varchar(32)  NOT NULL
        CONSTRAINT ck_filing_publication_events_basis CHECK (basis IN (
            'ACCEPTANCE_CONSERVATIVE', 'FILING_DATE_END_OF_DAY', 'MANUAL_REVIEW')),
    rule_version     varchar(32)  NOT NULL,       -- e.g. sec-pub-v1
    reason           text         NOT NULL DEFAULT '',
    raw_ref_id       bigint,
    recorded_at      timestamptz  NOT NULL DEFAULT now(),
    CONSTRAINT pk_filing_publication_events PRIMARY KEY (event_id),
    CONSTRAINT uq_filing_publication_events_observation
        UNIQUE (accession_no, published_at, basis),
    CONSTRAINT fk_filing_publication_events_raw_ref_id_payloads FOREIGN KEY (raw_ref_id)
        REFERENCES raw.payloads (raw_id)
);
CREATE INDEX ix_filing_publication_events_accession_recorded
    ON fund.filing_publication_events (accession_no, recorded_at);

-- 3) Value conflicts of as-reported facts ------------------------------------------------
CREATE TABLE fund.fact_conflicts (
    conflict_id          bigint GENERATED ALWAYS AS IDENTITY,
    fact_key             char(64)     NOT NULL,
    observed_value       numeric      NOT NULL,
    observed_raw_ref_id  bigint,
    recorded_at          timestamptz  NOT NULL DEFAULT now(),
    CONSTRAINT pk_fact_conflicts PRIMARY KEY (conflict_id),
    CONSTRAINT uq_fact_conflicts_observation UNIQUE (fact_key, observed_value),
    CONSTRAINT fk_fact_conflicts_fact_key_xbrl_facts FOREIGN KEY (fact_key)
        REFERENCES fund.xbrl_facts (fact_key),
    CONSTRAINT fk_fact_conflicts_observed_raw_ref_id_payloads FOREIGN KEY (observed_raw_ref_id)
        REFERENCES raw.payloads (raw_id)
);

-- 4) Standardized metric values: DIRECTLY REPORTED values only (derived = query time) -----
CREATE TABLE fund.standardized_facts (
    std_fact_id         bigint GENERATED ALWAYS AS IDENTITY,
    std_key             char(64)     NOT NULL,    -- sha256(fact_key|metric|transform|map)
    xbrl_fact_id        bigint       NOT NULL,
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
    value               numeric      NOT NULL,    -- snapshot of the source fact's value
    unit                varchar(64)  NOT NULL,
    currency            char(3),
    alternates          jsonb        NOT NULL DEFAULT '[]'::jsonb,  -- fact keys of alternates
    transform_version   varchar(32)  NOT NULL,
    metric_map_version  varchar(32)  NOT NULL,
    knowledge_time      timestamptz  NOT NULL DEFAULT now(),
    ingested_at         timestamptz  NOT NULL DEFAULT now(),
    CONSTRAINT pk_standardized_facts PRIMARY KEY (std_fact_id),
    CONSTRAINT uq_standardized_facts_std_key UNIQUE (std_key),
    CONSTRAINT ck_standardized_facts_std_key CHECK (std_key ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_standardized_facts_alternates CHECK (jsonb_typeof(alternates) = 'array'),
    CONSTRAINT fk_standardized_facts_xbrl_fact_id_xbrl_facts FOREIGN KEY (xbrl_fact_id)
        REFERENCES fund.xbrl_facts (xbrl_fact_id),
    CONSTRAINT fk_standardized_facts_instrument_id_instruments FOREIGN KEY (instrument_id)
        REFERENCES ref.instruments (instrument_id),
    CONSTRAINT uq_standardized_facts_version
        UNIQUE (xbrl_fact_id, metric, transform_version, metric_map_version)
);
CREATE INDEX ix_standardized_facts_cik_metric_end ON fund.standardized_facts (cik, metric, period_end);

-- 5) FRED value conflicts (another value for the same series / date / vintage) ------------
CREATE TABLE macro.observation_conflicts (
    conflict_id         bigint GENERATED ALWAYS AS IDENTITY,
    series_pk           bigint       NOT NULL,
    observation_date    date         NOT NULL,
    vintage_date        date         NOT NULL,
    observed_value      numeric,                  -- NULL = reported as missing
    observed_raw_value  varchar(64),
    raw_ref_id          bigint,
    recorded_at         timestamptz  NOT NULL DEFAULT now(),
    CONSTRAINT pk_observation_conflicts PRIMARY KEY (conflict_id),
    CONSTRAINT uq_observation_conflicts_observation UNIQUE NULLS NOT DISTINCT
        (series_pk, observation_date, vintage_date, observed_value),
    CONSTRAINT fk_observation_conflicts_series_pk_series FOREIGN KEY (series_pk)
        REFERENCES macro.series (series_pk),
    CONSTRAINT fk_observation_conflicts_raw_ref_id_payloads FOREIGN KEY (raw_ref_id)
        REFERENCES raw.payloads (raw_id)
);

-- 6) Append-only: rows are never updated or deleted (reuses the 0001 function) -----------
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON fund.xbrl_facts
    FOR EACH ROW EXECUTE FUNCTION public.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON fund.xbrl_facts
    FOR EACH STATEMENT EXECUTE FUNCTION public.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON fund.filing_publication_events
    FOR EACH ROW EXECUTE FUNCTION public.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON fund.filing_publication_events
    FOR EACH STATEMENT EXECUTE FUNCTION public.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON fund.fact_conflicts
    FOR EACH ROW EXECUTE FUNCTION public.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON fund.fact_conflicts
    FOR EACH STATEMENT EXECUTE FUNCTION public.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON fund.standardized_facts
    FOR EACH ROW EXECUTE FUNCTION public.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON fund.standardized_facts
    FOR EACH STATEMENT EXECUTE FUNCTION public.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON macro.observation_conflicts
    FOR EACH ROW EXECUTE FUNCTION public.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON macro.observation_conflicts
    FOR EACH STATEMENT EXECUTE FUNCTION public.pqp_forbid_modification();

REVOKE ALL ON TABLE fund.xbrl_facts, fund.filing_publication_events, fund.fact_conflicts,
    fund.standardized_facts, macro.observation_conflicts FROM PUBLIC;
