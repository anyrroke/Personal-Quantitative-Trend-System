"""PitIngestionService: fetch -> standardize -> atomic store write -> quality report (P2 R2).

Orchestration only. Sources are injected as contract Protocols (XbrlFactsSource,
MacroVintageSource from providers.base); HTTP, retries and rate limiting live in the adapters'
JsonHttpClient, construction and the disabled / credential checks in ProviderRegistry (see
`wiring`). This module imports none of them (architecture test).

Atomicity: one company or one series is a unit. Every request of the unit (all pages
included) must succeed and parse before anything is written; the whole unit is then written
in one `add_many`. A unit that fails at any step writes nothing and is reported FAILED with
the reason - there is no "partially succeeded" status. Other units of a batch continue.
Re-ingesting a unit is idempotent (the store deduplicates records and events).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum
from functools import partial
from typing import Any

from pqp.core.errors import PQPError
from pqp.market_data.fundamentals.normalize import standardize
from pqp.market_data.fundamentals.quality import QualityReport, fred_report, sec_report
from pqp.market_data.macro.normalize import to_versions
from pqp.market_data.pit.store import AddStats, PitVersion, PointInTimeStore
from pqp.market_data.providers.base import MacroRequest, MacroVintageSource, XbrlFactsSource
from pqp.market_data.providers.errors import ProviderError


class UnitStatus(StrEnum):
    COMPLETE = "COMPLETE"
    FAILED = "FAILED"


class UnitKind(StrEnum):
    SEC_COMPANY = "SEC_COMPANY"
    FRED_SERIES = "FRED_SERIES"


@dataclass(frozen=True, slots=True)
class IngestReport:
    kind: UnitKind
    unit: str  # CIK or series id
    source: str
    status: UnitStatus
    started_at: datetime
    finished_at: datetime
    stats: AddStats | None = None  # None when nothing was written
    quality: QualityReport | None = None
    error: str | None = None
    error_type: str | None = None
    retryable: bool | None = None  # the final error's classification (None: not a provider error)

    @property
    def complete(self) -> bool:
        return self.status is UnitStatus.COMPLETE

    def to_dict(self) -> dict[str, Any]:
        out = {
            "kind": self.kind.value,
            "unit": self.unit,
            "source": self.source,
            "status": self.status.value,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat(),
            "error": self.error,
            "error_type": self.error_type,
            "retryable": self.retryable,
            "stats": asdict(self.stats) if self.stats else None,
        }
        if self.quality is not None:
            out["quality"] = {
                "counts": dict(self.quality.counts),
                "issues": list(self.quality.issues),
            }
        return out


@dataclass(frozen=True, slots=True)
class BatchReport:
    reports: tuple[IngestReport, ...] = field(default_factory=tuple)

    @property
    def complete(self) -> bool:
        return all(r.complete for r in self.reports)

    @property
    def failed(self) -> tuple[IngestReport, ...]:
        return tuple(r for r in self.reports if not r.complete)

    def summary(self) -> dict[str, int]:
        return {
            "units": len(self.reports),
            "complete": sum(r.complete for r in self.reports),
            "failed": len(self.failed),
        }


class PitIngestionService:
    def __init__(
        self,
        store: PointInTimeStore,
        *,
        sec: XbrlFactsSource | None = None,
        fred: MacroVintageSource | None = None,
        concurrency: int = 4,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        self.store = store
        self.sec = sec
        self.fred = fred
        self._concurrency = concurrency
        self._clock = clock or (lambda: datetime.now(UTC))

    # ---- units -----------------------------------------------------------------------------

    async def ingest_company(self, cik: str) -> IngestReport:
        if self.sec is None:
            raise PQPError("no SEC source configured for this service")
        source = self.sec
        started = self._clock()
        try:
            bundle = await source.fetch_xbrl_company(cik)
            std = standardize(bundle.facts.records, bundle.fiscal_year_end)
            versions = std.versions()
            stats = self._commit(versions)
        except (PQPError, ValueError) as exc:
            return self._failed(UnitKind.SEC_COMPANY, cik, source.code, started, exc)
        quality = sec_report(std, bundle.facts.unavailable, stats)
        return IngestReport(UnitKind.SEC_COMPANY, bundle.cik, source.code, UnitStatus.COMPLETE,
                            started, self._clock(), stats, quality)  # fmt: skip

    async def ingest_series(
        self, series_id: str, start: date | None = None, end: date | None = None
    ) -> IngestReport:
        if self.fred is None:
            raise PQPError("no FRED source configured for this service")
        source = self.fred
        started = self._clock()
        try:
            info, _ = await source.fetch_series_info(series_id)
            rows = await source.fetch_vintages(
                MacroRequest(source_series_id=series_id, start=start, end=end, vintages=True)
            )
            versions, issues = to_versions(rows.records, info)
            stats = self._commit(versions)
        except (PQPError, ValueError) as exc:
            return self._failed(UnitKind.FRED_SERIES, series_id, source.code, started, exc)
        quality = fred_report(versions, [*rows.unavailable, *issues], stats)
        return IngestReport(UnitKind.FRED_SERIES, series_id, source.code, UnitStatus.COMPLETE,
                            started, self._clock(), stats, quality)  # fmt: skip

    # ---- batches ---------------------------------------------------------------------------

    async def ingest_companies(self, ciks: Iterable[str]) -> BatchReport:
        return await self._batch([partial(self.ingest_company, c) for c in ciks])

    async def ingest_series_many(
        self, series_ids: Iterable[str], start: date | None = None, end: date | None = None
    ) -> BatchReport:
        return await self._batch([partial(self.ingest_series, s, start, end) for s in series_ids])

    async def _batch(self, units: Sequence[Callable[[], Awaitable[IngestReport]]]) -> BatchReport:
        """Units run concurrently (bounded); the shared rate limiter keeps the provider's rate.
        Each unit commits on its own; the store's results do not depend on commit order."""
        gate = asyncio.Semaphore(self._concurrency)

        async def one(unit: Callable[[], Awaitable[IngestReport]]) -> IngestReport:
            async with gate:
                return await unit()

        return BatchReport(tuple(await asyncio.gather(*(one(u) for u in units))))

    # ---- helpers ---------------------------------------------------------------------------

    def _commit(self, versions: list[PitVersion]) -> AddStats:
        """All-or-nothing: every version is validated (record id computed) before the first
        write; the write itself is one synchronous add_many (no await - nothing interleaves)."""
        for v in versions:
            _ = v.record_id
        return self.store.add_many(versions)

    def _failed(
        self, kind: UnitKind, unit: str, source: str, started: datetime, exc: Exception
    ) -> IngestReport:
        return IngestReport(
            kind, unit, source, UnitStatus.FAILED, started, self._clock(),
            error=str(exc), error_type=type(exc).__name__,
            retryable=exc.retryable if isinstance(exc, ProviderError) else None,
        )  # fmt: skip
