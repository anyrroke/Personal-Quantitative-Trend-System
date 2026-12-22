"""Alembic environment.

URL resolution: `config.attributes["url"]` (tests / code) > `-x db=test` (TEST_DATABASE_URL)
> MIGRATION_DATABASE_URL (the owner login). DATABASE_URL (the runtime role) is never used,
and every connection goes through the owner guard (pqp.storage.db.owner_engine).

Tables whose ORM model carries `info={"pending_revision": "<rev>"}` belong to a migration
that is still a proposal (docs/migrations/<rev>/). They are compared only when that
revision exists in the script directory, so `alembic check` stays meaningful both before
and after the proposal is activated.
"""

from logging.config import fileConfig
from typing import Any

from alembic import context
from alembic.script import ScriptDirectory
from sqlalchemy import Engine

from pqp.core.config import get_settings
from pqp.storage.db import migration_database_url, owner_engine
from pqp.storage.models import SCHEMAS, Base

config = context.config
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata

PENDING = {
    (t.schema, t.name): str(t.info["pending_revision"])
    for t in target_metadata.tables.values()
    if "pending_revision" in t.info
}
AVAILABLE = {s.revision for s in ScriptDirectory.from_config(config).walk_revisions()}


def _url() -> str:
    if url := config.attributes.get("url"):
        return str(url)
    x_args = context.get_x_argument(as_dictionary=True)
    if x_args.get("db") == "test":
        # `alembic -x db=test ...` targets TEST_DATABASE_URL without putting it on the CLI.
        settings = get_settings()
        settings.require("Test database", "test_database_url")
        assert settings.test_database_url is not None
        return settings.test_database_url.get_secret_value()
    return migration_database_url()


def _include_object(
    obj: Any, name: str | None, type_: str, reflected: bool, compare_to: Any
) -> bool:
    # Only manage our own schemas; ignore anything else in the database.
    if type_ == "table":
        if obj.schema not in SCHEMAS:
            return False
        pending = PENDING.get((obj.schema, name))
        return pending is None or pending in AVAILABLE
    return True


def _configure(**kwargs: Any) -> None:
    context.configure(
        target_metadata=target_metadata,
        include_schemas=True,
        include_object=_include_object,
        compare_type=True,
        compare_server_default=True,
        **kwargs,
    )


def run_migrations_offline() -> None:
    _configure(url=_url(), literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = config.attributes.get("connection")
    if connectable is None:
        engine: Engine = owner_engine(url=_url())
        with engine.connect() as connection:
            _configure(connection=connection)
            with context.begin_transaction():
                context.run_migrations()
        engine.dispose()
    else:
        _configure(connection=connectable)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
