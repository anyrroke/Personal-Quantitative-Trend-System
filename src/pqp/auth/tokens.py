"""Opaque random tokens. Only SHA-256 digests are stored; logs show a short hash prefix."""

from __future__ import annotations

import hashlib
import secrets

TOKEN_BYTES = 32
HINT_LENGTH = 8


def new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def hint(token: str | None) -> str | None:
    """Short prefix of the token's SHA-256 (safe to log: not the token, not reversible)."""
    return None if not token else digest(token)[:HINT_LENGTH]
