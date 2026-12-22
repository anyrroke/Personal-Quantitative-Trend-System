# ruff: noqa: E501 - SQL text is kept verbatim
"""Generate the migration 0004 proposal (SQL files + self-contained Alembic draft).

Rule-set definitions are rendered from pqp.market_data.quality.rules so the seeded rows can
never drift from the code. Run: uv run python scripts/gen_migration_0004.py
"""

import json
from pathlib import Path

from pqp.market_data.quality.rules import BARS_V1, BARS_V2, rules_to_json
from pqp.storage import privileges as pv
from pqp.storage.locks import MD_BARS_WRITE_LOCK

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "migrations" / "0004"


def lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def jlit(obj: object) -> str:
    return lit(json.dumps(obj, sort_keys=True)) + "::jsonb"


UPGRADE = f"""-- Migration 0004 (PROPOSAL - NOT APPLIED). Phase 3B-F2-1.
-- Revises 0003. Only CREATEs new objects in the existing dq / curated schemas, seeds
-- dq.rule_sets, revokes PUBLIC access on the new objects and adds one statement trigger
-- to md.bars (write-lock guard, section 6). No ALTER / DROP / DELETE / TRUNCATE / CASCADE;
-- no change to existing columns, constraints or data. Constraint names follow the
-- ORM naming convention (pqp.storage.models.base.NAMING_CONVENTION).
-- Role grants are NOT part of the migration: see roles.sql (DBA) and grants.sql (owner).
-- Volume-regression detection needs no schema change (dq.events, details.kind).
-- Shared write lock for md.bars quality writes: pg_advisory_xact_lock({MD_BARS_WRITE_LOCK}).

-- 0) Bounded lock waits (Phase 3B-F2-1): first statement of the migration transaction. Any
-- lock this migration needs (md.bars, ref.instruments, ref.data_sources, ...) is waited for at
-- most 10 s per statement; on timeout the statement fails (55P03) and the WHOLE transaction
-- rolls back, leaving no object behind. SET LOCAL ends with the transaction.
SET LOCAL lock_timeout = '10s';

-- 1) Human reviews of SUSPECT data (append-only) -------------------------------------------
CREATE TABLE dq.reviews (
    review_id     bigint GENERATED ALWAYS AS IDENTITY,
    reviewed_at   timestamptz NOT NULL DEFAULT now(),
    reviewer      varchar(64) NOT NULL DEFAULT session_user,
    instrument_id bigint      NOT NULL,
    source        varchar(32) NOT NULL,
    interval      varchar(32) NOT NULL
        CONSTRAINT ck_reviews_interval CHECK (interval IN ('1m', '5m', '15m', '1h', '1d', '1w', '1mo')),
    adjustment    varchar(32) NOT NULL
        CONSTRAINT ck_reviews_priceadjustment CHECK (adjustment IN ('NONE', 'SPLIT', 'SPLIT_DIVIDEND')),
    bar_from      timestamptz NOT NULL,
    bar_to        timestamptz NOT NULL,
    decision      varchar(32) NOT NULL
        CONSTRAINT ck_reviews_reviewdecision CHECK (decision IN ('CONFIRMED_REAL', 'CONFIRMED_ERROR', 'NEEDS_SECOND_SOURCE')),
    evidence      jsonb       NOT NULL DEFAULT '{{}}'::jsonb,
    note          text,
    CONSTRAINT ck_reviews_range CHECK (bar_to >= bar_from),
    CONSTRAINT ck_reviews_evidence_object CHECK (jsonb_typeof(evidence) = 'object'),
    CONSTRAINT ck_reviews_evidence CHECK (decision <> 'CONFIRMED_REAL' OR evidence <> '{{}}'::jsonb),
    CONSTRAINT pk_reviews PRIMARY KEY (review_id),
    CONSTRAINT fk_reviews_instrument_id_instruments FOREIGN KEY (instrument_id) REFERENCES ref.instruments (instrument_id),
    CONSTRAINT fk_reviews_source_data_sources FOREIGN KEY (source) REFERENCES ref.data_sources (code)
);
CREATE INDEX ix_reviews_series ON dq.reviews (instrument_id, source, interval, adjustment, bar_from, bar_to);

-- Evidence structure + reference integrity + permission (runs as the inserting user).
--   evidence = {{"type": <TYPE>, "reference": <text>, ...}}
--   SECOND_SOURCE      : "source" must exist in ref.data_sources and differ from the review's
--                        source; "observed" must be an object with at least one value
--   REGULATORY_FILING  : "reference" is an SEC accession number NNNNNNNNNN-NN-NNNNNN
--   PRESS_RELEASE      : "reference" is an https:// URL
--   VENDOR_CORRECTION  : "reference" names the vendor notice / ticket
--   MANUAL_NOTE        : only for NEEDS_SECOND_SOURCE
--   CONFIRMED_REAL and CONFIRMED_ERROR require a typed evidence; CONFIRMED_REAL additionally
--   requires the login (session_user) to be a member of role pqp_reviewer and to be the
--   recorded reviewer. If role pqp_reviewer does not exist, CONFIRMED_REAL is refused.
CREATE FUNCTION dq.pqp_validate_review() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    etype text := NEW.evidence ->> 'type';
    eref  text := NEW.evidence ->> 'reference';
BEGIN
    IF NEW.decision IN ('CONFIRMED_REAL', 'CONFIRMED_ERROR') OR NEW.evidence <> '{{}}'::jsonb THEN
        IF etype IS NULL OR etype NOT IN
           ('SECOND_SOURCE', 'REGULATORY_FILING', 'PRESS_RELEASE', 'VENDOR_CORRECTION', 'MANUAL_NOTE') THEN
            RAISE EXCEPTION 'review evidence: unknown or missing type %', etype USING ERRCODE = 'check_violation';
        END IF;
        IF eref IS NULL OR length(btrim(eref)) < 3 OR length(eref) > 500 THEN
            RAISE EXCEPTION 'review evidence: reference must be 3-500 characters' USING ERRCODE = 'check_violation';
        END IF;
        IF etype = 'MANUAL_NOTE' AND NEW.decision <> 'NEEDS_SECOND_SOURCE' THEN
            RAISE EXCEPTION 'review evidence: MANUAL_NOTE cannot support %', NEW.decision USING ERRCODE = 'check_violation';
        END IF;
        IF etype = 'SECOND_SOURCE' THEN
            IF NOT EXISTS (SELECT 1 FROM ref.data_sources d WHERE d.code = NEW.evidence ->> 'source') THEN
                RAISE EXCEPTION 'review evidence: unknown second source %', NEW.evidence ->> 'source'
                    USING ERRCODE = 'foreign_key_violation';
            END IF;
            IF NEW.evidence ->> 'source' = NEW.source THEN
                RAISE EXCEPTION 'review evidence: second source must differ from the reviewed source'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF jsonb_typeof(NEW.evidence -> 'observed') IS DISTINCT FROM 'object'
               OR NEW.evidence -> 'observed' = '{{}}'::jsonb THEN
                RAISE EXCEPTION 'review evidence: SECOND_SOURCE needs non-empty "observed" values'
                    USING ERRCODE = 'check_violation';
            END IF;
        ELSIF etype = 'REGULATORY_FILING' AND eref !~ '^[0-9]{{10}}-[0-9]{{2}}-[0-9]{{6}}$' THEN
            RAISE EXCEPTION 'review evidence: REGULATORY_FILING reference must be an SEC accession number'
                USING ERRCODE = 'check_violation';
        ELSIF etype = 'PRESS_RELEASE' AND eref !~ '^https://' THEN
            RAISE EXCEPTION 'review evidence: PRESS_RELEASE reference must be an https URL'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF NEW.decision = 'CONFIRMED_REAL' THEN
        IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'pqp_reviewer')
           OR NOT pg_catalog.pg_has_role(session_user, 'pqp_reviewer', 'MEMBER') THEN
            RAISE EXCEPTION 'CONFIRMED_REAL requires membership in role pqp_reviewer (login %)', session_user
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF NEW.reviewer <> session_user THEN
            RAISE EXCEPTION 'CONFIRMED_REAL reviewer must be the login (%), got %', session_user, NEW.reviewer
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_10_validate_review BEFORE INSERT ON dq.reviews
    FOR EACH ROW EXECUTE FUNCTION dq.pqp_validate_review();
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON dq.reviews
    FOR EACH ROW EXECUTE FUNCTION public.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON dq.reviews
    FOR EACH STATEMENT EXECUTE FUNCTION public.pqp_forbid_modification();

-- 2) Quality rule set versions --------------------------------------------------------------
-- Definitions are immutable. Lifecycle is one-way: NULL -> activated -> retired.
--   * activated_at can be set once and never changed afterwards;
--   * a retired version is final (never reactivated, retired_at never changed);
--   * at most one active version per kind (partial unique index).
-- No hard-coded timestamps: bars-v1 has no recorded activation (it ran in Phase 3B before
-- this table existed) and is retired at migration time; bars-v2 is activated at migration
-- time. The downgrade checks exactly this seeded state (see downgrade.sql).
CREATE TABLE dq.rule_sets (
    version      varchar(32) NOT NULL,
    kind         varchar(32) NOT NULL,
    description  text        NOT NULL,
    definition   jsonb       NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    activated_at timestamptz,
    retired_at   timestamptz,
    CONSTRAINT ck_rule_sets_dates CHECK (retired_at IS NULL OR activated_at IS NULL OR retired_at >= activated_at),
    CONSTRAINT pk_rule_sets PRIMARY KEY (version)
);
CREATE UNIQUE INDEX uq_rule_sets_one_active ON dq.rule_sets (kind)
    WHERE activated_at IS NOT NULL AND retired_at IS NULL;
CREATE FUNCTION dq.pqp_rule_set_immutable() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_OP = 'DELETE' OR NEW.version <> OLD.version OR NEW.kind <> OLD.kind
       OR NEW.description <> OLD.description OR NEW.definition <> OLD.definition
       OR NEW.created_at <> OLD.created_at THEN
        RAISE EXCEPTION 'dq.rule_sets definitions are immutable (create a new version)'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.retired_at IS NOT NULL AND (NEW.retired_at IS DISTINCT FROM OLD.retired_at
                                       OR NEW.activated_at IS DISTINCT FROM OLD.activated_at) THEN
        RAISE EXCEPTION 'dq.rule_sets: % is retired; a retired version cannot be changed or reactivated', OLD.version
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.activated_at IS NOT NULL AND NEW.activated_at IS DISTINCT FROM OLD.activated_at THEN
        RAISE EXCEPTION 'dq.rule_sets: activated_at of % is already recorded and cannot change', OLD.version
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_rule_sets_immutable BEFORE UPDATE OR DELETE ON dq.rule_sets
    FOR EACH ROW EXECUTE FUNCTION dq.pqp_rule_set_immutable();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON dq.rule_sets
    FOR EACH STATEMENT EXECUTE FUNCTION public.pqp_forbid_modification();
INSERT INTO dq.rule_sets (version, kind, description, definition, activated_at, retired_at) VALUES
    ({lit(BARS_V1.version)}, 'bars', {lit(BARS_V1.description)},
     {jlit(rules_to_json(BARS_V1))},
     NULL, now()),
    ({lit(BARS_V2.version)}, 'bars', {lit(BARS_V2.description)},
     {jlit(rules_to_json(BARS_V2))},
     now(), NULL);

-- 3) Data manifests of strategy / backtest runs (append-only) -------------------------------
CREATE TABLE dq.admission_manifests (
    manifest_id   uuid        NOT NULL,
    created_at    timestamptz NOT NULL,
    purpose       varchar(32) NOT NULL
        CONSTRAINT ck_admission_manifests_purpose
        CHECK (purpose IN ('SIGNAL', 'BACKTEST', 'RESEARCH', 'INTRADAY_RESEARCH', 'DISPLAY')),
    run_ref       varchar(128),
    request       jsonb       NOT NULL,
    used_bars     bigint      NOT NULL,
    excluded_bars bigint      NOT NULL,
    groups        jsonb       NOT NULL,
    CONSTRAINT pk_admission_manifests PRIMARY KEY (manifest_id)
);
CREATE INDEX ix_admission_manifests_created_at ON dq.admission_manifests (created_at);
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON dq.admission_manifests
    FOR EACH ROW EXECUTE FUNCTION public.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON dq.admission_manifests
    FOR EACH STATEMENT EXECUTE FUNCTION public.pqp_forbid_modification();

-- 4) Maintenance runs + status snapshots (append-only; written in the apply transaction) ----
CREATE TABLE dq.maintenance_runs (
    run_id          uuid        NOT NULL,
    operation       varchar(32) NOT NULL
        CONSTRAINT ck_maintenance_runs_maintenanceoperation
        CHECK (operation IN ('APPLY_ADJUSTED_STATUS', 'ROLLBACK_ADJUSTED_STATUS')),
    reverts_run_id  uuid,
    executed_at     timestamptz NOT NULL DEFAULT now(),
    db_user         varchar(64) NOT NULL DEFAULT session_user,
    operator        varchar(64) NOT NULL,
    reason          text        NOT NULL,
    source          varchar(32) NOT NULL,
    rule_version    varchar(32),
    expected        jsonb       NOT NULL DEFAULT '{{}}'::jsonb,
    observed        jsonb       NOT NULL DEFAULT '{{}}'::jsonb,
    snapshot_rows   bigint      NOT NULL,
    snapshot_sha256 char(64)    NOT NULL,
    CONSTRAINT ck_maintenance_runs_reverts
        CHECK ((operation = 'ROLLBACK_ADJUSTED_STATUS') = (reverts_run_id IS NOT NULL)),
    CONSTRAINT pk_maintenance_runs PRIMARY KEY (run_id),
    CONSTRAINT fk_maintenance_runs_reverts_run_id_maintenance_runs FOREIGN KEY (reverts_run_id) REFERENCES dq.maintenance_runs (run_id),
    CONSTRAINT fk_maintenance_runs_source_data_sources FOREIGN KEY (source) REFERENCES ref.data_sources (code),
    CONSTRAINT fk_maintenance_runs_rule_version_rule_sets FOREIGN KEY (rule_version) REFERENCES dq.rule_sets (version)
);
CREATE UNIQUE INDEX uq_maintenance_runs_reverts ON dq.maintenance_runs (reverts_run_id)
    WHERE reverts_run_id IS NOT NULL;
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON dq.maintenance_runs
    FOR EACH ROW EXECUTE FUNCTION public.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON dq.maintenance_runs
    FOR EACH STATEMENT EXECUTE FUNCTION public.pqp_forbid_modification();

CREATE TABLE dq.status_snapshot_rows (
    run_id         uuid        NOT NULL,
    instrument_id  bigint      NOT NULL,
    source         varchar(32) NOT NULL,
    interval       varchar(32) NOT NULL
        CONSTRAINT ck_status_snapshot_rows_interval CHECK (interval IN ('1m', '5m', '15m', '1h', '1d', '1w', '1mo')),
    adjustment     varchar(32) NOT NULL
        CONSTRAINT ck_status_snapshot_rows_priceadjustment CHECK (adjustment IN ('NONE', 'SPLIT', 'SPLIT_DIVIDEND')),
    bar_start_ts   timestamptz NOT NULL,
    quality_status varchar(32) NOT NULL
        CONSTRAINT ck_status_snapshot_rows_qualitystatus CHECK (quality_status IN ('UNCHECKED', 'VALID', 'SUSPECT', 'INVALID')),
    quality_score  smallint,
    updated_at     timestamptz NOT NULL,  -- copied value of md.bars.updated_at (not maintained)
    CONSTRAINT pk_status_snapshot_rows
        PRIMARY KEY (run_id, instrument_id, source, interval, adjustment, bar_start_ts),
    CONSTRAINT fk_status_snapshot_rows_run_id_maintenance_runs FOREIGN KEY (run_id) REFERENCES dq.maintenance_runs (run_id),
    CONSTRAINT fk_status_snapshot_rows_instrument_id_instruments FOREIGN KEY (instrument_id) REFERENCES ref.instruments (instrument_id),
    CONSTRAINT fk_status_snapshot_rows_source_data_sources FOREIGN KEY (source) REFERENCES ref.data_sources (code)
);
CREATE TRIGGER trg_append_only_row BEFORE UPDATE OR DELETE ON dq.status_snapshot_rows
    FOR EACH ROW EXECUTE FUNCTION public.pqp_forbid_modification();
CREATE TRIGGER trg_append_only_truncate BEFORE TRUNCATE ON dq.status_snapshot_rows
    FOR EACH STATEMENT EXECUTE FUNCTION public.pqp_forbid_modification();

-- 5) Admission classification per bar -------------------------------------------------------
-- Must stay identical to pqp.market_data.access.classify (tested exhaustively). Evidence
-- validity is enforced on insert by dq.pqp_validate_review, so the view need not re-check it.
CREATE VIEW curated.v_bar_admission AS
SELECT b.instrument_id, b.source, b.interval, b.adjustment AS price_basis, b.bar_start_ts,
       b.open, b.high, b.low, b.close, b.volume,
       b.quality_status, b.quality_score, b.is_final, b.received_at AS collected_at, b.raw_ref_id,
       rv.decision AS review_decision, rv.reviewer, rv.reviewed_at,
       CASE
           WHEN b.raw_ref_id IS NULL                          THEN 'REJECTED'
           WHEN b.quality_status = 'INVALID'                  THEN 'REJECTED'
           WHEN rv.decision = 'CONFIRMED_ERROR'               THEN 'REJECTED'
           WHEN NOT b.is_final                                THEN 'PROVISIONAL'
           WHEN b.quality_status = 'VALID'                    THEN 'ADMITTED'
           WHEN b.quality_status = 'UNCHECKED'                THEN 'QUARANTINED'
           WHEN rv.decision = 'CONFIRMED_REAL'                THEN 'ADMITTED_REVIEWED'
           ELSE 'QUARANTINED'
       END AS admission,
       CASE
           WHEN b.raw_ref_id IS NULL                          THEN 'no lineage to a raw vendor payload'
           WHEN b.quality_status = 'INVALID'                  THEN 'quality status INVALID'
           WHEN rv.decision = 'CONFIRMED_ERROR'               THEN 'review: confirmed data error'
           WHEN NOT b.is_final                                THEN 'bar not final (still forming)'
           WHEN b.quality_status = 'VALID'                    THEN 'quality status VALID'
           WHEN b.quality_status = 'UNCHECKED'                THEN 'never quality-checked (UNCHECKED)'
           WHEN rv.decision = 'CONFIRMED_REAL'                THEN 'SUSPECT confirmed real by review'
           WHEN rv.decision IS NOT NULL                       THEN 'SUSPECT; review ' || rv.decision
           ELSE 'quality status SUSPECT, not reviewed'
       END AS admission_reason
FROM md.bars b
LEFT JOIN LATERAL (
    SELECT r.decision, r.reviewer, r.reviewed_at
    FROM dq.reviews r
    WHERE r.instrument_id = b.instrument_id AND r.source = b.source AND r.interval = b.interval
      AND r.adjustment = b.adjustment AND b.bar_start_ts BETWEEN r.bar_from AND r.bar_to
    ORDER BY r.reviewed_at DESC, r.review_id DESC
    LIMIT 1
) rv ON true;

-- 6) Database-level write-lock guard on md.bars (Phase 3B-R1.2.1) ---------------------
-- The runtime role needs UPDATE on md.bars (quality statuses), so privileges alone cannot
-- stop a write that skips the shared lock. This statement trigger refuses every INSERT /
-- UPDATE / DELETE / TRUNCATE on md.bars unless THIS backend holds the advisory lock
-- {MD_BARS_WRITE_LOCK} in EXCLUSIVE mode (pg_locks: classid {MD_BARS_WRITE_LOCK >> 32}, objid {MD_BARS_WRITE_LOCK & 0xFFFFFFFF},
-- objsubid 1 = single bigint key; a *_shared lock would let two writers in at once). The only
-- existing object touched by this migration: a new trigger on md.bars (no data change).
-- Catalog objects are schema-qualified and search_path is pinned with pg_temp LAST: an
-- unqualified pg_locks would resolve to a caller's TEMP VIEW pg_locks first (pg_temp is
-- searched before pg_catalog for relations unless listed explicitly) and spoof the check.
CREATE FUNCTION md.pqp_require_bars_write_lock() RETURNS trigger LANGUAGE plpgsql
    SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_locks
                   WHERE locktype = 'advisory' AND mode = 'ExclusiveLock' AND granted
                     AND pid = pg_catalog.pg_backend_pid()
                     AND classid = {MD_BARS_WRITE_LOCK >> 32} AND objid = {MD_BARS_WRITE_LOCK & 0xFFFFFFFF} AND objsubid = 1) THEN
        RAISE EXCEPTION 'md.bars % requires the shared write lock {MD_BARS_WRITE_LOCK} (pg_advisory_xact_lock)', TG_OP
            USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER trg_05_require_write_lock BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON md.bars
    FOR EACH STATEMENT EXECUTE FUNCTION md.pqp_require_bars_write_lock();

-- 7) No implicit access: nothing on the new objects is granted to PUBLIC. Trigger
-- functions are not callable directly and need no EXECUTE to fire.
REVOKE ALL ON TABLE dq.reviews, dq.rule_sets, dq.admission_manifests, dq.maintenance_runs,
    dq.status_snapshot_rows, curated.v_bar_admission FROM PUBLIC;
REVOKE ALL ON FUNCTION dq.pqp_validate_review(), dq.pqp_rule_set_immutable(),
    md.pqp_require_bars_write_lock() FROM PUBLIC;
"""

