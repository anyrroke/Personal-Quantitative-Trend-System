"""Transaction-scoped advisory locks shared by every writer of a resource.

`md.bars` quality writes (HistoryService ingestion, adjusted-status maintenance apply and
rollback) all take MD_BARS_WRITE_LOCK with pg_advisory_xact_lock / pg_try_advisory_xact_lock.
The lock is released automatically when the transaction commits or rolls back, so it can
never outlive its transaction boundary.
"""

from sqlalchemy import Connection, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from pqp.core.errors import PQPError

# Arbitrary but fixed 64-bit key, documented in docs/migrations/0004/README.md.
MD_BARS_WRITE_LOCK = 7_301_000_001


class LockNotAcquiredError(PQPError):
    """The shared write lock is held by another transaction."""


def acquire_xact_lock(
    bind: Session | Connection,
    key: int = MD_BARS_WRITE_LOCK,
    *,
    wait: bool,
    timeout_s: float | None = None,
) -> None:
    """Take `key` for the rest of the current transaction.

    wait=False -> fail immediately if busy; wait=True -> block, at most `timeout_s`.
    Must be called inside an open transaction (the lock is transaction-scoped).
    """
    if not bind.in_transaction():
        if isinstance(bind, Session):
            bind.begin()  # ORM sessions begin lazily; the caller's session_scope ends it
        else:
            raise PQPError("advisory lock requested outside a transaction")
    if not wait:
        got = bind.execute(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": key}).scalar_one()
        if not got:
            raise LockNotAcquiredError(f"write lock {key} is held by another transaction")
        return
    if timeout_s is not None:
        bind.execute(text(f"SET LOCAL lock_timeout = '{int(timeout_s * 1000)}ms'"))
    try:
        bind.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": key})
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) == "55P03":  # lock_not_available
            raise LockNotAcquiredError(f"timed out waiting for write lock {key}") from exc
        raise
    if timeout_s is not None:
        bind.execute(text("SET LOCAL lock_timeout = 0"))


def _split(key: int) -> tuple[int, int]:
    """pg_locks shows a bigint advisory key as classid (high 32 bits) / objid (low 32 bits)."""
    return key >> 32, key & 0xFFFFFFFF


def assert_xact_lock_held(bind: Session | Connection, key: int = MD_BARS_WRITE_LOCK) -> None:
    """Refuse to continue unless THIS transaction holds `key` (defence in depth: every
    md.bars writer calls this right before writing, so no path can bypass the lock)."""
    classid, objid = _split(key)
    held = bind.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_locks WHERE locktype = 'advisory' "
            "AND mode = 'ExclusiveLock' AND granted AND pid = pg_catalog.pg_backend_pid() "
            "AND classid = :c AND objid = :o AND objsubid = 1)"
        ),
        {"c": classid, "o": objid},
    ).scalar_one()
    if not held:
        raise LockNotAcquiredError(f"md.bars write attempted without holding write lock {key}")
