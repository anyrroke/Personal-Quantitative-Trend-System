"""Authentication service: login, access-token check, refresh rotation with reuse detection,
logout. Tokens are opaque random strings; only their SHA-256 digests are stored. Logs and audit
events carry a short hash prefix of a token at most - never a password or a full token."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from pqp.auth.models import (
    AuthEvent,
    Permission,
    Principal,
    SessionFamily,
    TokenKind,
    TokenRecord,
    User,
)
from pqp.auth.passwords import PasswordService
from pqp.auth.ratelimit import LoginRateLimiter, SlidingWindowRateLimiter
from pqp.auth.store import (
    AuthEventLog,
    InMemoryAuthEventLog,
    InMemorySessionRepository,
    InMemoryUserRepository,
    SessionRepository,
    UserRepository,
)
from pqp.auth.tokens import digest, hint, new_token

log = logging.getLogger(__name__)
Clock = Callable[[], datetime]
ACCESS_TTL = timedelta(minutes=10)
REFRESH_TTL = timedelta(days=7)


def utc_now() -> datetime:
    return datetime.now(UTC)


class AuthError(Exception):
    """code: INVALID_CREDENTIALS / RATE_LIMITED / INVALID_REFRESH / REFRESH_REUSED"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class IssuedSession:
    principal: Principal
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    access_expires_at: datetime
    refresh_expires_at: datetime


class AuthService:
    def __init__(
        self,
        users: UserRepository,
        sessions: SessionRepository,
        events: AuthEventLog,
        passwords: PasswordService,
        limiter: LoginRateLimiter,
        clock: Clock = utc_now,
        access_ttl: timedelta = ACCESS_TTL,
        refresh_ttl: timedelta = REFRESH_TTL,
    ) -> None:
        self.users, self.sessions, self.events = users, sessions, events
        self.passwords, self._limiter, self._clock = passwords, limiter, clock
        self.access_ttl, self.refresh_ttl = access_ttl, refresh_ttl

    @property
    def store_kind(self) -> str:
        return self.users.kind

    def _audit(self, kind: str, **kw: str | None) -> None:
        self.events.append(AuthEvent(self._clock(), kind, **kw))  # type: ignore[arg-type]

    def _principal(self, user: User, family_id: str) -> Principal:
        return Principal(user.id, user.username, frozenset(user.permissions), family_id)

    def _issue(self, user: User, family_id: str) -> IssuedSession:
        now = self._clock()
        access, refresh = new_token(), new_token()
        a_exp, r_exp = now + self.access_ttl, now + self.refresh_ttl
        self.sessions.add_token(
            TokenRecord(digest(access), TokenKind.ACCESS, family_id, user.id, now, a_exp)
        )
        self.sessions.add_token(
            TokenRecord(digest(refresh), TokenKind.REFRESH, family_id, user.id, now, r_exp)
        )
        return IssuedSession(self._principal(user, family_id), access, refresh, a_exp, r_exp)

    # ---- login ----------------------------------------------------------------------------------

    def login(self, username: str, password: str, client: str | None) -> IssuedSession:
        now = self._clock()
        if not self._limiter.try_attempt(username, client, now):  # atomic check + record
            self._audit("LOGIN_RATE_LIMITED", username=username, client=client)
            log.warning("login rate limited user=%r client=%r", username, client)
            raise AuthError("RATE_LIMITED", "too many failed login attempts, try again later")
        user = self.users.get_by_username(username)
        if user is None:
            self.passwords.dummy_verify(password)
            ok = False
        else:  # always verify, also for a disabled user (no timing difference)
            ok = self.passwords.verify(user.password_hash, password) and not user.disabled
        if not ok or user is None:
            self._audit(
                "LOGIN_FAILED", username=username, client=client, user_id=user.id if user else None
            )
            log.info("login failed user=%r client=%r", username, client)
            raise AuthError("INVALID_CREDENTIALS", "invalid username or password")
        self._limiter.succeeded(username, client)
        if self.passwords.needs_rehash(user.password_hash):  # bcrypt legacy / old parameters
            self.users.set_password_hash(user.id, self.passwords.hash(password))
            self._audit("PASSWORD_REHASHED", username=user.username, user_id=user.id)
        family = SessionFamily(uuid.uuid4().hex, user.id, now)
        self.sessions.add_family(family)
        issued = self._issue(user, family.id)
        self._audit(
            "LOGIN_SUCCEEDED",
            username=user.username,
            user_id=user.id,
            client=client,
            family_id=family.id,
            token_hint=hint(issued.access_token),
        )
        log.info(
            "login ok user=%r client=%r token=%s", user.username, client, hint(issued.access_token)
        )
        return issued

    # ---- access ---------------------------------------------------------------------------------

    def _valid(self, token: str | None, kind: TokenKind) -> tuple[TokenRecord, User] | None:
        if not token or len(token) > 256:
            return None
        rec = self.sessions.get_token(digest(token))
        if rec is None or rec.kind is not kind or rec.expires_at <= self._clock():
            return None
        fam = self.sessions.get_family(rec.family_id)
        user = self.users.get(rec.user_id)
        if fam is None or fam.revoked_at is not None or user is None or user.disabled:
            return None
        return rec, user

    def authenticate(self, access_token: str | None) -> Principal | None:
        got = self._valid(access_token, TokenKind.ACCESS)
        return None if got is None else self._principal(got[1], got[0].family_id)

    # ---- refresh rotation -----------------------------------------------------------------------

    def refresh(self, refresh_token: str | None, client: str | None) -> IssuedSession:
        now = self._clock()
        if not refresh_token or len(refresh_token) > 256:
            raise AuthError("INVALID_REFRESH", "not authenticated")
        rec = self.sessions.get_token(digest(refresh_token))
        if rec is None or rec.kind is not TokenKind.REFRESH:
            raise AuthError("INVALID_REFRESH", "not authenticated")
        if not self.sessions.mark_used(rec.digest, now):
            # reuse of a rotated refresh token: assume theft, revoke the whole family
            self.sessions.revoke_family(rec.family_id, now, "REFRESH_REUSE_DETECTED")
            self._audit(
                "REFRESH_REUSE_DETECTED",
                user_id=rec.user_id,
                client=client,
                family_id=rec.family_id,
                token_hint=hint(refresh_token),
            )
            log.warning(
                "refresh token reuse detected family=%s token=%s",
                rec.family_id,
                hint(refresh_token),
            )
            raise AuthError("REFRESH_REUSED", "not authenticated")
        got = self._valid(refresh_token, TokenKind.REFRESH)
        if got is None:  # expired, revoked family or disabled user
            raise AuthError("INVALID_REFRESH", "not authenticated")
        _, user = got
        issued = self._issue(user, rec.family_id)
        self._audit(
            "REFRESH_ROTATED",
            username=user.username,
            user_id=user.id,
            client=client,
            family_id=rec.family_id,
            token_hint=hint(issued.access_token),
        )
        return issued

    # ---- housekeeping ---------------------------------------------------------------------------

    def purge_dead_sessions(self, grace: timedelta = timedelta(days=1)) -> tuple[int, int]:
        """Delete session families whose every token expired more than `grace` ago (they can
        never authenticate or refresh again). Live families keep all their tokens, so refresh
        reuse detection and revocation are unaffected; auth events are never deleted."""
        if grace < timedelta(0):
            raise ValueError("grace must not be negative")
        return self.sessions.purge_dead_families(self._clock() - grace)

    # ---- logout ---------------------------------------------------------------------------------

    def logout(
        self, access_token: str | None, refresh_token: str | None, client: str | None
    ) -> bool:
        """Revoke the session family of a valid access or refresh token."""
        got = self._valid(access_token, TokenKind.ACCESS) or self._valid(
            refresh_token, TokenKind.REFRESH
        )
        if got is None:
            return False
        rec, user = got
        self.sessions.revoke_family(rec.family_id, self._clock(), "LOGOUT")
        self._audit(
            "LOGOUT",
            username=user.username,
            user_id=user.id,
            client=client,
            family_id=rec.family_id,
        )
        return True


