"""FastAPI application factory (entry layer: no business logic, no SQL, no providers)."""

from __future__ import annotations

import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from pqp import __version__
from pqp.api import errors
from pqp.api.container import AppContainer
from pqp.api.middleware import RequestContextMiddleware, SecurityHeadersMiddleware
from pqp.api.routers import (
    actions,
    auth,
    coordination,
    cta,
    discover,
    live,
    portfolio_risk,
    research,
    riskmodel,
    sentiment,
    stock_valuation,
    ws,
)
from pqp.api.routers import broker as market_on_demand
from pqp.api.routers import codes as search_codes
from pqp.api.routers import edge as stock_page
from pqp.auth.store import IN_MEMORY_NON_PRODUCTION
from pqp.core.errors import ConfigurationError

PREFIX = "/api/v1"
log = logging.getLogger(__name__)


class _Counter:
    """Thread-safe gauge (active WebSocket connections)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.value = 0

    def add(self, n: int) -> None:
        with self._lock:
            self.value += n


def create_app(container: AppContainer) -> FastAPI:
    cfg = container.config
    if cfg.app_env == "prod" and container.auth.store_kind == IN_MEMORY_NON_PRODUCTION:
        raise ConfigurationError(
            "refusing to start: the in-memory auth store is not production authentication "
            "(APP_ENV=prod needs a persistent auth store)"
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        for start in container.on_startup_async:  # e.g. the live data hub (real providers)
            await start()
        yield
        for stop in container.on_shutdown_async:  # stop collection before releasing resources
            try:
                await stop()
            except Exception as exc:  # never block shutdown on a cleanup failure
                log.warning("async shutdown hook failed: %s", type(exc).__name__)
        # graceful shutdown (SIGTERM): uvicorn has stopped accepting connections and finished the
        # in-flight requests (--timeout-graceful-shutdown); then the draining flag is set (any
        # late readiness probe answers 503) and resources (DB pool) are released
        app.state.draining.set()
        for hook in container.on_shutdown:
            try:
                hook()
            except Exception as exc:  # never block shutdown on a cleanup failure
                log.warning("shutdown hook failed: %s", type(exc).__name__)
        log.info("shutdown complete")

    app = FastAPI(
        lifespan=lifespan,
        title="PersonalQuantPlatform Research API",
        version=__version__,
        description="Research / read-only API contract v1. Nothing places, changes or cancels "
        "orders or touches a broker or an account.",
        # not served: the schema is published as audit evidence, not to anonymous callers
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
    )
    app.state.container = container
    app.state.run_slots = threading.BoundedSemaphore(cfg.run_concurrency)
    app.state.draining = threading.Event()
    app.state.ws_connections = _Counter()
    errors.install(app)
    app.add_middleware(
        RequestContextMiddleware,
        timeout_seconds=cfg.request_timeout_seconds,
        max_body_bytes=cfg.max_body_bytes,
    )
    # added LAST = outermost: also covers responses produced by RequestContextMiddleware
    # (CSRF 403, body-size 413, timeout 504)
    app.add_middleware(SecurityHeadersMiddleware)
    app.include_router(research.public, prefix=PREFIX)
    app.include_router(auth.router, prefix=PREFIX)
    app.include_router(research.router, prefix=PREFIX)
    app.include_router(actions.router, prefix=PREFIX)
    app.include_router(live.router, prefix=PREFIX)
    app.include_router(discover.router, prefix=PREFIX)
    app.include_router(riskmodel.router, prefix=PREFIX)
    app.include_router(stock_page.router, prefix=PREFIX)
    app.include_router(cta.router, prefix=PREFIX)
    app.include_router(sentiment.router, prefix=PREFIX)
    app.include_router(search_codes.router, prefix=PREFIX)
    app.include_router(market_on_demand.router, prefix=PREFIX)
    app.include_router(stock_valuation.router, prefix=PREFIX)
    app.include_router(portfolio_risk.router, prefix=PREFIX)
    app.include_router(coordination.router, prefix=PREFIX)
    app.include_router(ws.router, prefix=PREFIX)
    return app
