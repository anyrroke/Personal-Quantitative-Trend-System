-- app_0001 downgrade (PROPOSAL)
DROP TABLE IF EXISTS app.schema_version;
DROP TABLE IF EXISTS app.backtest_runs;
DROP TABLE IF EXISTS app.jobs;
DROP TABLE IF EXISTS app.reports;
DROP TABLE IF EXISTS auth.events;
DROP TABLE IF EXISTS auth.tokens;
DROP TABLE IF EXISTS auth.session_families;
DROP TABLE IF EXISTS auth.users;
DROP FUNCTION IF EXISTS auth.pqp_forbid_modification();
DROP SCHEMA IF EXISTS app;
DROP SCHEMA IF EXISTS auth;
