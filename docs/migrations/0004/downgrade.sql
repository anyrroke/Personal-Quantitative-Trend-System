-- Migration 0004 downgrade (PROPOSAL - NOT APPLIED). Phase 3B-F2-1.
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
