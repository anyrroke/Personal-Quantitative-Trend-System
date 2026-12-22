-- Table privileges (PROPOSAL - NOT APPLIED). Run by the owner (pqp) after migration
-- 0004 and roles.sql; re-runnable (revokes everything from the two roles, then grants
-- exactly the matrix in pqp.storage.privileges). Nothing is granted to PUBLIC.
-- Never granted to pqp_app / pqp_reviewer: TRUNCATE, REFERENCES, TRIGGER, DDL, ownership.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pqp_app')
       OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pqp_reviewer') THEN
        RAISE EXCEPTION 'run roles.sql first' USING ERRCODE = 'undefined_object';
    END IF;
    IF pg_has_role('pqp_app', 'pqp_reviewer', 'MEMBER') OR pg_has_role('pqp', 'pqp_reviewer', 'MEMBER') THEN
        RAISE EXCEPTION 'pqp_app / pqp must not be members of pqp_reviewer'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
END $$;

-- application runtime account
REVOKE ALL ON ALL TABLES IN SCHEMA ref, raw, md, fund, macro, dq, curated FROM pqp_app;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA ref, raw, md, fund, macro, dq, curated FROM pqp_app;
REVOKE ALL ON SCHEMA ref, raw, md, fund, macro, dq, curated FROM pqp_app;
GRANT USAGE ON SCHEMA curated, dq, fund, macro, md, raw, ref TO pqp_app;
GRANT SELECT ON TABLE ref.data_sources TO pqp_app;
GRANT SELECT ON TABLE ref.exchanges TO pqp_app;
GRANT SELECT ON TABLE ref.source_priority TO pqp_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE ref.instruments TO pqp_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE ref.symbol_mappings TO pqp_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE ref.instrument_identifiers TO pqp_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE ref.symbol_history TO pqp_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE ref.listing_periods TO pqp_app;
GRANT SELECT, INSERT, UPDATE ON TABLE ref.instrument_relations TO pqp_app;
GRANT SELECT, INSERT, UPDATE ON TABLE ref.derivative_contracts TO pqp_app;
GRANT SELECT, INSERT, UPDATE ON TABLE ref.watchlists TO pqp_app;
GRANT SELECT, INSERT, UPDATE ON TABLE ref.watchlist_members TO pqp_app;
GRANT SELECT, INSERT, UPDATE ON TABLE ref.corporate_actions TO pqp_app;
GRANT SELECT, INSERT ON TABLE ref.registry_events TO pqp_app;
GRANT SELECT, INSERT ON TABLE raw.payloads TO pqp_app;
GRANT SELECT, INSERT, UPDATE ON TABLE md.bars TO pqp_app;
GRANT SELECT, INSERT ON TABLE md.bar_revisions TO pqp_app;
GRANT SELECT, INSERT, UPDATE ON TABLE md.quotes TO pqp_app;
GRANT SELECT, INSERT, UPDATE ON TABLE md.trades TO pqp_app;
GRANT SELECT, INSERT, UPDATE ON TABLE md.order_book_snapshots TO pqp_app;
GRANT SELECT, INSERT, UPDATE ON TABLE fund.filings TO pqp_app;
GRANT SELECT, INSERT, UPDATE ON TABLE fund.financial_facts TO pqp_app;
GRANT SELECT, INSERT, UPDATE ON TABLE macro.series TO pqp_app;
GRANT SELECT, INSERT, UPDATE ON TABLE macro.observations TO pqp_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE curated.bars TO pqp_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE curated.latest_quotes TO pqp_app;
GRANT SELECT ON TABLE curated.v_bar_admission TO pqp_app;
GRANT SELECT, INSERT ON TABLE dq.provider_status TO pqp_app;
GRANT SELECT, INSERT ON TABLE dq.events TO pqp_app;
GRANT SELECT, INSERT ON TABLE dq.cross_validations TO pqp_app;
GRANT SELECT, INSERT ON TABLE dq.quality_scores TO pqp_app;
GRANT SELECT ON TABLE dq.reviews TO pqp_app;
GRANT SELECT ON TABLE dq.rule_sets TO pqp_app;
GRANT SELECT, INSERT ON TABLE dq.admission_manifests TO pqp_app;
GRANT SELECT ON TABLE dq.maintenance_runs TO pqp_app;
GRANT SELECT ON TABLE dq.status_snapshot_rows TO pqp_app;

-- reviewers (via membership in pqp_reviewer)
REVOKE ALL ON ALL TABLES IN SCHEMA ref, raw, md, fund, macro, dq, curated FROM pqp_reviewer;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA ref, raw, md, fund, macro, dq, curated FROM pqp_reviewer;
REVOKE ALL ON SCHEMA ref, raw, md, fund, macro, dq, curated FROM pqp_reviewer;
GRANT USAGE ON SCHEMA curated, dq, md, ref TO pqp_reviewer;
GRANT SELECT ON TABLE ref.data_sources TO pqp_reviewer;
GRANT SELECT ON TABLE ref.instruments TO pqp_reviewer;
GRANT SELECT ON TABLE md.bars TO pqp_reviewer;
GRANT SELECT ON TABLE dq.events TO pqp_reviewer;
GRANT SELECT ON TABLE dq.rule_sets TO pqp_reviewer;
GRANT SELECT, INSERT ON TABLE dq.reviews TO pqp_reviewer;
GRANT SELECT ON TABLE curated.v_bar_admission TO pqp_reviewer;
