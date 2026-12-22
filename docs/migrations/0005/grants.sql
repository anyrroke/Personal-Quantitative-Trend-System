-- Table privileges for 0005 v2 (PROPOSAL - NOT APPLIED). Run by the owner (pqp) after
-- migration 0005 AND after 0004's roles.sql / grants.sql. Append-only for the runtime
-- account: SELECT + INSERT only. Nothing is granted to PUBLIC.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pqp_app') THEN
        RAISE EXCEPTION 'run 0004 roles.sql first' USING ERRCODE = 'undefined_object';
    END IF;
END $$;

REVOKE ALL ON TABLE fund.xbrl_facts, fund.filing_publication_events, fund.fact_conflicts,
    fund.standardized_facts, macro.observation_conflicts FROM pqp_app;
GRANT SELECT, INSERT ON TABLE fund.xbrl_facts, fund.filing_publication_events,
    fund.fact_conflicts, fund.standardized_facts, macro.observation_conflicts TO pqp_app;