DOWNGRADE = """-- Migration 0004 downgrade (PROPOSAL - NOT APPLIED). Phase 3B-F2-1.
-- Refuses (before dropping anything) unless 0004 is still in its freshly-seeded state:
--   * dq.reviews / admission_manifests / maintenance_runs / status_snapshot_rows are empty;
--   * dq.rule_sets holds exactly bars-v1 and bars-v2 with their seeded lifecycle
--     (v1: never activated, retired at creation; v2: activated at creation, not retired);
--   * no rule version has been used: no dq.events.details.rule_version and no
--     dq.quality_scores.components.rule_version refers to a version in dq.rule_sets.
-- Those tables are append-only, so once any of this holds the downgrade is deliberately
-- impossible without a separately approved, manual archival procedure.
-- No CASCADE: if anything else depends on these objects, the DROP fails instead.
-- Bounded lock waits (Phase 3B-F2-1): first statement; 10 s per lock wait, then the whole
-- downgrade transaction rolls back (nothing dropped). SET LOCAL ends with the transaction.
SET LOCAL lock_timeout = '10s';

DO $$
DECLARE
    t text;
    has_rows boolean;
BEGIN
    FOREACH t IN ARRAY ARRAY['dq.reviews', 'dq.admission_manifests', 'dq.maintenance_runs',
                             'dq.status_snapshot_rows']
    LOOP
        IF to_regclass(t) IS NOT NULL THEN
            EXECUTE format('SELECT EXISTS (SELECT 1 FROM %s)', t) INTO has_rows;
            IF has_rows THEN
                RAISE EXCEPTION 'downgrade 0004 refused: % contains data', t
                    USING ERRCODE = 'restrict_violation';
            END IF;
        END IF;
    END LOOP;
    IF to_regclass('dq.rule_sets') IS NOT NULL THEN
        EXECUTE $q$SELECT (SELECT count(*) FROM dq.rule_sets) <> 2
                    OR NOT EXISTS (SELECT 1 FROM dq.rule_sets WHERE version = 'bars-v1'
                                   AND activated_at IS NULL AND retired_at = created_at)
                    OR NOT EXISTS (SELECT 1 FROM dq.rule_sets WHERE version = 'bars-v2'
                                   AND activated_at = created_at AND retired_at IS NULL)$q$
            INTO has_rows;
        IF has_rows THEN
            RAISE EXCEPTION 'downgrade 0004 refused: dq.rule_sets history or lifecycle changed since the migration'
                USING ERRCODE = 'restrict_violation';
        END IF;
        EXECUTE $q$SELECT EXISTS (SELECT 1 FROM dq.events e JOIN dq.rule_sets r
                                  ON r.version = e.details ->> 'rule_version')$q$ INTO has_rows;
        IF has_rows THEN
            RAISE EXCEPTION 'downgrade 0004 refused: dq.events reference rule versions in dq.rule_sets'
                USING ERRCODE = 'restrict_violation';
        END IF;
        EXECUTE $q$SELECT EXISTS (SELECT 1 FROM dq.quality_scores q JOIN dq.rule_sets r
                                  ON r.version = q.components ->> 'rule_version')$q$ INTO has_rows;
        IF has_rows THEN
            RAISE EXCEPTION 'downgrade 0004 refused: dq.quality_scores reference rule versions in dq.rule_sets'
                USING ERRCODE = 'restrict_violation';
        END IF;
    END IF;
END $$;

DROP VIEW IF EXISTS curated.v_bar_admission;
DROP TABLE IF EXISTS dq.status_snapshot_rows;
DROP TABLE IF EXISTS dq.maintenance_runs;
DROP TABLE IF EXISTS dq.admission_manifests;
DROP TABLE IF EXISTS dq.rule_sets;
DROP FUNCTION IF EXISTS dq.pqp_rule_set_immutable();
DROP TABLE IF EXISTS dq.reviews;
DROP FUNCTION IF EXISTS dq.pqp_validate_review();
DROP TRIGGER IF EXISTS trg_05_require_write_lock ON md.bars;
DROP FUNCTION IF EXISTS md.pqp_require_bars_write_lock();
"""


