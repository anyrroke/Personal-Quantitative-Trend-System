"""Auth domain: users, permissions, token records, audit events.

There is NO trading permission: login grants research viewing / running only. Live trading
authorisation (CLAUDE.md 10.5) is a separate future module and never reuses these sessions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class Permission(StrEnum):
    RESEARCH_READ = "research:read"
    RESEARCH_RUN = "research:run"


ALL_PERMISSIONS = frozenset(Permission)


class TokenKind(StrEnum):
    ACCESS = "ACCESS"
    REFRESH = "REFRESH"


@dataclass(frozen=True, slots=True)
class User:
    id: str
    username: str
    password_hash: str = field(repr=False)
    permissions: frozenset[Permission]
    created_at: datetime
    disabled: bool = False


@dataclass(frozen=True, slots=True)
class Principal:
    """An authenticated caller (from a valid access token)."""

    user_id: str
    username: str
    permissions: frozenset[Permission]
    family_id: str

    def can(self, permission: Permission) -> bool:
        return permission in self.permissions


@dataclass(frozen=True, slots=True)
class SessionFamily:
    """One login: every access / refresh token issued by its refresh rotations."""

    id: str
    user_id: str
    created_at: datetime
    revoked_at: datetime | None = None
    revoke_reason: str | None = None


@dataclass(frozen=True, slots=True)
class TokenRecord:
    """Only the SHA-256 digest of a token is stored - never the token itself."""

    digest: str = field(repr=False)
    kind: TokenKind
    family_id: str
    user_id: str
    issued_at: datetime
    expires_at: datetime
    used_at: datetime | None = None  # refresh tokens: set once, on rotation


@dataclass(frozen=True, slots=True)
class AuthEvent:
    """Append-only audit record. Never contains a password or a full token."""

    ts: datetime
    kind: str
    username: str | None = None
    user_id: str | None = None
    client: str | None = None
    family_id: str | None = None
    token_hint: str | None = None  # short hash prefix of the token involved
    detail: str = ""
