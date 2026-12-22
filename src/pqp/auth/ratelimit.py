"""Login rate limiting behind an interface: sliding windows per (username, client) AND per
username alone, so rotating the client address (or a spoofed X-Forwarded-For) cannot bypass it.

`acquire` is atomic (check and record under one lock) - concurrent attempts cannot all pass a
check before any failure is recorded. Checking never creates entries; expired keys are evicted.
"""

from __future__ import annotations

import threading
import unicodedata
from collections import deque
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Protocol

SWEEP_EVERY = 256


class LoginRateLimiter(Protocol):
    def try_attempt(self, username: str, client: str | None, now: datetime) -> bool:
        """Atomically record a login attempt; False (nothing recorded) when over a limit."""
        ...

    def succeeded(self, username: str, client: str | None) -> None:
        """A successful login: forget this client's attempts, refund the per-user one."""
        ...


def canonical_username(username: str) -> str:
    """NFKC, invisible format characters removed, stripped, case-folded: full-width 'ALICE',
    ' alice ', 'alice' + zero-width space and 'ALICE' are one account (lookup and limits)."""
    text = unicodedata.normalize("NFKC", username)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return text.strip().casefold()


def client_key(username: str, client: str | None) -> str:
    return f"uc|{canonical_username(username)}|{client or 'unknown'}"


def user_key(username: str) -> str:
    return f"u|{canonical_username(username)}"


class SlidingWindowRateLimiter:
    """In-process sliding windows (attempts within `window`)."""

    def __init__(
        self,
        max_failures: int = 5,
        window: timedelta = timedelta(minutes=15),
        max_per_user: int | None = None,
    ) -> None:
        if max_failures < 1:
            raise ValueError("max_failures must be >= 1")
        self.max_per_client = max_failures
        self.max_per_user = max_per_user if max_per_user is not None else 3 * max_failures
        self._window = window
        self._lock = threading.Lock()
        self._hits: dict[str, deque[datetime]] = {}
        self._calls = 0

    def _count(self, key: str, now: datetime) -> int:
        q = self._hits.get(key)
        if q is None:
            return 0
        while q and q[0] <= now - self._window:
            q.popleft()
        if not q:
            del self._hits[key]
            return 0
        return len(q)

    def _sweep(self, now: datetime) -> None:
        for key in list(self._hits):
            self._count(key, now)

    def acquire(self, keys: Sequence[tuple[str, int]], now: datetime) -> bool:
        with self._lock:
            self._calls += 1
            if self._calls % SWEEP_EVERY == 0:
                self._sweep(now)
            if any(self._count(k, now) >= cap for k, cap in keys):
                return False
            for k, _ in keys:
                self._hits.setdefault(k, deque()).append(now)
            return True

    def release(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)

    def refund(self, key: str) -> None:
        with self._lock:
            q = self._hits.get(key)
            if q:
                q.pop()
                if not q:
                    del self._hits[key]

    def try_attempt(self, username: str, client: str | None, now: datetime) -> bool:
        keys = [
            (client_key(username, client), self.max_per_client),
            (user_key(username), self.max_per_user),
        ]
        return self.acquire(keys, now)

    def succeeded(self, username: str, client: str | None) -> None:
        self.release(client_key(username, client))
        self.refund(user_key(username))

    def tracked_keys(self) -> int:
        with self._lock:
            return len(self._hits)
