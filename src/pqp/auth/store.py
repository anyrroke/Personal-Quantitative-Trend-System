"""Auth repositories (interfaces) and in-memory implementations.

The in-memory store is NOT production authentication: it is lost on restart and not shared
between processes. The persistent PostgreSQL implementation is pqp.persistence.auth_store
(WP10-3, isolated application database; migration proposal app_0001). The API refuses to start
with the in-memory store when APP_ENV=prod.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from typing import Protocol

from pqp.auth.models import AuthEvent, SessionFamily, TokenRecord, User
from pqp.auth.ratelimit import canonical_username

IN_MEMORY_NON_PRODUCTION = "IN_MEMORY_NON_PRODUCTION"


class UserRepository(Protocol):
    kind: str

    def add(self, user: User) -> None: ...
    def get(self, user_id: str) -> User | None: ...
    def get_by_username(self, username: str) -> User | None: ...
    def set_password_hash(self, user_id: str, password_hash: str) -> None: ...
    def set_disabled(self, user_id: str, disabled: bool) -> None: ...


class SessionRepository(Protocol):
    kind: str

    def add_family(self, family: SessionFamily) -> None: ...
    def get_family(self, family_id: str) -> SessionFamily | None: ...
    def revoke_family(self, family_id: str, at: datetime, reason: str) -> None: ...
    def add_token(self, token: TokenRecord) -> None: ...
    def get_token(self, digest: str) -> TokenRecord | None: ...
    def mark_used(self, digest: str, at: datetime) -> bool:
        """Atomically mark a refresh token used; False if it was already used."""
        ...

    def purge_dead_families(self, cutoff: datetime) -> tuple[int, int]:
        """Atomically delete every session family (and its tokens) that is dead: created at or
        before `cutoff` and with no token expiring after `cutoff`. A family with any token
        still valid after `cutoff` is kept whole - including its used refresh tokens, which
        refresh-reuse detection needs. Returns (families, tokens) deleted."""
        ...


class AuthEventLog(Protocol):
    """Append-only: no update or delete operation exists."""

    def append(self, event: AuthEvent) -> None: ...
    def list(self) -> Sequence[AuthEvent]: ...


def normalize_username(username: str) -> str:
    return canonical_username(username)


class InMemoryUserRepository:
    kind = IN_MEMORY_NON_PRODUCTION

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_id: dict[str, User] = {}

    def add(self, user: User) -> None:
        with self._lock:
            name = normalize_username(user.username)
            if any(normalize_username(u.username) == name for u in self._by_id.values()):
                raise ValueError("username already exists")
            self._by_id[user.id] = user

    def get(self, user_id: str) -> User | None:
        with self._lock:
            return self._by_id.get(user_id)

    def get_by_username(self, username: str) -> User | None:
        name = normalize_username(username)
        with self._lock:
            return next(
                (u for u in self._by_id.values() if normalize_username(u.username) == name), None
            )

    def set_password_hash(self, user_id: str, password_hash: str) -> None:
        with self._lock:
            u = self._by_id[user_id]
            self._by_id[user_id] = replace(u, password_hash=password_hash)

    def set_disabled(self, user_id: str, disabled: bool) -> None:
        with self._lock:
            u = self._by_id[user_id]
            self._by_id[user_id] = replace(u, disabled=disabled)


class InMemorySessionRepository:
    kind = IN_MEMORY_NON_PRODUCTION

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._families: dict[str, SessionFamily] = {}
        self._tokens: dict[str, TokenRecord] = {}

    def add_family(self, family: SessionFamily) -> None:
        with self._lock:
            self._families[family.id] = family

    def get_family(self, family_id: str) -> SessionFamily | None:
        with self._lock:
            return self._families.get(family_id)

    def revoke_family(self, family_id: str, at: datetime, reason: str) -> None:
        with self._lock:
            f = self._families.get(family_id)
            if f is not None and f.revoked_at is None:
                self._families[family_id] = replace(f, revoked_at=at, revoke_reason=reason)

    def add_token(self, token: TokenRecord) -> None:
        with self._lock:
            self._tokens[token.digest] = token

    def get_token(self, digest: str) -> TokenRecord | None:
        with self._lock:
            return self._tokens.get(digest)

    def mark_used(self, digest: str, at: datetime) -> bool:
        with self._lock:
            t = self._tokens.get(digest)
            if t is None or t.used_at is not None:
                return False
            self._tokens[digest] = replace(t, used_at=at)
            return True

    def purge_dead_families(self, cutoff: datetime) -> tuple[int, int]:
        with self._lock:
            alive = {t.family_id for t in self._tokens.values() if t.expires_at > cutoff}
            dead = {
                f.id
                for f in self._families.values()
                if f.created_at <= cutoff and f.id not in alive
            }
            doomed = [d for d, t in self._tokens.items() if t.family_id in dead]
            for d in doomed:
                del self._tokens[d]
            for f in dead:
                del self._families[f]
            return len(dead), len(doomed)


class InMemoryAuthEventLog:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: list[AuthEvent] = []

    def append(self, event: AuthEvent) -> None:
        with self._lock:
            self._events.append(event)

    def list(self) -> Sequence[AuthEvent]:
        with self._lock:
            return tuple(self._events)
