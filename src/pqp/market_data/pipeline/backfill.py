"""Historical gap detection and backfill (Phase 3E, 2026-12-12).

Reuses the Phase 3B pipeline - it never writes md.bars itself: `HistoryService.run` does the
fetch (retry / limits), raw archive, idempotent upsert (md.bars primary key, revisions archived by
the 0001 trigger, MD_BARS_WRITE_LOCK) and quality. This module adds:

* `detect_gaps`: expected bar starts from the EXCHANGE CALENDAR (sessions only - weekends,
  holidays and closed periods are never gaps) minus the stored bar starts, merged into
  contiguous missing windows;
* `plan_windows`: gaps -> request windows capped at `max_bars` per request (pagination);
* `Backfiller.run`: gaps before -> backfill windows through HistoryService -> gaps after; the
  report keeps before / after / filled / still-missing per instrument (audit record).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from pqp.calendar import ExchangeCalendar
from pqp.core.enums import Interval, PriceAdjustment
from pqp.market_data.history.service import Mode
from pqp.storage.models import md


@dataclass(frozen=True)
class Gap:
    start: datetime  # first missing bar start
    end: datetime  # last missing bar start (inclusive)
    bars: int


def expected_starts(calendar: ExchangeCalendar, interval: Interval, start: datetime,
                    end: datetime, extended: bool = False) -> list[datetime]:  # fmt: skip
    idx = calendar.expected_bar_starts(interval, start, end, extended)
    return [t.to_pydatetime().astimezone(UTC) for t in idx]


def detect_gaps(expected: Sequence[datetime], stored: Sequence[datetime]) -> list[Gap]:
    """Contiguous runs of expected bar starts that are not stored."""
    have = set(stored)
    gaps: list[Gap] = []
    run: list[datetime] = []
    for t in expected:
        if t in have:
            if run:
                gaps.append(Gap(run[0], run[-1], len(run)))
                run = []
        else:
            run.append(t)
    if run:
        gaps.append(Gap(run[0], run[-1], len(run)))
    return gaps


def plan_windows(gaps: Sequence[Gap], expected: Sequence[datetime],
                 max_bars: int = 1000) -> list[tuple[datetime, datetime]]:  # fmt: skip
    """[start, end) request windows; a gap longer than max_bars is split (pagination). The window
    end is the NEXT expected bar start after the gap (or one past the last), never a guess."""
    if max_bars < 1:
        raise ValueError("max_bars must be >= 1")
    pos = {t: i for i, t in enumerate(expected)}
    out = []
    for g in gaps:
        i, j = pos[g.start], pos[g.end]
        while i <= j:
            k = min(i + max_bars - 1, j)
            stop = expected[k + 1] if k + 1 < len(expected) else expected[k] + timedelta(seconds=1)
            out.append((expected[i], stop))
            i = k + 1
    return out


class HistoryRunner(Protocol):
    async def run(self, instrument_ids: Sequence[int], interval: Interval, *, mode: Any = ...,
                  start: datetime | None = None, end: datetime | None = None,
                  source: str | None = None, corporate_actions: bool = True,
                  extended_hours: bool = False) -> Any: ...  # fmt: skip


@dataclass
class InstrumentBackfill:
    instrument_id: int
    expected: int
    gaps_before: list[Gap]
    windows: list[tuple[datetime, datetime]]
    gaps_after: list[Gap] = field(default_factory=list)
    runs: list[dict[str, Any]] = field(default_factory=list)

    @property
    def missing_before(self) -> int:
        return sum(g.bars for g in self.gaps_before)

    @property
    def missing_after(self) -> int:
        return sum(g.bars for g in self.gaps_after)

    def summary(self) -> dict[str, Any]:
        return {"instrument_id": self.instrument_id, "expected_bars": self.expected,
                "missing_before": self.missing_before, "missing_after": self.missing_after,
                "filled": self.missing_before - self.missing_after,
                "windows": [(a.isoformat(), b.isoformat()) for a, b in self.windows],
                "still_missing": [(g.start.isoformat(), g.end.isoformat(), g.bars)
                                  for g in self.gaps_after],
                "runs": self.runs}  # fmt: skip


class Backfiller:
    def __init__(self, session_factory: sessionmaker[Session], history: HistoryRunner,
                 calendar: ExchangeCalendar, *, max_bars: int = 1000,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self.sessions, self.history, self.calendar = session_factory, history, calendar
        self.max_bars = max_bars
        self.clock = clock or (lambda: datetime.now(UTC))

    def stored_starts(self, instrument_id: int, source: str, interval: Interval,
                      adjustment: PriceAdjustment, start: datetime,
                      end: datetime) -> list[datetime]:  # fmt: skip
        with self.sessions() as s:
            rows = s.execute(select(md.Bar.bar_start_ts).where(
                md.Bar.instrument_id == instrument_id, md.Bar.source == source,
                md.Bar.interval == interval.value, md.Bar.adjustment == adjustment.value,
                md.Bar.bar_start_ts >= start, md.Bar.bar_start_ts < end))  # fmt: skip
            return [r[0].astimezone(UTC) for r in rows]

    def assess(self, instrument_id: int, source: str, interval: Interval,
               adjustment: PriceAdjustment, start: datetime,
               end: datetime) -> tuple[list[datetime], list[Gap]]:  # fmt: skip
        exp = expected_starts(self.calendar, interval, start, end)
        return exp, detect_gaps(exp, self.stored_starts(instrument_id, source, interval,
                                                        adjustment, start, end))  # fmt: skip

    async def run(self, instrument_ids: Sequence[int], source: str, interval: Interval,
                  adjustment: PriceAdjustment, start: datetime,
                  end: datetime) -> list[InstrumentBackfill]:  # fmt: skip
        out = []
        for iid in instrument_ids:
            exp, before = self.assess(iid, source, interval, adjustment, start, end)
            windows = plan_windows(before, exp, self.max_bars)
            item = InstrumentBackfill(iid, len(exp), before, windows)
            for w0, w1 in item.windows:
                # FULL with the exact window: INCREMENTAL would move the start to the LAST stored
                # bar and never reach a gap in the middle of the history
                report = await self.history.run([iid], interval, mode=Mode.FULL, start=w0,
                                                end=w1, source=source,
                                                corporate_actions=False)  # fmt: skip
                item.runs.append(report.summary() if hasattr(report, "summary") else {})
            _, item.gaps_after = self.assess(iid, source, interval, adjustment, start, end)
            out.append(item)
        return out
