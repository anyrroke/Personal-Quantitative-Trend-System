"""Decision-time (as_of) validation shared by every service.

A client may ask about the past, never about the future: an as_of after the server clock would
make a still-running bar look final (its period close <= the claimed as_of) - look-ahead. Such a
request is rejected (400 VALIDATION_ERROR), never clamped silently."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime

from pqp.services.errors import InvalidRequestError

Clock = Callable[[], datetime]


def resolve_as_of(as_of: datetime | None, clock: Clock) -> datetime:
    now = clock()
    if as_of is None:
        return now
    if as_of.utcoffset() is None:
        raise InvalidRequestError("as_of must be timezone-aware")
    if as_of > now:
        raise InvalidRequestError("as_of must not be in the future")
    return as_of


def check_not_future(d: date, clock: Clock, name: str) -> None:
    if d > clock().date():
        raise InvalidRequestError(f"{name} must not be in the future")
