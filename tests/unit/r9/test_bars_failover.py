"""R10-2 failover / cross-validation (TEST DATA only)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from pqp.market_data.priority.bars_failover import Candidate, select

NOW = datetime(2026, 12, 18, 22, tzinfo=UTC)


def closes(n: int = 10, k: float = 1.0, end: datetime = NOW) -> dict[datetime, float]:
    return {end - timedelta(days=n - i): 100.0 * k + i for i in range(n)}


def test_primary_by_priority_and_cross_check_agreement() -> None:
    sel = select(
        [
            Candidate("yahoo", "SPLIT", "LIVE", closes(), 1),
            Candidate("massive", "SPLIT", "LIVE", closes(k=1.001), 2),
        ],
        "SPLIT",
        NOW,
    )
    assert sel.primary == "yahoo" and sel.checks[0].overlap == 10 and sel.checks[0].agrees
    assert "FAILOVER" not in sel.flags


def test_failover_when_primary_down_is_visible() -> None:
    sel = select(
        [
            Candidate("yahoo", "SPLIT", "ERROR", closes(), 1, "HTTP 500"),
            Candidate("tiingo", "SPLIT", "BLOCKED_CREDENTIALS", {}, 2),
            Candidate("massive", "SPLIT", "LIVE", closes(), 3),
        ],
        "SPLIT",
        NOW,
    )
    assert sel.primary == "massive" and "FAILOVER" in sel.flags
    assert sel.skipped == (("yahoo", "ERROR"), ("tiingo", "BLOCKED_CREDENTIALS"))
    assert "SINGLE_SOURCE_UNVERIFIED" in sel.flags


def test_never_falls_back_to_another_basis_and_detects_stale() -> None:
    sel = select(
        [
            Candidate("yahoo", "SPLIT", "LIVE", closes(end=NOW - timedelta(days=9)), 1),
            Candidate("tiingo", "NONE", "LIVE", closes(), 2),
        ],
        "SPLIT",
        NOW,
    )
    assert sel.primary is None and "NO_ELIGIBLE_SOURCE" in sel.flags
    assert dict(sel.skipped) == {"yahoo": "STALE", "tiingo": "BASIS_MISMATCH:NONE"}


def test_disagreement_is_flagged() -> None:
    sel = select(
        [
            Candidate("yahoo", "SPLIT", "LIVE", closes(), 1),
            Candidate("fmp", "SPLIT", "LIVE", closes(k=1.05), 2),
        ],
        "SPLIT",
        NOW,
    )
    assert sel.checks[0].agrees is False and "CROSS_SOURCE_DISAGREEMENT:fmp" in sel.flags
