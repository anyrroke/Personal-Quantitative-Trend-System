"""Authentication (WP9-3): hashing, legacy bcrypt, rate limiting, rotation, reuse detection,
logout, cookie attributes, no tokens in JSON, no passwords / tokens in logs."""

from __future__ import annotations

import logging
from datetime import timedelta
from http.cookies import SimpleCookie

import bcrypt
import pytest

from pqp.auth import admin
from pqp.auth.models import Permission
from pqp.auth.ratelimit import SlidingWindowRateLimiter
from pqp.auth.service import AuthError, AuthService, add_user_with_hash, create_user
from pqp.auth.tokens import digest, hint
from tests.unit.phase9.conftest import (
    CSRF,
    PASSWORD,
    Clock,
    fast_passwords,
    login,
    make_auth,
    make_client,
    make_container,
)
from tests.unit.phase9.synthetic import DECISION_TIME

API = "/api/v1"


@pytest.fixture
def clock() -> Clock:
    return Clock(DECISION_TIME)


@pytest.fixture
def auth(clock: Clock) -> AuthService:
    a = make_auth(clock, max_failures=3)
    create_user(a, "alice", PASSWORD, frozenset(Permission))
    return a


# ---- passwords --------------------------------------------------------------------------------


def test_argon2id_is_the_default_format() -> None:
    from pqp.auth.passwords import PasswordService

    h = PasswordService().hash(PASSWORD)  # production parameters
    assert h.startswith("$argon2id$") and PASSWORD not in h
    p = fast_passwords()
    fast = p.hash(PASSWORD)
    assert fast.startswith("$argon2id$")
    assert p.verify(fast, PASSWORD) and not p.verify(fast, PASSWORD + "x")
    assert not p.verify(fast, "") and not p.verify("plaintext", PASSWORD)
    assert not p.verify(fast, "x" * 2000)


def test_bcrypt_legacy_hash_verifies_and_is_rehashed_on_login(auth: AuthService) -> None:
    legacy = bcrypt.hashpw(b"legacy password 123", bcrypt.gensalt(rounds=4)).decode()
    user = add_user_with_hash(auth, "bob", legacy, frozenset({Permission.RESEARCH_READ}))
    assert auth.passwords.verify(legacy, "legacy password 123")
    assert not auth.passwords.verify(legacy, "wrong")
    assert auth.passwords.needs_rehash(legacy)
    s = auth.login("bob", "legacy password 123", "10.0.0.1")
    assert s.principal.username == "bob"
    stored = auth.users.get(user.id)
    assert stored is not None and stored.password_hash.startswith("$argon2id$")
    assert any(e.kind == "PASSWORD_REHASHED" for e in auth.events.list())
    auth.login("bob", "legacy password 123", "10.0.0.1")  # still valid after the rehash


def test_wrong_password_and_unknown_user_give_the_same_error(auth: AuthService) -> None:
    with pytest.raises(AuthError) as e1:
        auth.login("alice", "wrong", "c")
    with pytest.raises(AuthError) as e2:
        auth.login("nobody", "wrong", "c")
    assert e1.value.code == e2.value.code == "INVALID_CREDENTIALS"
    assert str(e1.value) == str(e2.value)


def test_user_repr_never_shows_the_hash(auth: AuthService) -> None:
    u = auth.users.get_by_username("alice")
    assert u is not None and "argon2" not in repr(u)
    s = auth.login("alice", PASSWORD, "c")
    assert s.access_token not in repr(s) and s.refresh_token not in repr(s)


# ---- rate limiting ----------------------------------------------------------------------------


def test_login_rate_limit_per_username_and_client(auth: AuthService, clock: Clock) -> None:
    for _ in range(3):
        with pytest.raises(AuthError):
            auth.login("alice", "wrong", "1.1.1.1")
    with pytest.raises(AuthError) as e:
        auth.login("alice", PASSWORD, "1.1.1.1")  # even the right password is refused now
    assert e.value.code == "RATE_LIMITED"
    auth.login("alice", PASSWORD, "2.2.2.2")  # another client is not blocked
    clock.at += timedelta(minutes=16)  # the sliding window has passed
    auth.login("alice", PASSWORD, "1.1.1.1")
    assert any(ev.kind == "LOGIN_RATE_LIMITED" for ev in auth.events.list())


