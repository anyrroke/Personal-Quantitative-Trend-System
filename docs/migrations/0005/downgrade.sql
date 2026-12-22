-- Migration 0005 v2 downgrade (PROPOSAL - NOT APPLIED).
-- Refuses unless EVERY 0005 table is empty (they are append-only: once data exists, a
-- downgrade needs a separately approved archival procedure). No CASCADE: tables are dropped
-- children first, so a foreign key from an unexpected object makes the downgrade fail.
SET LOCAL lock_timeout = '10s';

DO $$
DECLARE
    t text;
    has_rows boolean;
BEGIN
    FOREACH t IN ARRAY ARRAY['fund.fact_conflicts', 'fund.standardized_facts',
                             'fund.filing_publication_events', 'macro.observation_conflicts',
                             'fund.xbrl_facts']
    LOOP
        IF to_regclass(t) IS NOT NULL THEN
            EXECUTE format('SELECT EXISTS (SELECT 1 FROM %s)', t) INTO has_rows;
            IF has_rows THEN
                RAISE EXCEPTION 'downgrade 0005 refused: % contains data', t
                    USING ERRCODE = 'restrict_violation';
            END IF;
        END IF;
    END LOOP;
END $$;

DROP TABLE fund.fact_conflicts;
DROP TABLE fund.standardized_facts;
DROP TABLE fund.filing_publication_events;
DROP TABLE macro.observation_conflicts;
DROP TABLE fund.xbrl_facts;
