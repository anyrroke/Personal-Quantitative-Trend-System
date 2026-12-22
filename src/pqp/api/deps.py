"""Request dependencies: container access, cookie authentication, permission checks."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Query, Request
from pydantic import AwareDatetime

from pqp.api.container import AppContainer
from pqp.api.errors import ApiError
from pqp.auth.models import Permission, Principal
from pqp.services.paging import DEFAULT_LIMIT, MAX_LIMIT, PageRequest

ACCESS_COOKIE = "pqp_access"
REFRESH_COOKIE = "pqp_refresh"


def container(request: Request) -> AppContainer:
    c = request.app.state.container
    assert isinstance(c, AppContainer)
    return c


Container = Annotated[AppContainer, Depends(container)]


def principal(request: Request, c: Container) -> Principal:
    p = c.auth.authenticate(request.cookies.get(ACCESS_COOKIE))
    if p is None:
        raise ApiError(401, "not authenticated")
    return p


def _require(permission: Permission):  # type: ignore[no-untyped-def]
    def dep(p: Annotated[Principal, Depends(principal)]) -> Principal:
        if not p.can(permission):
            raise ApiError(403, f"permission {permission.value} required")
        return p

    return dep


def _run_slot(request: Request) -> Iterator[None]:
    """Bound concurrent research:run work. A timed-out synchronous handler keeps its slot until
    it really finishes, so abandoned work cannot pile up: when saturated -> 429."""
    slots = request.app.state.run_slots
    if not slots.acquire(blocking=False):
        raise ApiError(429, "too many concurrent research runs, try again later")
    try:
        yield
    finally:
        slots.release()


def _runner(
    p: Annotated[Principal, Depends(_require(Permission.RESEARCH_RUN))],
    _: Annotated[None, Depends(_run_slot)],
) -> Principal:
    return p


Reader = Annotated[Principal, Depends(_require(Permission.RESEARCH_READ))]
Runner = Annotated[Principal, Depends(_runner)]


def page_request(
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
) -> PageRequest:
    return PageRequest(limit, cursor)


Paging = Annotated[PageRequest, Depends(page_request)]
AsOf = Annotated[
    AwareDatetime | None, Query(description="timezone-aware ISO-8601 decision time; default now")
]
