"""Password hashing: argon2id (argon2-cffi) by default; bcrypt hashes are still VERIFIED (legacy)
and re-hashed to argon2id on the next successful login."""

from __future__ import annotations

import argon2
import bcrypt
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

MAX_PASSWORD_LENGTH = 1024  # bytes; bounds the hashing cost of a single request
_BCRYPT_PREFIXES = ("$2a$", "$2b$", "$2y$")


class PasswordService:
    def __init__(self, hasher: argon2.PasswordHasher | None = None) -> None:
        self._ph = hasher or argon2.PasswordHasher(type=argon2.Type.ID)
        if self._ph.type is not argon2.Type.ID:
            raise ValueError("password hasher must use argon2id")
        self._dummy = self._ph.hash("pqp-dummy-password-for-timing")

    def hash(self, password: str) -> str:
        if not password or len(password.encode()) > MAX_PASSWORD_LENGTH:
            raise ValueError("password must be 1..1024 bytes")
        return self._ph.hash(password)

    def verify(self, stored: str, password: str) -> bool:
        if not password or len(password.encode()) > MAX_PASSWORD_LENGTH:
            return False
        if stored.startswith("$argon2"):
            try:
                return self._ph.verify(stored, password)
            except (VerifyMismatchError, VerificationError, InvalidHashError):
                return False
        if stored.startswith(_BCRYPT_PREFIXES):
            try:
                return bcrypt.checkpw(password.encode(), stored.encode())
            except ValueError:  # e.g. > 72 bytes or a malformed hash
                return False
        return False

    def needs_rehash(self, stored: str) -> bool:
        if not stored.startswith("$argon2id$"):
            return True
        try:
            return self._ph.check_needs_rehash(stored)
        except InvalidHashError:
            return True

    def dummy_verify(self, password: str) -> None:
        """Spend the same work for an unknown user (no username enumeration by timing)."""
        self.verify(self._dummy, password or "x")
