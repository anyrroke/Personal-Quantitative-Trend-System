"""Phase 9 test fixtures: no network (any socket connect fails), no database, no .env (the API
config is constructed explicitly). Market data come only from SYNTHETIC-TEST-DATA."""

from __future__ import annotations

import socket
import warnings
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any

import argon2
import pytest

from pqp.api.app import create_app
from pqp.api.config import ApiConfig
from pqp.api.container import AppContainer, build_container
from pqp.auth.models import Permission
from pqp.auth.passwords import PasswordService
from pqp.auth.ratelimit import SlidingWindowRateLimiter
from pqp.auth.service import AuthService, create_user
from pqp.auth.store import InMemoryAuthEventLog, InMemorySessionRepository, InMemoryUserRepository
from pqp.services.container import Repositories
from tests.unit.phase9.synthetic import DECISION_TIME

with warnings.catch_warnings():
    warnings.simplefilter("ignore")  # starlette: "use httpx2" notice (not installable here)
    from fastapi.testclient import TestClient

CSRF = {"X-Requested-With": "pqp-web"}
PASSWORD = "correct horse battery staple"
BASE_URL = "https://testserver"  # Secure cookies are only sent over https


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"phase 9 test attempted a network connection: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    yield


def fast_passwords() -> PasswordService:
    """argon2id with low cost parameters (tests only)."""
    return PasswordService(argon2.PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1))


class Clock:
    """Mutable test clock."""

    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


def make_auth(clock: Callable[[], datetime], max_failures: int = 5) -> AuthService:
    return AuthService(
        InMemoryUserRepository(),
        InMemorySessionRepository(),
        InMemoryAuthEventLog(),
        fast_passwords(),
        SlidingWindowRateLimiter(max_failures),
        clock,
    )


def make_container(
    repos: Repositories | None = None,
    config: ApiConfig | None = None,
    clock: Callable[[], datetime] | None = None,
    permissions: frozenset[Permission] = frozenset(Permission),
) -> AppContainer:
    clk = clock or Clock(DECISION_TIME)
    auth = make_auth(clk)
    create_user(auth, "alice", PASSWORD, permissions)
    return build_container(config or ApiConfig(app_env="test"), repos, auth, clk)


def make_client(container: AppContainer, **kw: Any) -> TestClient:
    return TestClient(create_app(container), base_url=BASE_URL, **kw)


def login(client: TestClient, username: str = "alice", password: str = PASSWORD) -> Any:
    r = client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}, headers=CSRF
    )
    assert r.status_code == 200, r.text
    return r


@pytest.fixture
def empty_client() -> TestClient:
    """Runtime-like wiring: every research repository empty (no data source configured)."""
    c = make_client(make_container())
    login(c)
    return c
