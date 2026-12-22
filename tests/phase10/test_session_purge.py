"""P10-FIX-05: dead session families (every token expired > grace ago) are purged with their
tokens; live families - including their used refresh tokens - are kept, so login, refresh,
refresh-reuse detection and revocation behave identically before and after a purge; the
append-only auth.events log is never touched. In-memory and PostgreSQL stores."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, text

from pqp.auth.models import Permission
from pqp.auth.service import AuthError, AuthService, create_user, in_memory_auth
from pqp.auth.tokens import digest
from tests.phase10.test_persistent_auth_and_records import Clock, pg_auth
from tests.unit.phase9.conftest import PASSWORD, fast_passwords

T0 = datetime(2026, 12, 4, 9, tzinfo=UTC)
REFRESH_TTL = timedelta(days=7)  # AuthService default


def _mem(_: object, clock: Clock) -> AuthService:
    return in_memory_auth(clock, fast_passwords())


def _scenario(auth: AuthService, clock: Clock) -> None:
    create_user(auth, "alice", PASSWORD, frozenset(Permission))
    create_user(auth, "bob", PASSWORD, frozenset(Permission))
    old = auth.login("alice", PASSWORD, "c")  # family A: will be fully expired
    old_revoked = auth.login("bob", PASSWORD, "c")  # family B: revoked, then fully expired
    auth.logout(old_revoked.access_token, old_revoked.refresh_token, "c")
    clock.at += REFRESH_TTL + timedelta(days=2)  # A and B now dead (> 1 day grace)
    live = auth.login("alice", PASSWORD, "c")  # family C: live
    rotated = auth.refresh(live.refresh_token, "c")  # C has a USED refresh token now
    clock.at += timedelta(hours=1)
    auth._t = (old, old_revoked, live, rotated)  # type: ignore[attr-defined]


def _check(auth: AuthService, clock: Clock, n_events_before: int) -> None:
    old, old_revoked, live, rotated = auth._t  # type: ignore[attr-defined]
    assert auth.purge_dead_sessions() == (2, 4)  # A and B: 1 family + 2 tokens each
    for gone in (old, old_revoked):  # the dead families' tokens are really deleted
        for tok in (gone.access_token, gone.refresh_token):
            assert auth.sessions.get_token(digest(tok)) is None
    assert auth.sessions.get_token(digest(live.refresh_token)) is not None  # used, kept
    assert auth.purge_dead_sessions() == (0, 0)  # idempotent
    assert len(auth.events.list()) == n_events_before  # audit log untouched
    # dead families stay unusable
    with pytest.raises(AuthError):
        auth.refresh(old.refresh_token, "c")
    with pytest.raises(AuthError):
        auth.refresh(old_revoked.refresh_token, "c")
    # live family C: the rotated session works ...
    nxt = auth.refresh(rotated.refresh_token, "c")
    assert auth.authenticate(nxt.access_token) is not None
    # ... and reuse of C's FIRST (used, kept) refresh token is still detected -> C revoked
    with pytest.raises(AuthError) as exc:
        auth.refresh(live.refresh_token, "c")
    assert exc.value.code == "REFRESH_REUSED"
    assert auth.authenticate(nxt.access_token) is None
    assert any(e.kind == "REFRESH_REUSE_DETECTED" for e in auth.events.list())
    # login + logout revocation still work after the purge
    s = auth.login("bob", PASSWORD, "c")
    auth.logout(s.access_token, s.refresh_token, "c")
    assert auth.authenticate(s.access_token) is None
    # the revoked family C is only purged once every token has expired + grace
    assert auth.purge_dead_sessions()[0] == 0
    clock.at += REFRESH_TTL + timedelta(days=2)
    assert auth.purge_dead_sessions()[0] == 2  # C and the bob logout family


@pytest.mark.parametrize("factory", [_mem], ids=["memory"])
def test_purge_keeps_live_families_and_reuse_detection_in_memory(
    factory: Callable[[object, Clock], AuthService],
) -> None:
    clock = Clock(T0)
    auth = factory(None, clock)
    _scenario(auth, clock)
    _check(auth, clock, len(auth.events.list()))


def test_negative_grace_is_refused() -> None:
    with pytest.raises(ValueError, match="grace"):
        in_memory_auth(Clock(T0), fast_passwords()).purge_dead_sessions(timedelta(-1))


@pytest.mark.ephemeral_pg
def test_purge_keeps_live_families_and_reuse_detection_on_postgresql(engine: Engine) -> None:
    clock = Clock(T0)
    auth = pg_auth(engine, clock)
    _scenario(auth, clock)
    with engine.connect() as c:
        n_events = c.execute(text("SELECT count(*) FROM auth.events")).scalar_one()
    assert n_events == len(auth.events.list())
    _check(auth, clock, n_events)
    with engine.connect() as c:  # no orphan token, events only ever grew
        orphans = text("SELECT count(*) FROM auth.tokens t LEFT JOIN auth.session_families f"
                       " USING (family_id) WHERE f.family_id IS NULL")  # fmt: skip
        assert c.execute(orphans).scalar_one() == 0
        assert c.execute(text("SELECT count(*) FROM auth.events")).scalar_one() > n_events


@pytest.mark.ephemeral_pg
def test_postgresql_purge_is_atomic(engine: Engine) -> None:
    clock = Clock(T0)
    auth = pg_auth(engine, clock)
    create_user(auth, "alice", PASSWORD, frozenset(Permission))
    auth.login("alice", PASSWORD, "c")
    clock.at += REFRESH_TTL + timedelta(days=2)

    def counts() -> tuple[int, int]:
        with engine.connect() as c:
            return (c.execute(text("SELECT count(*) FROM auth.session_families")).scalar_one(),
                    c.execute(text("SELECT count(*) FROM auth.tokens")).scalar_one())  # fmt: skip

    before = counts()
    with engine.begin() as c:
        c.execute(text("CREATE FUNCTION auth.zz_fail() RETURNS trigger LANGUAGE plpgsql AS"
                       " $$ BEGIN RAISE EXCEPTION 'injected failure'; END $$"))  # fmt: skip
        c.execute(text("CREATE TRIGGER zz_fail BEFORE DELETE ON auth.session_families"
                       " FOR EACH ROW EXECUTE FUNCTION auth.zz_fail()"))  # fmt: skip
    with pytest.raises(Exception, match="injected failure"):
        auth.purge_dead_sessions()
    assert counts() == before  # tokens deleted first were rolled back too


def _long_lived(auth: AuthService, clock: Clock) -> None:
    """A family OLDER than the cutoff that stays alive through refresh rotation must be kept
    whole - its oldest used refresh token still triggers reuse detection after the purge."""
    create_user(auth, "carol", PASSWORD, frozenset(Permission))
    first = auth.login("carol", PASSWORD, "c")
    cur = first
    for _ in range(4):  # 4 x 5 days: family is 20 days old, older than any token TTL
        clock.at += timedelta(days=5)
        cur = auth.refresh(cur.refresh_token, "c")
    assert auth.purge_dead_sessions() == (0, 0)
    nxt = auth.refresh(cur.refresh_token, "c")
    assert auth.authenticate(nxt.access_token) is not None
    with pytest.raises(AuthError) as exc:
        auth.refresh(first.refresh_token, "c")  # 20-day-old, used, expired: still known
    assert exc.value.code == "REFRESH_REUSED"
    assert auth.authenticate(nxt.access_token) is None


def test_long_lived_family_is_kept_in_memory() -> None:
    clock = Clock(T0)
    _long_lived(in_memory_auth(clock, fast_passwords()), clock)


@pytest.mark.ephemeral_pg
def test_long_lived_family_is_kept_on_postgresql(engine: Engine) -> None:
    clock = Clock(T0)
    _long_lived(pg_auth(engine, clock), clock)


def test_grace_boundary_in_memory() -> None:
    """A family whose last token expired less than `grace` ago is kept; just past it, purged."""
    clock = Clock(T0)
    auth = in_memory_auth(clock, fast_passwords())
    create_user(auth, "dave", PASSWORD, frozenset(Permission))
    auth.login("dave", PASSWORD, "c")
    clock.at = T0 + REFRESH_TTL + timedelta(hours=12)  # expired 12 h ago
    assert auth.purge_dead_sessions() == (0, 0)
    assert auth.purge_dead_sessions(timedelta(hours=11)) == (1, 2)