def create_user(
    service: AuthService, username: str, password: str, permissions: frozenset[Permission]
) -> User:
    """Create a user with an argon2id hash (no default users exist)."""
    if not username.strip() or len(username) > 150:
        raise ValueError("username must be 1..150 characters")
    unknown = set(permissions) - set(Permission)
    if unknown:
        raise ValueError(f"unknown permissions {sorted(map(str, unknown))}")
    user = User(
        uuid.uuid4().hex,
        username.strip(),
        service.passwords.hash(password),
        frozenset(Permission(p) for p in permissions),
        service._clock(),
    )
    service.users.add(user)
    service._audit("USER_CREATED", username=user.username, user_id=user.id)
    return user


def add_user_with_hash(
    service: AuthService, username: str, password_hash: str, permissions: frozenset[Permission]
) -> User:
    """Provision a user from an existing (argon2id or legacy bcrypt) hash."""
    if not password_hash.startswith(("$argon2id$", "$2a$", "$2b$", "$2y$")):
        raise ValueError("password hash must be argon2id or bcrypt")
    user = User(
        uuid.uuid4().hex,
        username.strip(),
        password_hash,
        frozenset(Permission(p) for p in permissions),
        service._clock(),
    )
    service.users.add(user)
    service._audit("USER_CREATED", username=user.username, user_id=user.id, detail="from hash")
    return user


def in_memory_auth(
    clock: Clock = utc_now,
    passwords: PasswordService | None = None,
    limiter: LoginRateLimiter | None = None,
) -> AuthService:
    """Development / test auth (IN_MEMORY_NON_PRODUCTION)."""
    return AuthService(
        InMemoryUserRepository(),
        InMemorySessionRepository(),
        InMemoryAuthEventLog(),
        passwords or PasswordService(),
        limiter or SlidingWindowRateLimiter(),
        clock,
    )