def test_sliding_window_limiter() -> None:
    lim = SlidingWindowRateLimiter(2, timedelta(seconds=10), max_per_user=10)
    t = DECISION_TIME
    assert lim.try_attempt("u", "c", t) and lim.try_attempt("u", "c", t + timedelta(seconds=5))
    assert not lim.try_attempt("u", "c", t + timedelta(seconds=6))
    assert lim.try_attempt("u", "c", t + timedelta(seconds=11))  # first attempt left the window
    assert lim.try_attempt("other", "c", t)
    lim.succeeded("u", "c")
    assert lim.try_attempt("u", "c", t + timedelta(seconds=12))


def test_api_rate_limit_is_429() -> None:
    c = make_client(make_container())
    for _ in range(5):
        r = c.post(
            f"{API}/auth/login", json={"username": "alice", "password": "nope"}, headers=CSRF
        )
        assert r.status_code == 401 and r.json()["error"]["code"] == "UNAUTHENTICATED"
    r = c.post(f"{API}/auth/login", json={"username": "alice", "password": PASSWORD}, headers=CSRF)
    assert r.status_code == 429 and r.json()["error"]["code"] == "RATE_LIMITED"


# ---- tokens: expiry, rotation, reuse detection, logout


def test_only_digests_are_stored(auth: AuthService) -> None:
    s = auth.login("alice", PASSWORD, "c")
    rec = auth.sessions.get_token(digest(s.access_token))
    assert rec is not None and rec.digest != s.access_token
    assert auth.sessions.get_token(s.access_token) is None
    assert len(s.access_token) >= 40 and hint(s.access_token) == digest(s.access_token)[:8]


def test_access_token_expires_after_ten_minutes(auth: AuthService, clock: Clock) -> None:
    s = auth.login("alice", PASSWORD, "c")
    assert s.access_expires_at - DECISION_TIME == timedelta(minutes=10)
    assert auth.authenticate(s.access_token) is not None
    clock.at += timedelta(minutes=10)
    assert auth.authenticate(s.access_token) is None
    assert auth.authenticate(s.refresh_token) is None  # a refresh token is not an access token


def test_refresh_rotates_and_reuse_revokes_the_family(auth: AuthService) -> None:
    s1 = auth.login("alice", PASSWORD, "c")
    s2 = auth.refresh(s1.refresh_token, "c")
    assert s2.refresh_token != s1.refresh_token and s2.access_token != s1.access_token
    assert auth.authenticate(s2.access_token) is not None
    with pytest.raises(AuthError) as e:
        auth.refresh(s1.refresh_token, "c")  # replay of the rotated token
    assert e.value.code == "REFRESH_REUSED"
    assert auth.authenticate(s2.access_token) is None  # whole family revoked
    assert auth.authenticate(s1.access_token) is None
    with pytest.raises(AuthError):
        auth.refresh(s2.refresh_token, "c")
    assert any(ev.kind == "REFRESH_REUSE_DETECTED" for ev in auth.events.list())
    other = auth.login("alice", PASSWORD, "c")  # a new login is a new family
    assert auth.authenticate(other.access_token) is not None


def test_logout_revokes_the_session(auth: AuthService) -> None:
    s = auth.login("alice", PASSWORD, "c")
    assert auth.logout(s.access_token, None, "c")
    assert auth.authenticate(s.access_token) is None
    with pytest.raises(AuthError):
        auth.refresh(s.refresh_token, "c")
    assert not auth.logout(s.access_token, s.refresh_token, "c")


def test_audit_log_is_append_only(auth: AuthService) -> None:
    auth.login("alice", PASSWORD, "c")
    events = auth.events.list()
    assert isinstance(events, tuple)
    assert not hasattr(auth.events, "delete") and not hasattr(auth.events, "update")
    kinds = [e.kind for e in events]
    assert kinds[0] == "USER_CREATED" and "LOGIN_SUCCEEDED" in kinds


# ---- HTTP: cookies


def _cookies(resp: object) -> dict[str, SimpleCookie]:
    out = {}
    for raw in resp.headers.get_list("set-cookie"):  # type: ignore[attr-defined]
        c: SimpleCookie = SimpleCookie()
        c.load(raw)
        out[next(iter(c))] = c
    return out


