"""Integration fixtures. Only ever touch TEST_DATABASE_URL, never DATABASE_URL."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, create_engine, make_url, text
from sqlalchemy.orm import Session

from pqp.core.config import get_settings
from pqp.storage import create_db_engine
from pqp.storage.models import SCHEMAS

ROOT = Path(__file__).resolve().parents[2]


def _test_db_url() -> str:
    settings = get_settings()
    if missing := settings.missing("test_database_url"):
        pytest.skip(f"integration DB not configured: set {', '.join(missing)} in .env")
    assert settings.test_database_url is not None
    url = settings.test_database_url.get_secret_value()
    db_name = make_url(url).database or ""
    if not db_name.endswith("_test"):
        pytest.fail(f"refusing to run: test database name {db_name!r} must end with '_test'")
    if settings.database_url and make_url(settings.database_url.get_secret_value()) == make_url(
        url
    ):
        pytest.fail("refusing to run: TEST_DATABASE_URL equals DATABASE_URL")
    if settings.migration_database_url and make_url(
        settings.migration_database_url.get_secret_value()
    ) == make_url(url):
        pytest.fail("refusing to run: TEST_DATABASE_URL equals MIGRATION_DATABASE_URL")
    return url


def alembic_config(url: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.attributes["url"] = url
    cfg.attributes["configure_logger"] = False
    return cfg


def reset_database(engine: Engine) -> None:
    with engine.begin() as conn:
        for schema in SCHEMAS:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        conn.execute(text("DROP TABLE IF EXISTS public.alembic_version"))
        conn.execute(text("DROP FUNCTION IF EXISTS public.pqp_set_updated_at()"))
        conn.execute(text("DROP FUNCTION IF EXISTS public.pqp_forbid_modification()"))


@pytest.fixture(scope="session")
def test_db_url() -> str:
    return _test_db_url()


@pytest.fixture(scope="session")
def migrated_engine(test_db_url: str) -> Iterator[Engine]:
    """Fresh database migrated to head once per test session."""
    engine = create_db_engine(test_db_url)
    reset_database(engine)
    command.upgrade(alembic_config(test_db_url), "head")
    yield engine
    engine.dispose()


@pytest.fixture
def conn(migrated_engine: Engine) -> Iterator[Connection]:
    """Connection inside a transaction that is always rolled back."""
    with migrated_engine.connect() as connection:
        trans = connection.begin()
        try:
            yield connection
        finally:
            trans.rollback()


@pytest.fixture
def session(conn: Connection) -> Iterator[Session]:
    """ORM session joined to the rolled-back test transaction (commits become savepoints)."""
    s = Session(bind=conn, join_transaction_mode="create_savepoint")
    try:
        yield s
    finally:
        s.close()


@pytest.fixture(scope="session")
def su_engine() -> Iterator[Engine]:
    s = get_settings()
    if s.test_superuser_url is None:
        pytest.skip("set TEST_SUPERUSER_URL to run role-permission tests")
    url = s.test_superuser_url.get_secret_value()
    if not (make_url(url).database or "").endswith("_test"):
        pytest.fail("TEST_SUPERUSER_URL must point at a *_test database")
    engine = create_engine(url, connect_args={"options": "-c timezone=UTC"})
    yield engine
    engine.dispose()


@pytest.fixture
def su(su_engine: Engine) -> Iterator[Connection]:
    """Superuser connection in a transaction that is ALWAYS rolled back."""
    with su_engine.connect() as c:
        tx = c.begin()
        try:
            yield c
        finally:
            tx.rollback()
