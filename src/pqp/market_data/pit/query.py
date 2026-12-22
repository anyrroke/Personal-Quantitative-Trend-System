"""Unified point-in-time query interface over SEC and FRED facts (P2-3, R1 two time axes).

Every method takes `as_of` (market time) and optionally `known_at` (system time) and `mode`.
Results are `PitValue` or `PitConflict` (DEFAULT) - in STRICT mode a conflict raises
`PitConflictError`. Derived financials are recomputed from what was visible / known then.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from pqp.core.fiscal import PeriodKind
from pqp.market_data.fundamentals import derive
from pqp.market_data.fundamentals.normalize import DATASET as SEC
from pqp.market_data.macro.normalize import DATASET as FRED
from pqp.market_data.pit.store import (
    ConflictRecord,
    LogicalKey,
    Mode,
    PitConflict,
    PitConflictError,
    PitResult,
    PointInTimeStore,
    PublicationEventView,
    SeriesKey,
    TimelineSegment,
)

VersionView = TimelineSegment  # backwards-compatible name


class PitQuery:
    def __init__(self, store: PointInTimeStore) -> None:
        self.store = store

    @staticmethod
    def _check(result: PitResult, mode: Mode) -> PitResult:
        if mode is Mode.STRICT and isinstance(result, PitConflict):
            raise PitConflictError(result)
        return result

    # ---- SEC -------------------------------------------------------------------------------

    def financials(
        self,
        cik: str,
        metric: str,
        kind: PeriodKind,
        as_of: datetime,
        known_at: datetime | None = None,
        mode: Mode = Mode.DEFAULT,
    ) -> list[PitResult]:
        """One result per period of `kind`, oldest period first."""
        out = []
        for key in self.store.keys(SEC, cik, metric):
            if key[3][0] != kind.value:
                continue
            r = self.store.resolve(key, as_of, known_at, mode)
            if r is not None:
                out.append(r)
        return sorted(out, key=lambda r: (str(r.period[2]), str(r.period[1] or date.min)))

    def latest_financial(
        self,
        cik: str,
        metric: str,
        kind: PeriodKind,
        as_of: datetime,
        known_at: datetime | None = None,
        mode: Mode = Mode.DEFAULT,
    ) -> PitResult | None:
        rows = self.financials(cik, metric, kind, as_of, known_at, mode)
        return rows[-1] if rows else None

    def quarters(
        self, cik: str, metric: str, as_of: datetime, known_at: datetime | None = None
    ) -> list[derive.DerivedValue]:
        return derive.quarters(self.store, cik, metric, as_of, known_at)

    def ttm(
        self, cik: str, metric: str, as_of: datetime, known_at: datetime | None = None
    ) -> derive.DerivedValue:
        return derive.ttm(self.store, cik, metric, as_of, known_at)

    def ytd(
        self, cik: str, metric: str, as_of: datetime, known_at: datetime | None = None
    ) -> derive.DerivedValue | None:
        return derive.ytd(self.store, cik, metric, as_of, known_at)

    def derived(
        self,
        cik: str,
        name: str,
        period: tuple[str, date | None, date],
        as_of: datetime,
        known_at: datetime | None = None,
    ) -> derive.DerivedValue:
        return derive.derived(self.store, cik, name, period, as_of, known_at)

    # ---- FRED ------------------------------------------------------------------------------

    def macro(
        self,
        series_id: str,
        as_of: datetime,
        start: date | None = None,
        end: date | None = None,
        known_at: datetime | None = None,
        mode: Mode = Mode.DEFAULT,
    ) -> list[tuple[date, Decimal | None, PitResult]]:
        """(observation_date, value, result). Observations not yet public are absent; a
        conflict appears with value None and a PitConflict result (never a chosen value)."""
        out = []
        for key in self.store.keys(FRED, series_id, "value"):
            obs = key[3][0]
            assert isinstance(obs, date)
            if (start and obs < start) or (end and obs > end):
                continue
            r = self.store.resolve(key, as_of, known_at, mode)
            if r is not None:
                out.append((obs, r.value, r))
        return sorted(out, key=lambda row: row[0])

    # ---- history and audit -------------------------------------------------------------------

    def history(self, key: SeriesKey, known_at: datetime | None = None) -> list[TimelineSegment]:
        """Effective segments of one series key (contiguous, non-overlapping, positive)."""
        return self.store.timeline(key, known_at)

    def publication_history(
        self, logical_key: LogicalKey, known_at: datetime | None = None
    ) -> list[PublicationEventView]:
        return self.store.publication_history(logical_key, known_at)

    def conflicts(self, known_at: datetime | None = None) -> list[ConflictRecord]:
        return self.store.conflicts(known_at)
