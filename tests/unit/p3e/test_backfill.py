"""Phase 3E gap detection / window planning on the REAL exchange calendar (2026-12-12)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from pqp.calendar import get_calendar
from pqp.core.enums import Interval
from pqp.market_data.pipeline.backfill import detect_gaps, expected_starts, plan_windows

NYSE = get_calendar("NYSE")
START, END = datetime(2026, 11, 16, tzinfo=UTC), datetime(2026, 12, 5, tzinfo=UTC)


def days() -> list[datetime]:
    return expected_starts(NYSE, Interval.D1, START, END)


def test_holidays_and_weekends_are_never_gaps() -> None:
    exp = days()
    local = {d.astimezone(NYSE.tz).date() for d in exp}
    assert date(2026, 11, 26) not in local  # Thanksgiving: closed
    assert date(2026, 11, 27) in local  # early close is still a session
    assert all(d.weekday() < 5 for d in local)
    assert detect_gaps(exp, exp) == []


def test_gaps_are_contiguous_runs_of_missing_sessions() -> None:
    exp = days()
    stored = [t for i, t in enumerate(exp) if i not in (2, 3, 4, 9)]
    gaps = detect_gaps(exp, stored)
    assert [(g.start, g.end, g.bars) for g in gaps] == [(exp[2], exp[4], 3), (exp[9], exp[9], 1)]


def test_windows_are_paginated_and_end_at_the_next_session() -> None:
    exp = days()
    gaps = detect_gaps(exp, [exp[0]])  # everything but the first session missing
    windows = plan_windows(gaps, exp, max_bars=4)
    covered = [t for a, b in windows for t in exp if a <= t < b]
    assert covered == exp[1:] and all(sum(a <= t < b for t in exp) <= 4 for a, b in windows)
    assert windows[0][1] == exp[5]  # ends at the NEXT expected start, never guessed
    assert windows[-1][1] == exp[-1] + timedelta(seconds=1)
    with pytest.raises(ValueError):
        plan_windows(gaps, exp, max_bars=0)


def test_backfill_requests_full_windows_not_incremental() -> None:
    """Regression (2026-12-12): INCREMENTAL moves the start to the last stored bar and can
    never fill a gap in the middle of the history - every backfill call must be FULL."""
    import asyncio
    from typing import Any

    from pqp.core.enums import PriceAdjustment
    from pqp.market_data.history.service import Mode
    from pqp.market_data.pipeline.backfill import Backfiller

    calls: list[dict[str, Any]] = []

    class History:
        async def run(self, ids: Any, interval: Any, **kw: Any) -> Any:
            calls.append(kw)
            return None

    exp = days()

    class Probe(Backfiller):
        def stored_starts(self, *a: Any) -> list[datetime]:
            return [exp[0], exp[-1]]  # everything in between is missing

    b = Probe(None, History(), NYSE, max_bars=5)  # type: ignore[arg-type]
    asyncio.run(b.run([1], "yfinance", Interval.D1, PriceAdjustment.SPLIT, START, END))
    assert calls and all(c["mode"] is Mode.FULL for c in calls)
    assert (calls[0]["start"], calls[0]["end"]) == (exp[1], exp[6])
