"""PostgreSQL auth store (WP10-3): users, session families, token digests, append-only audit.

Same contract as pqp.auth.store's in-memory classes (the auth test-suite runs against both).
Only SHA-256 token digests are stored; refresh-token use is marked atomically in SQL, so reuse
detection also holds across processes and restarts."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import Engine, delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from pqp.auth.models import AuthEvent, Permission, SessionFamily, TokenKind, TokenRecord, User
from pqp.auth.store import normalize_username
from pqp.persistence import POSTGRESQL_PERSISTENT
from pqp.storage.app_models import events, session_families, tokens, users


class PgUserRepository:
    kind = POSTGRESQL_PERSISTENT

    def __init__(self, engine: Engine) -> None:
        self._e = engine

    def add(self, user: User) -> None:
        row = {
            "user_id": user.id,
            "username": user.username,
            "username_canonical": normalize_username(user.username),
            "password_hash": user.password_hash,
            "permissions": sorted(p.value for p in user.permissions),
            "created_at": user.created_at,
            "disabled": user.disabled,
        }
        try:
            with self._e.begin() as c:
                c.execute(insert(users).values(**row))
        except IntegrityError as exc:
            raise ValueError("username already exists") from exc

    @staticmethod
    def _user(r: object) -> User:
        m = r._mapping  # type: ignore[attr-defined]
        return User(
            m["user_id"],
            m["username"],
            m["password_hash"],
            frozenset(Permission(p) for p in m["permissions"]),
            m["created_at"],
            bool(m["disabled"]),
        )

    def get(self, user_id: str) -> User | None:
        with self._e.connect() as c:
            r = c.execute(select(users).where(users.c.user_id == user_id)).first()
        return None if r is None else self._user(r)

    def get_by_username(self, username: str) -> User | None:
        name = normalize_username(username)
        with self._e.connect() as c:
            r = c.execute(select(users).where(users.c.username_canonical == name)).first()
        return None if r is None else self._user(r)

    def set_password_hash(self, user_id: str, password_hash: str) -> None:
        with self._e.begin() as c:
            c.execute(
                update(users).where(users.c.user_id == user_id).values(password_hash=password_hash)
            )

    def set_disabled(self, user_id: str, disabled: bool) -> None:
        with self._e.begin() as c:
            c.execute(update(users).where(users.c.user_id == user_id).values(disabled=disabled))


class PgSessionRepository:
    kind = POSTGRESQL_PERSISTENT

    def __init__(self, engine: Engine) -> None:
        self._e = engine

    def add_family(self, family: SessionFamily) -> None:
        with self._e.begin() as c:
            c.execute(
                insert(session_families).values(
                    family_id=family.id,
                    user_id=family.user_id,
                    created_at=family.created_at,
                    revoked_at=family.revoked_at,
                    revoke_reason=family.revoke_reason,
                )
            )

    def get_family(self, family_id: str) -> SessionFamily | None:
        with self._e.connect() as c:
            r = c.execute(
                select(session_families).where(session_families.c.family_id == family_id)
            ).first()
        if r is None:
            return None
        m = r._mapping
        return SessionFamily(
            m["family_id"], m["user_id"], m["created_at"], m["revoked_at"], m["revoke_reason"]
        )

    def revoke_family(self, family_id: str, at: datetime, reason: str) -> None:
        with self._e.begin() as c:
            c.execute(
                update(session_families)
                .where(session_families.c.family_id == family_id)
                .where(session_families.c.revoked_at.is_(None))
                .values(revoked_at=at, revoke_reason=reason)
            )

    def add_token(self, token: TokenRecord) -> None:
        with self._e.begin() as c:
            c.execute(
                insert(tokens).values(
                    digest=token.digest,
                    kind=token.kind.value,
                    family_id=token.family_id,
                    user_id=token.user_id,
                    issued_at=token.issued_at,
                    expires_at=token.expires_at,
                    used_at=token.used_at,
                )
            )

    def get_token(self, digest: str) -> TokenRecord | None:
        with self._e.connect() as c:
            r = c.execute(select(tokens).where(tokens.c.digest == digest)).first()
        if r is None:
            return None
        m = r._mapping
        return TokenRecord(
            m["digest"],
            TokenKind(m["kind"]),
            m["family_id"],
            m["user_id"],
            m["issued_at"],
            m["expires_at"],
            m["used_at"],
        )

    def mark_used(self, digest: str, at: datetime) -> bool:
        """Atomic in SQL: exactly one caller (in any process) wins a refresh token."""
        with self._e.begin() as c:
            res = c.execute(
                update(tokens)
                .where(tokens.c.digest == digest)
                .where(tokens.c.used_at.is_(None))
                .values(used_at=at)
            )
            return res.rowcount == 1

    def purge_dead_families(self, cutoff: datetime) -> tuple[int, int]:
        """One transaction. The dead families are locked FOR UPDATE first: a concurrent token
        insert into one of them (FK -> KEY SHARE lock) waits, and the liveness condition is
        re-evaluated under the lock. auth.events is never touched (append-only)."""
        with self._e.begin() as c:
            fam = session_families.c
            live = select(tokens.c.family_id).where(tokens.c.expires_at > cutoff)
            dead = [
                r[0]
                for r in c.execute(
                    select(fam.family_id)
                    .where(fam.created_at <= cutoff)
                    .where(fam.family_id.not_in(live))
                    .with_for_update()
                )
            ]
            if not dead:
                return 0, 0
            if c.execute(select(tokens.c.digest).where(tokens.c.family_id.in_(dead))
                         .where(tokens.c.expires_at > cutoff).limit(1)).first():  # fmt: skip
                raise RuntimeError("session family became live during purge")  # never expected
            n_tok = c.execute(delete(tokens).where(tokens.c.family_id.in_(dead))).rowcount
            n_fam = c.execute(delete(session_families).where(fam.family_id.in_(dead))).rowcount
            return n_fam, n_tok


class PgAuthEventLog:
    """Append-only: the table refuses UPDATE / DELETE / TRUNCATE (database trigger)."""

    def __init__(self, engine: Engine) -> None:
        self._e = engine

    def append(self, event: AuthEvent) -> None:
        with self._e.begin() as c:
            c.execute(
                insert(events).values(
                    ts=event.ts,
                    kind=event.kind,
                    username=event.username,
                    user_id=event.user_id,
                    client=event.client,
                    family_id=event.family_id,
                    token_hint=event.token_hint,
                    detail=event.detail,
                )
            )

    def list(self) -> Sequence[AuthEvent]:
        with self._e.connect() as c:
            rows = c.execute(select(events).order_by(events.c.event_id)).all()
        return tuple(
            AuthEvent(
                r.ts, r.kind, r.username, r.user_id, r.client, r.family_id, r.token_hint, r.detail
            )
            for r in rows
        )