def test_login_sets_strict_httponly_secure_cookies_and_no_token_in_json() -> None:
    c = make_client(make_container())
    r = login(c)
    cookies = _cookies(r)
    assert set(cookies) == {"pqp_access", "pqp_refresh"}
    acc, ref = cookies["pqp_access"]["pqp_access"], cookies["pqp_refresh"]["pqp_refresh"]
    for m in (acc, ref):
        assert m["httponly"] and m["secure"] and m["samesite"].lower() == "strict"
    assert acc["path"] == "/" and acc["max-age"] == "600"
    assert ref["path"] == "/api/v1/auth" and ref["max-age"] == str(7 * 24 * 3600)
    assert acc.value not in r.text and ref.value not in r.text
    assert set(r.json()["data"]["user"]) == {"id", "username", "permissions"}
    assert r.json()["data"]["user"]["permissions"] == ["research:read", "research:run"]


def test_http_refresh_rotation_reuse_and_logout() -> None:
    c = make_client(make_container())
    login(c)
    old_refresh = c.cookies.get("pqp_refresh", path="/api/v1/auth")
    r = c.post(f"{API}/auth/refresh", headers=CSRF)
    assert r.status_code == 200
    assert c.cookies.get("pqp_refresh", path="/api/v1/auth") != old_refresh
    assert c.get(f"{API}/auth/me").status_code == 200
    # replay the old refresh token: reuse detected, the family is revoked
    c2 = make_client(c.app.state.container)  # type: ignore[attr-defined]
    c2.cookies.set("pqp_refresh", old_refresh or "", domain="testserver.local", path="/api/v1/auth")
    r2 = c2.post(f"{API}/auth/refresh", headers=CSRF)
    assert r2.status_code == 401 and r2.json()["error"]["code"] == "UNAUTHENTICATED"
    assert c.get(f"{API}/auth/me").status_code == 401  # the stolen family is dead


def test_http_logout_clears_cookies_and_revokes() -> None:
    c = make_client(make_container())
    login(c)
    access = c.cookies.get("pqp_access")
    r = c.post(f"{API}/auth/logout", headers=CSRF)
    assert r.status_code == 200 and r.json()["data"] is None
    cleared = _cookies(r)
    assert cleared["pqp_access"]["pqp_access"].value == ""
    assert cleared["pqp_refresh"]["pqp_refresh"]["path"] == "/api/v1/auth"
    c.cookies.set("pqp_access", access or "", domain="testserver.local")
    assert c.get(f"{API}/auth/me").status_code == 401


def test_wrong_password_over_http() -> None:
    c = make_client(make_container())
    r = c.post(f"{API}/auth/login", json={"username": "alice", "password": "bad"}, headers=CSRF)
    assert r.status_code == 401 and "set-cookie" not in r.headers
    assert r.json()["error"]["message"] == "invalid username or password"


# ---- logs never contain passwords or tokens


def test_no_password_or_token_in_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    c = make_client(make_container())
    login(c)
    c.post(
        f"{API}/auth/login", json={"username": "alice", "password": "WrongPass-XYZ"}, headers=CSRF
    )
    c.post(f"{API}/auth/refresh", headers=CSRF)
    tokens = [c.cookies.get("pqp_access"), c.cookies.get("pqp_refresh", path="/api/v1/auth")]
    c.post(f"{API}/auth/logout", headers=CSRF)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "login ok user='alice'" in text and "login failed user='alice'" in text
    for secret in (PASSWORD, "WrongPass-XYZ", *[t for t in tokens if t]):
        assert secret not in text


# ---- admin helper


def test_admin_hash_helper_reads_the_password_with_getpass(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers = iter(["a long enough password", "a long enough password"])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    monkeypatch.setattr(admin, "PasswordService", fast_passwords)
    assert admin.main(["--username", "carol"]) == 0
    out = capsys.readouterr()
    assert out.out.strip().startswith("$argon2id$")
    assert "a long enough password" not in out.out + out.err
    short = iter(["short", "short"])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(short))
    assert admin.main(["--username", "carol"]) == 2


def test_no_default_users_and_bootstrap_from_hash() -> None:
    from pqp.api.config import ApiConfig
    from pqp.api.container import build_container

    empty = build_container(ApiConfig(app_env="test"))
    assert empty.auth.users.get_by_username("admin") is None
    h = fast_passwords().hash("bootstrap password 1")
    cfg = ApiConfig(app_env="dev", bootstrap_username="dev", bootstrap_password_hash=h)
    boot = build_container(cfg)
    assert boot.auth.users.get_by_username("dev") is not None
    assert "bootstrap password" not in repr(cfg) and h not in repr(cfg)
