"""Phase 5/6/7 -> Phase 8 cross-phase SYNTHETIC-DATA integration tests.

Pure computation on artificial, deterministic data: no network (any socket connect fails the
test), no database (the parent conftest's DB fixtures are never requested), no files written.
These tests verify interfaces between phases; they are NOT real-market validation.
"""

import socket
from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"cross-phase test attempted a network connection: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    yield