def _grant_block(role: str, matrix: dict[str, tuple[str, ...]]) -> str:
    lines = [
        f"REVOKE ALL ON ALL TABLES IN SCHEMA {', '.join(pv.SCHEMAS)} FROM {role};",
        f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {', '.join(pv.SCHEMAS)} FROM {role};",
        f"REVOKE ALL ON SCHEMA {', '.join(pv.SCHEMAS)} FROM {role};",
    ]
    schemas = sorted({name.split(".")[0] for name in matrix})
    lines.append(f"GRANT USAGE ON SCHEMA {', '.join(schemas)} TO {role};")
    for name, privs in matrix.items():
        lines.append(f"GRANT {', '.join(privs)} ON TABLE {name} TO {role};")
    return "\n".join(lines)


def roles_sql(owner: str, app: str, reviewer: str) -> str:
    return f"""-- Roles for migration 0004 (PROPOSAL - NOT APPLIED). Run ONCE by a DBA (superuser or
-- CREATEROLE) on the cluster, BEFORE grants.sql. Passwords are set interactively
-- (\\password), never in this file, the shell history or logs.
--
--   {owner:<13} existing; owns all objects, runs migrations and approved maintenance
--   {app:<13} NEW runtime login for the application (DATABASE_URL after the switch)
--   {reviewer:<13} NEW group role; personal reviewer logins are its members
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{app}') THEN
        CREATE ROLE {app} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{reviewer}') THEN
        CREATE ROLE {reviewer} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
    -- the database this script is run in (pqp in production)
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO {app}, {reviewer}', current_database());
END $$;
-- one personal login per reviewer (example; replace <reviewer>):
--   CREATE ROLE <reviewer> LOGIN IN ROLE {reviewer};
--   \\password <reviewer>
-- Safety checks (must return no rows):
--   SELECT r.rolname FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid
--     JOIN pg_roles r ON r.oid = m.member
--    WHERE g.rolname = '{reviewer}' AND r.rolname IN ('{owner}', '{app}');
"""


