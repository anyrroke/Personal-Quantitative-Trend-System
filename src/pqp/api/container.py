"""Application container (wiring of services + auth) and the runtime builder."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from pqp.api.config import ApiConfig
from pqp.auth.models import Permission
from pqp.auth.passwords import PasswordService
from pqp.auth.ratelimit import SlidingWindowRateLimiter
from pqp.auth.service import AuthService, add_user_with_hash
from pqp.auth.store import InMemoryAuthEventLog, InMemorySessionRepository, InMemoryUserRepository
from pqp.services.container import (
    Clock,
    Probe,
    Repositories,
    ServiceContainer,
    build_services,
    empty_repositories,
    utc_now,
)
from pqp.services.repositories import RetentionPolicy

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AppContainer:
    config: ApiConfig
    services: ServiceContainer
    auth: AuthService
    on_shutdown: tuple[Callable[[], None], ...] = ()  # e.g. release database connections
    # async hooks run in the server's event loop (live data hub start / graceful stop)
    on_startup_async: tuple[Callable[[], Awaitable[None]], ...] = ()
    on_shutdown_async: tuple[Callable[[], Awaitable[None]], ...] = ()


def build_container(
    config: ApiConfig,
    repos: Repositories | None = None,
    auth: AuthService | None = None,
    clock: Clock = utc_now,
    retention: RetentionPolicy | None = None,
    probes: Mapping[str, Probe] | None = None,
    on_shutdown: tuple[Callable[[], None], ...] = (),
    *,
    ingestion: Any = None,
    live: Any = None,
    on_startup_async: tuple[Callable[[], Awaitable[None]], ...] = (),
    on_shutdown_async: tuple[Callable[[], Awaitable[None]], ...] = (),
    search: Any = None,
    adhoc_bars: Any = None,
    hint_use_valuation: bool = False,
    risk_closes: Any = None,
    risk_symbols: Any = (),
    sentiment_sources: Any = None,
    ff_factors: Any = None,
    broker_backend: Any = None,
    financials: Any = None,
) -> AppContainer:
    """Wiring: empty repositories (no data source) and, unless the composition root
    (pqp.runtime) passes persistent stores, the in-memory auth store."""
    if auth is None:
        auth = AuthService(
            InMemoryUserRepository(),
            InMemorySessionRepository(),
            InMemoryAuthEventLog(),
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
        if config.bootstrap_username and config.bootstrap_password_hash is not None:
            add_user_with_hash(
                auth,
                config.bootstrap_username,
                config.bootstrap_password_hash.get_secret_value(),
                frozenset(Permission(p) for p in config.bootstrap_permissions),
            )
            log.info("bootstrap user provisioned (in-memory, non-production)")
    services = build_services(
        repos or empty_repositories(),
        auth_store=auth.store_kind,
        clock=clock,
        retention=retention
        or RetentionPolicy(config.retention_max_age_days, config.retention_max_items_per_owner),
        probes=probes,
        stale_job_after=timedelta(minutes=config.stale_job_minutes),
        ingestion=ingestion,
        live=live,
        search=search,
        adhoc_bars=adhoc_bars,
        hint_use_valuation=hint_use_valuation,
        risk_closes=risk_closes,
        risk_symbols=risk_symbols,
        sentiment_sources=sentiment_sources,
        ff_factors=ff_factors,
        broker_backend=broker_backend,
        financials=financials,
    )
    return AppContainer(config, services, auth, on_shutdown, on_startup_async, on_shutdown_async)
