"""Phase 10-L fixtures. Database tests use a THROW-AWAY PostgreSQL cluster (pqp.ops.ephemeral_pg):
created with initdb in a private temp directory, Unix socket only, removed afterwards. They
never connect to `pqp` or `pqp_test`."""

from __future__ import annotations

import secrets
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine

from pqp.ops import appdb
from pqp.ops.ephemeral_pg import EphemeralPostgres, binaries_available


@pytest.fixture(scope="session")
def pg_cluster() -> Iterator[EphemeralPostgres]:
    if not binaries_available():
        pytest.skip("PostgreSQL server binaries (initdb / pg_ctl) are not installed")
    pg = EphemeralPostgres().start()
    try:
        yield pg
    finally:
        pg.stop()


@pytest.fixture
def app_db(pg_cluster: EphemeralPostgres) -> Iterator[tuple[EphemeralPostgres, str]]:
    """A fresh, empty database in the throw-away cluster (not yet migrated) and its URL."""
    name = f"pqp_app_{secrets.token_hex(4)}"
    pg_cluster.psql(f'CREATE DATABASE "{name}"', database="postgres")
    url = pg_cluster.url.replace(f"/{pg_cluster.database}?", f"/{name}?")
    try:
        yield pg_cluster, url
    finally:
        pg_cluster.psql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)', database="postgres")


@pytest.fixture
def engine(app_db: tuple[EphemeralPostgres, str]) -> Iterator[Engine]:
    """A migrated (app_0001) application database engine."""
    e = appdb.app_engine(app_db[1])
    appdb.init(e)
    try:
        yield e
    finally:
        e.dispose()
