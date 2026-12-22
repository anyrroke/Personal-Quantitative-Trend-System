"""Composition root for the long-running local web application (Phase 10-L).

An entry layer like pqp.cli: it chooses the persistent wiring (isolated application database:
PostgreSQL auth store + owner-scoped records) when PQP_API_APP_DATABASE_URL is configured, and
otherwise the in-memory wiring of pqp.api (development / tests only). Business logic stays in
pqp.services; pqp.api never imports storage or database drivers.

    uv run uvicorn pqp.runtime.server:app --host 127.0.0.1 --port 8000 --no-proxy-headers
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import timedelta
from typing import Any

from pqp.api.config import ApiConfig
from pqp.api.container import AppContainer, build_container
from pqp.auth.models import Permission
from pqp.auth.passwords import PasswordService
from pqp.auth.ratelimit import SlidingWindowRateLimiter
from pqp.auth.service import AuthService, add_user_with_hash
from pqp.core.errors import ConfigurationError
from pqp.services.container import Clock, Repositories, empty_repositories, utc_now

log = logging.getLogger(__name__)


def build_persistent_container(
    config: ApiConfig,
    repos: Repositories | None = None,
    clock: Clock = utc_now,
    *,
    startup: bool = True,
) -> AppContainer:
    """Persistent auth + records on the isolated application database (must be initialised
    with `python -m pqp.ops.appdb init` first - nothing is migrated implicitly)."""
    if config.app_database_url is None:
        raise ConfigurationError("PQP_API_APP_DATABASE_URL is not configured")
    from pqp.ops.appdb import AppDbError, app_engine, current_revision  # lazy: DB driver
    from pqp.persistence.auth_store import PgAuthEventLog, PgSessionRepository, PgUserRepository
    from pqp.persistence.records import (
        PgBacktestRunRepository,
        PgJobRepository,
        PgReportRepository,
        PgRetentionStore,
    )
    from pqp.storage.app_models import APP_REVISION

    try:
        if not config.app_database_name:
            raise AppDbError("PQP_API_APP_DATABASE_NAME (expected application database) not set")
        engine = app_engine(
            config.app_database_url.get_secret_value(),
            allow_container=config.app_database_allow_container_host,
            expected_database=config.app_database_name,
        )
        rev = current_revision(engine)
    except AppDbError as exc:
        raise ConfigurationError(f"application database: {exc}") from exc
    except Exception as exc:  # connection failures: never echo the URL
        raise ConfigurationError(
            f"application database unavailable ({type(exc).__name__})"
        ) from exc
    if rev != APP_REVISION:
        raise ConfigurationError(
            "application database is not initialised (run: python -m pqp.ops.appdb init)"
        )
    auth = AuthService(
        PgUserRepository(engine),
        PgSessionRepository(engine),
        PgAuthEventLog(engine),
        PasswordService(),
        SlidingWindowRateLimiter(
            config.login_max_failures,
            timedelta(seconds=config.login_window_seconds),
            config.login_max_failures_per_user,
        ),
        clock,
        timedelta(seconds=config.access_ttl_seconds),
        timedelta(seconds=config.refresh_ttl_seconds),
    )
    if (
        config.bootstrap_username
        and config.bootstrap_password_hash is not None
        and auth.users.get_by_username(config.bootstrap_username) is None
    ):  # provisioned once; an existing account is never overwritten
        add_user_with_hash(
            auth,
            config.bootstrap_username,
            config.bootstrap_password_hash.get_secret_value(),
            frozenset(Permission(p) for p in config.bootstrap_permissions),
        )
        log.info("bootstrap user provisioned in the application database")
    hub = _live_hub(clock, engine) if startup else None
    # R9-4: with live sources, the research services read the hub's real collected data
    base = repos or _research_repositories(hub)
    persistent = replace(
        base,
        reports=PgReportRepository(engine),
        jobs=PgJobRepository(engine),
        backtest_runs=PgBacktestRunRepository(engine),
        retention_store=PgRetentionStore(engine),
    )

    def database_probe() -> tuple[bool, str]:
        try:
            with engine.connect() as conn:
                conn.exec_driver_sql("SELECT 1")
            return True, "application database reachable"
        except Exception as exc:  # never the URL
            return False, f"application database unreachable ({type(exc).__name__})"

    container = build_container(
        config,
        persistent,
        auth,
        clock,
        probes={"application_database": database_probe},
        on_shutdown=(engine.dispose,),
        **_hub_wiring(hub),
    )
    # Single-process deployment (one uvicorn worker, scripts/pqp-start.sh): at start-up EVERY job
    # still QUEUED / RUNNING belongs to a previous, lost process -> FAILED, never re-run (P1-1).
    if not startup:  # tooling (e.g. the retention command) while the server may be running
        return container
    stale = container.services.maintenance.recover_after_restart(timedelta(0))
    if stale:
        log.warning("start-up recovery: %d unfinished job(s) marked FAILED", stale)
    # Retention (P9R-14 / review P1-2): applied at every start (and via python -m pqp.ops.retention)
    purged = container.services.maintenance.purge_all()
    removed = sum(p.reports + p.jobs + p.runs for p in purged)
    if removed:
        log.info("retention: removed %d expired item(s) across %d owner(s)", removed, len(purged))
    families, toks = auth.purge_dead_sessions()  # P10-05: expired families only; events kept
    if families:
        log.info("auth: removed %d dead session famil(ies) and %d token(s)", families, toks)
    return container


def build_runtime_container(config: ApiConfig, clock: Clock = utc_now) -> AppContainer:
    if config.app_database_url is not None:
        return build_persistent_container(config, clock=clock)
    if config.app_env == "prod":
        raise ConfigurationError("APP_ENV=prod requires PQP_API_APP_DATABASE_URL (persistent auth)")
    log.warning("no application database configured: IN-MEMORY auth and records (non-production)")
    hub = _live_hub(clock)
    return build_container(config, _research_repositories(hub), clock=clock, **_hub_wiring(hub))


def _live_hub(clock: Clock, app_engine: Any = None) -> Any:
    """Real providers ONLY when PQP_DATA_SOURCES names them (default: none -> no live data);
    durable ingestion state only with PQP_INGESTION_MODE=persistent (needs the app database)."""
    from pqp.core.config import get_settings
    from pqp.runtime.data_sources import build_live_hub

    return build_live_hub(get_settings(), clock=clock, app_engine=app_engine)


def _research_repositories(hub: Any) -> Repositories:
    if hub is None or getattr(hub, "bars_source", None) is None:
        return empty_repositories()  # no live price source: nothing to show, nothing fabricated
    from pqp.services.live_repositories import live_research_repositories

    return live_research_repositories(hub)


def _hub_wiring(hub: Any) -> dict[str, Any]:
    from pqp.runtime.discovery import discovery_wiring  # search + research hints (hint-v1)

    extra = discovery_wiring(hub)
    if hub is None:
        return extra
    return {"ingestion": hub.monitor, "live": hub, "on_startup_async": (hub.start,),
            "on_shutdown_async": (hub.stop,), **extra}  # fmt: skip
