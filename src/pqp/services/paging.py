"""Limit + opaque cursor pagination (limit 1..200, default 50)."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TypeVar

from pqp.services.errors import InvalidRequestError
from pqp.services.result import PageInfo

T = TypeVar("T")
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
_PREFIX = "pqp1:"


@dataclass(frozen=True, slots=True)
class PageRequest:
    limit: int = DEFAULT_LIMIT
    cursor: str | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.limit, int)
            or isinstance(self.limit, bool)
            or not (1 <= self.limit <= MAX_LIMIT)
        ):
            raise InvalidRequestError(f"limit must be an integer in 1..{MAX_LIMIT}")


def encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(f"{_PREFIX}{offset}".encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> int:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise InvalidRequestError("invalid cursor") from None
    digits = raw[len(_PREFIX) :]
    if not raw.startswith(_PREFIX) or not (digits.isascii() and digits.isdecimal()):
        raise InvalidRequestError("invalid cursor")
    return int(raw[len(_PREFIX) :])


def paginate(items: Sequence[T], page: PageRequest) -> tuple[list[T], PageInfo]:
    start = decode_cursor(page.cursor) if page.cursor else 0
    if start > len(items):
        raise InvalidRequestError("invalid cursor")
    chunk = list(items[start : start + page.limit])
    nxt = start + page.limit
    return chunk, PageInfo(page.limit, encode_cursor(nxt) if nxt < len(items) else None)