def grants_sql(owner: str, app: str, reviewer: str) -> str:
    return f"""-- Table privileges (PROPOSAL - NOT APPLIED). Run by the owner ({owner}) after migration
-- 0004 and roles.sql; re-runnable (revokes everything from the two roles, then grants
-- exactly the matrix in pqp.storage.privileges). Nothing is granted to PUBLIC.
-- Never granted to {app} / {reviewer}: TRUNCATE, REFERENCES, TRIGGER, DDL, ownership.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{app}')
       OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{reviewer}') THEN
        RAISE EXCEPTION 'run roles.sql first' USING ERRCODE = 'undefined_object';
    END IF;
    IF pg_has_role('{app}', '{reviewer}', 'MEMBER') OR pg_has_role('{owner}', '{reviewer}', 'MEMBER') THEN
        RAISE EXCEPTION '{app} / {owner} must not be members of {reviewer}'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
END $$;

-- application runtime account
{_grant_block(app, pv.APP_PRIVILEGES)}

-- reviewers (via membership in {reviewer})
{_grant_block(reviewer, pv.REVIEWER_PRIVILEGES)}
"""


def revoke_sql(owner: str, app: str, reviewer: str) -> str:
    """Exact inverse of grants.sql + the CONNECT part of roles.sql (Phase 3B-F2-2a). Run by
    the owner in every database where grants.sql was run, BEFORE `DROP ROLE` (which a DBA
    runs only after the residue check below returns no rows). It never drops objects
    (no DROP OWNED) and never touches PUBLIC or any other role."""
    schemas = ", ".join(pv.SCHEMAS)
    who = f"{app}, {reviewer}"
    return f"""-- Revoke the runtime / reviewer privileges (PROPOSAL - NOT APPLIED). Run by the owner
-- ({owner}) in the database where grants.sql was run; inverse of grants.sql and of the
-- CONNECT grant in roles.sql. Re-runnable; drops nothing; does not touch PUBLIC.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{app}')
       OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{reviewer}') THEN
        RAISE EXCEPTION 'roles {app} / {reviewer} do not exist' USING ERRCODE = 'undefined_object';
    END IF;
END $$;
REVOKE ALL ON ALL TABLES IN SCHEMA {schemas} FROM {who};
REVOKE ALL ON ALL SEQUENCES IN SCHEMA {schemas} FROM {who};
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA {schemas} FROM {who};
REVOKE ALL ON SCHEMA {schemas} FROM {who};
DO $$
BEGIN
    EXECUTE format('REVOKE ALL ON DATABASE %I FROM {app}, {reviewer}', current_database());
END $$;
-- Residue check before DROP ROLE (as superuser; must return no rows in ANY database):
--   SELECT d.datname, s.classid::regclass, s.deptype FROM pg_shdepend s
--     LEFT JOIN pg_database d ON d.oid = s.dbid
--    WHERE s.refobjid IN (SELECT oid FROM pg_roles WHERE rolname IN ('{app}', '{reviewer}'));
--   SELECT * FROM pg_auth_members m JOIN pg_roles r ON r.oid IN (m.roleid, m.member)
--    WHERE r.rolname IN ('{app}', '{reviewer}');
-- then: DROP ROLE {app}; DROP ROLE {reviewer};   (never DROP OWNED)
"""


