-- Revoke the runtime / reviewer privileges (PROPOSAL - NOT APPLIED). Run by the owner
-- (pqp) in the database where grants.sql was run; inverse of grants.sql and of the
-- CONNECT grant in roles.sql. Re-runnable; drops nothing; does not touch PUBLIC.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pqp_app')
       OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pqp_reviewer') THEN
        RAISE EXCEPTION 'roles pqp_app / pqp_reviewer do not exist' USING ERRCODE = 'undefined_object';
    END IF;
END $$;
REVOKE ALL ON ALL TABLES IN SCHEMA ref, raw, md, fund, macro, dq, curated FROM pqp_app, pqp_reviewer;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA ref, raw, md, fund, macro, dq, curated FROM pqp_app, pqp_reviewer;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA ref, raw, md, fund, macro, dq, curated FROM pqp_app, pqp_reviewer;
REVOKE ALL ON SCHEMA ref, raw, md, fund, macro, dq, curated FROM pqp_app, pqp_reviewer;
DO $$
BEGIN
    EXECUTE format('REVOKE ALL ON DATABASE %I FROM pqp_app, pqp_reviewer', current_database());
END $$;
-- Residue check before DROP ROLE (as superuser; must return no rows in ANY database):
--   SELECT d.datname, s.classid::regclass, s.deptype FROM pg_shdepend s
--     LEFT JOIN pg_database d ON d.oid = s.dbid
--    WHERE s.refobjid IN (SELECT oid FROM pg_roles WHERE rolname IN ('pqp_app', 'pqp_reviewer'));
--   SELECT * FROM pg_auth_members m JOIN pg_roles r ON r.oid IN (m.roleid, m.member)
--    WHERE r.rolname IN ('pqp_app', 'pqp_reviewer');
-- then: DROP ROLE pqp_app; DROP ROLE pqp_reviewer;   (never DROP OWNED)
