"""Admin helper: produce an argon2id password hash for provisioning a user.

    uv run python -m pqp.auth.admin --username alice

The password is read with getpass (never echoed, never an argument, never logged). The hash
goes to stdout. With the current IN-MEMORY (non-production) auth store, a development API
process provisions one user from PQP_API_BOOTSTRAP_USERNAME / PQP_API_BOOTSTRAP_PASSWORD_HASH;
a persistent auth store needs the (not yet authorised) `auth` schema migration.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from collections.abc import Sequence

from pqp.auth.models import Permission
from pqp.auth.passwords import PasswordService

MIN_PASSWORD_LENGTH = 12


def hash_password(password: str, passwords: PasswordService | None = None) -> str:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must have at least {MIN_PASSWORD_LENGTH} characters")
    return (passwords or PasswordService()).hash(password)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pqp.auth.admin")
    parser.add_argument("--username", required=True)
    parser.add_argument(
        "--permission",
        action="append",
        choices=[p.value for p in Permission],
        help="repeatable; default research:read and research:run",
    )
    args = parser.parse_args(argv)
    first = getpass.getpass("password: ")
    if first != getpass.getpass("repeat password: "):
        print("passwords do not match", file=sys.stderr)
        return 2
    try:
        hashed = hash_password(first)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    perms = args.permission or [p.value for p in Permission]
    print(f"user {args.username.strip()} permissions {','.join(perms)}", file=sys.stderr)
    print(hashed)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
