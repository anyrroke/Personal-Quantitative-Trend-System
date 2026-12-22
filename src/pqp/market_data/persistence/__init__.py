"""PostgreSQL repositories for Phase 3D-P (schema `ingest` of the LOCAL application database).

Repositories only: the realtime engine / orchestrator depend on the protocols in
pqp.market_data.realtime (TaskStore, RestartLedger, HealthEventSink) and on
pqp.market_data.news.store.NewsRepository - never on SQL (static test)."""
