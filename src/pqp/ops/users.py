"""User administration on the ISOLATED application database (WP10-3).

    uv run python -m pqp.ops.users create --username alice      # password via getpass
    uv run python -m pqp.ops.users bootstrap-admin --username me  # FIRST RUN only: no user yet
    uv run python -m pqp.ops.users disable --username alice     # login refused, sessions revoked
    uv run python -m pqp.ops.users enable  --username alice
    uv run python -m pqp.ops.users list

Reads PQP_API_APP_DATABASE_URL (never printed). No default users exist. Disabling is reversible
and does not delete any data; a disabled user's sessions are revoked.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import func, select, update

from pqp.ops.appdb import ENV_VAR, EXPECTED_ENV, AppDbError, app_engine, current_revision
from pqp.storage.app_models import APP_REVISION, session_families, users


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m pqp.ops.users")
    p.add_argument("command", choices=("create", "bootstrap-admin", "disable", "enable", "list"))
    p.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the password from stdin (automation; never echoed or logged)",
    )
    p.add_argument("--username")
    p.add_argument("--read-only", action="store_true", help="create: research:read only")
    args = p.parse_args(argv)
    url = os.environ.get(ENV_VAR)
    if not url:
        print(f"{ENV_VAR} is not set", file=sys.stderr)
        return 2
    expected = os.environ.get(EXPECTED_ENV)
    if not expected:
        print(f"{EXPECTED_ENV} is not set", file=sys.stderr)
        return 2
    try:
        engine = app_engine(url, expected_database=expected)
        if current_revision(engine) != APP_REVISION:
            raise AppDbError("application database not initialised (python -m pqp.ops.appdb init)")
        if args.command == "list":
            with engine.connect() as c:
                for r in c.execute(select(users.c.username, users.c.permissions, users.c.disabled)):
                    state = "DISABLED" if r.disabled else "active"
                    print(f"{r.username}\t{','.join(r.permissions)}\t{state}")
            return 0
        if not args.username:
            print("--username is required", file=sys.stderr)
            return 2
        if args.command == "bootstrap-admin":
            # R9 first run: ONLY while the application database has no user at all - an
            # existing installation can never be taken over through this command
            with engine.connect() as c:
                n = c.execute(select(func.count()).select_from(users)).scalar_one()
            if n:
                print("refused: users already exist (use 'create' as an administrator)",
                      file=sys.stderr)  # fmt: skip
                return 3
            return _create(url, args.username, False, expected, args.password_stdin)
        if args.command == "create":
            return _create(url, args.username, args.read_only, expected, args.password_stdin)
        disabled = args.command == "disable"
        from pqp.auth.store import normalize_username  # canonical name, same as login

        with engine.begin() as c:
            uid = c.execute(
                select(users.c.user_id).where(
                    users.c.username_canonical == normalize_username(args.username)
                )
            ).scalar()
            if uid is None:
                print("no such user", file=sys.stderr)
                return 1
            c.execute(update(users).where(users.c.user_id == uid).values(disabled=disabled))
            if disabled:
                c.execute(
                    update(session_families)
                    .where(session_families.c.user_id == uid)
                    .where(session_families.c.revoked_at.is_(None))
                    .values(revoked_at=datetime.now(UTC), revoke_reason="user_disabled")
                )
        print(f"user {'disabled' if disabled else 'enabled'}")
    except AppDbError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def _read_password(from_stdin: bool) -> str | None:
    if from_stdin:  # one line, no echo; for scripted first runs (e.g. a password manager)
        return sys.stdin.readline().rstrip("\n")
    pw = getpass.getpass("password: ")
    return pw if pw == getpass.getpass("repeat: ") else None


def _create(url: str, username: str, read_only: bool, expected: str,
            from_stdin: bool = False) -> int:  # fmt: skip
    from pqp.auth.models import Permission
    from pqp.auth.passwords import PasswordService
    from pqp.auth.service import add_user_with_hash
    from pqp.persistence.auth_store import (
        PgAuthEventLog,
        PgSessionRepository,
        PgUserRepository,
    )

    pw = _read_password(from_stdin)
    if pw is None or len(pw) < 12:
        print("password must be at least 12 characters and match", file=sys.stderr)
        return 2
    from pqp.auth.ratelimit import SlidingWindowRateLimiter
    from pqp.auth.service import AuthService

    engine = app_engine(url, expected_database=expected)
    auth = AuthService(
        PgUserRepository(engine),
        PgSessionRepository(engine),
        PgAuthEventLog(engine),
        PasswordService(),
        SlidingWindowRateLimiter(5),
    )
    perms = {Permission.RESEARCH_READ} if read_only else set(Permission)
    try:
        add_user_with_hash(auth, username, PasswordService().hash(pw), frozenset(perms))
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print("user created")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
