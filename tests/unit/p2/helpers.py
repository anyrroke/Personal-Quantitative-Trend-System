"""Shared helpers for the P2 tests (SYNTHETIC data only; fake credentials never real)."""

import asyncio
from collections.abc import Coroutine
from datetime import UTC, datetime
from typing import Any, TypeVar

import httpx
from pydantic import SecretStr

from pqp.core.config import Settings
from pqp.market_data.providers.fred import FredProvider
from pqp.market_data.providers.sec_edgar import SecEdgarProvider
from tests.fakes.sec_fred import Router

T = TypeVar("T")
FAKE_AGENT = "ZZ-test-agent test@example.invalid"
FAKE_KEY = "ZZTESTKEY0000"
RETRIEVED = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)


def run(coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def settings(agent: str | None = FAKE_AGENT, key: str | None = FAKE_KEY) -> Settings:
    return Settings(_env_file=None, sec_user_agent=agent,  # type: ignore[call-arg]
                    fred_api_key=SecretStr(key) if key else None)  # fmt: skip


def sec(
    router: Router | None = None, agent: str | None = FAKE_AGENT
) -> tuple[SecEdgarProvider, Router]:
    router = router or Router()
    p = SecEdgarProvider(settings(agent=agent), transport=httpx.MockTransport(router),
                         clock=lambda: RETRIEVED)  # fmt: skip
    return p, router


def fred(router: Router | None = None, key: str | None = FAKE_KEY) -> tuple[FredProvider, Router]:
    router = router or Router()
    p = FredProvider(settings(key=key), transport=httpx.MockTransport(router),
                     clock=lambda: RETRIEVED)  # fmt: skip
    return p, router
