-- Migration 0005 downgrade (PROPOSAL - NOT APPLIED).
-- Refuses unless both tables are empty (they are append-only: once data exists, a downgrade
-- needs a separately approved archival procedure). No CASCADE.
SET LOCAL lock_timeout = '10s';

DO $$
DECLARE
    t text;
    has_rows boolean;
BEGIN
    FOREACH t IN ARRAY ARRAY['fund.standardized_facts', 'fund.xbrl_facts']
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

DROP TABLE fund.standardized_facts;
DROP TABLE fund.xbrl_facts;
