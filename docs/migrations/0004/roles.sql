-- Roles for migration 0004 (PROPOSAL - NOT APPLIED). Run ONCE by a DBA (superuser or
-- CREATEROLE) on the cluster, BEFORE grants.sql. Passwords are set interactively
-- (\password), never in this file, the shell history or logs.
--
--   pqp           existing; owns all objects, runs migrations and approved maintenance
--   pqp_app       NEW runtime login for the application (DATABASE_URL after the switch)
--   pqp_reviewer  NEW group role; personal reviewer logins are its members
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pqp_app') THEN
        CREATE ROLE pqp_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pqp_reviewer') THEN
        CREATE ROLE pqp_reviewer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
    -- the database this script is run in (pqp in production)
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO pqp_app, pqp_reviewer', current_database());
END $$;
-- one personal login per reviewer (example; replace <reviewer>):
--   CREATE ROLE <reviewer> LOGIN IN ROLE pqp_reviewer;
--   \password <reviewer>
-- Safety checks (must return no rows):
--   SELECT r.rolname FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid
--     JOIN pg_roles r ON r.oid = m.member
--    WHERE g.rolname = 'pqp_reviewer' AND r.rolname IN ('pqp', 'pqp_app');
