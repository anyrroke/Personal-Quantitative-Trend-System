"""PostgreSQL implementations of the auth and services repository interfaces (WP10-3).

Adapter layer: it may import pqp.auth (models / protocols), pqp.services (records / protocols)
and pqp.storage.app_models; nothing below it imports this package, and pqp.api loads it lazily,
only when an application database is configured."""

POSTGRESQL_PERSISTENT = "POSTGRESQL_PERSISTENT"