ROLES = roles_sql(pv.OWNER, pv.APP, pv.REVIEWER)
GRANTS = grants_sql(pv.OWNER, pv.APP, pv.REVIEWER)
REVOKE = revoke_sql(pv.OWNER, pv.APP, pv.REVIEWER)

DRAFT = f'''"""reviews, rule sets, admission manifests, maintenance snapshots  (DRAFT - NOT ACTIVE)

Generated by scripts/gen_migration_0004.py from the reviewed SQL in docs/migrations/0004.
The SQL is embedded (not read from docs at run time), so an applied revision can never change.

To activate after approval:
  1. copy to alembic/versions/0004_reviews_rules_admission.py
  2. add ORM models for the new dq tables (so `alembic check` stays clean)
  3. extend the trigger-coverage unit test with the new append-only tables

Revision ID: 0004
Revises: 0003
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE_SQL = {json.dumps(UPGRADE)}

DOWNGRADE_SQL = {json.dumps(DOWNGRADE)}


def _run(sql: str) -> None:
    # Raw DBAPI cursor on Alembic's connection: same transaction (transactional DDL); no
    # parameter parsing, because the SQL contains literal '%' characters.
    with op.get_bind().connection.dbapi_connection.cursor() as cur:
        cur.execute(sql)


def upgrade() -> None:
    _run(UPGRADE_SQL)


def downgrade() -> None:
    _run(DOWNGRADE_SQL)
'''

if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "upgrade.sql").write_text(UPGRADE)
    (OUT / "downgrade.sql").write_text(DOWNGRADE)
    (OUT / "roles.sql").write_text(ROLES)
    (OUT / "grants.sql").write_text(GRANTS)
    (OUT / "revoke.sql").write_text(REVOKE)
    (OUT / "0004_reviews_rules_admission.py.draft").write_text(DRAFT)
    print("generated", *(p.name for p in sorted(OUT.iterdir())))
