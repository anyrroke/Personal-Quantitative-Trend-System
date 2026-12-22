"""Historical bar ingestion: priority -> mapping -> fetch (retry, rate limit) -> raw ->
normalized upsert -> quality -> dq.

Each instrument is processed in its own transaction, so one failure never affects the
others. Sources are tried along the priority fallback chain; data of different sources is
stored side by side, never overwritten.
"""

import asyncio
import logging
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from pqp.calendar import ExchangeCalendar, get_calendar
from pqp.core.asset_profiles import profile_for
from pqp.core.enums import (
    AssetType,
    CheckType,
    DataCategory,
    Interval,
    PriceAdjustment,
    QualityStatus,
    Severity,
    VerificationStatus,
)
from pqp.core.models import Bar, CorporateAction, Instrument
from pqp.instruments import InstrumentRegistry
from pqp.market_data.history import store
from pqp.market_data.priority import PriorityRule, resolve_sources
from pqp.market_data.providers.base import (
    BarsRequest,
    Capability,
    CorporateActionsProvider,
    CorporateActionsRequest,
    HistoricalBarsProvider,
    SymbolRef,
)
from pqp.market_data.providers.errors import ProviderError
from pqp.market_data.providers.registry import ProviderRegistry
from pqp.market_data.quality.adjusted import PrimaryState, adjusted_statuses
from pqp.market_data.quality.bar_checks import check_bars
from pqp.market_data.quality.base import DEFAULT_THRESHOLDS, CheckContext, QualityIssue
from pqp.market_data.quality.revisions import detect_volume_regressions
from pqp.market_data.quality.rules import ACTIVE_BAR_RULES, RuleSet
from pqp.market_data.resilience import CircuitBreaker, RateLimiter, Sleep, call_with_retry
from pqp.storage.db import session_scope
from pqp.storage.locks import MD_BARS_WRITE_LOCK, LockNotAcquiredError, acquire_xact_lock
from pqp.storage.models import ref

log = logging.getLogger(__name__)

# Start of "everything" for full backfills of daily and longer bars.
EPOCH_START = datetime(1970, 1, 1, tzinfo=UTC)


class Mode(StrEnum):
    FULL = "full"
    INCREMENTAL = "incremental"


class Outcome(StrEnum):
    OK = "OK"
    PARTIAL = "PARTIAL"  # stored, but with gaps / unavailable ranges / quality errors
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


@dataclass
class InstrumentResult:
    instrument_id: int
    symbol: str
    asset_type: str
    interval: str
    outcome: Outcome = Outcome.SKIPPED
    source: str | None = None
    window: tuple[str, str] | None = None
    received: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    corporate_actions: int = 0
    missing_bars: int = 0
    quality_score: int | None = None
    issues: dict[str, int] = field(default_factory=dict)
    unavailable: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class RunReport:
    run_id: str
    mode: str
    started_at: str
    finished_at: str | None = None
    results: list[InstrumentResult] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        out: dict[str, Any] = {o.value: 0 for o in Outcome}
        for r in self.results:
            out[r.outcome.value] += 1
        out["bars_inserted"] = sum(r.inserted for r in self.results)
        out["bars_updated"] = sum(r.updated for r in self.results)
        out["bars_unchanged"] = sum(r.unchanged for r in self.results)
        out["missing_bars"] = sum(r.missing_bars for r in self.results)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "summary": self.summary()}


def load_priority_rules(session: Session) -> list[PriorityRule]:
    rows = session.scalars(select(ref.SourcePriority))
    return [
        PriorityRule(
            data_category=r.data_category,
            source=r.source,
            priority=r.priority,
            asset_type=r.asset_type,
            instrument_id=r.instrument_id,
            interval=r.interval,
            is_active=r.is_active,
        )
        for r in rows
    ]


def price_basis(asset_type: AssetType) -> tuple[PriceAdjustment, tuple[PriceAdjustment, ...]]:
    """(primary, extra) bases to request. Instruments without corporate actions (indices)
    are unadjusted by nature; others use the split-adjusted series plus the dividend-adjusted
    close when the vendor provides it."""
    if not profile_for(asset_type).has_corporate_actions:
        return PriceAdjustment.NONE, ()
    return PriceAdjustment.SPLIT, (PriceAdjustment.SPLIT_DIVIDEND,)


class HistoryService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        providers: ProviderRegistry,
        *,
        calendar: ExchangeCalendar | None = None,
        clock: Callable[[], datetime] | None = None,
        sleep: Sleep | None = None,
        circuit_threshold: int = 3,
        rules: RuleSet = ACTIVE_BAR_RULES,
        lock_mode: Literal["wait", "skip"] = "wait",
        lock_timeout_s: float = 300.0,
    ) -> None:
        """lock_mode: what a write transaction does while maintenance holds the shared
        md.bars write lock - "wait" (up to lock_timeout_s) or "skip" the instrument."""
        self.rules = rules
        self.lock_mode = lock_mode
        self.lock_timeout_s = lock_timeout_s
        self.session_factory = session_factory
        self.providers = providers
        self.calendar = calendar or get_calendar()
        self.clock = clock or (lambda: datetime.now(UTC))
        self._sleep: Sleep = sleep or asyncio.sleep
        self._circuit_threshold = circuit_threshold
        self._instances: dict[str, Any] = {}
        self._limiters: dict[str, RateLimiter] = {}
        self._breakers: dict[str, CircuitBreaker] = {}

    # ---- provider plumbing ------------------------------------------------------------------

    def _provider(self, code: str) -> Any:
        if code not in self._instances:
            self._instances[code] = self.providers.create(code)
            cfg = self.providers.config.get(code)
            self._limiters[code] = RateLimiter(cfg.rate_limits, sleep=self._sleep)
            self._breakers[code] = CircuitBreaker(code, self._circuit_threshold)
        return self._instances[code]

    async def _call(self, code: str, fn: Callable[[], Any]) -> Any:
        breaker = self._breakers[code]
        breaker.check()
        try:
            result = await call_with_retry(
                fn, self.providers.config.get(code).retry, self._limiters[code], sleep=self._sleep
            )
        except ProviderError as exc:
            breaker.record(exc)
            raise
        breaker.record(None)
        return result

    async def aclose(self) -> None:
        for provider in self._instances.values():
            await provider.aclose()

    # ---- planning ------------------------------------------------------------------------------

    def _sources(
        self, session: Session, instrument: Instrument, interval: Interval, only: str | None
    ) -> list[str]:
        available = set(
            self.providers.candidates(Capability.HISTORICAL_BARS, instrument.asset_type, interval)
        )
        if only is not None:
            return [only] if only in available else []
        chain = resolve_sources(
            load_priority_rules(session),
            DataCategory.BAR,
            asset_type=instrument.asset_type,
            instrument_id=instrument.instrument_id,
            interval=interval,
        )
        return [s for s in chain if s in available]

    def _window(
        self,
        session: Session,
        instrument: Instrument,
        source: str,
        interval: Interval,
        basis: PriceAdjustment,
        mode: Mode,
        start: datetime | None,
        end: datetime | None,
    ) -> tuple[datetime, datetime]:
        now = self.clock()
        end = min(end or now, now + timedelta(days=1))
        if mode is Mode.INCREMENTAL:
            last = store.latest_bar_start(
                session, instrument.instrument_id, source, interval, basis
            )
            if last is not None:
                # Re-fetch the last stored bar: it may have been provisional (is_final=False).
                start = max(start, last) if start else last
        if start is None:
            spec = self.providers.adapter_class(source)
            limit = None
            if spec is not None:
                cap = spec.descriptor.spec(Capability.HISTORICAL_BARS)
                limit = cap.max_history.get(interval) if cap else None
            start = now - limit if limit else EPOCH_START
        if interval in (Interval.W1, Interval.MO1):
            aligned = self.calendar.period_bar_start(interval, self.calendar.local_date(start))
            if aligned is not None and aligned < start:
                start = aligned
        return start, end

    # ---- run ------------------------------------------------------------------------------------

    async def run(
        self,
        instrument_ids: Sequence[int],
        interval: Interval,
        *,
        mode: Mode = Mode.INCREMENTAL,
        start: datetime | None = None,
        end: datetime | None = None,
        source: str | None = None,
        corporate_actions: bool = True,
        extended_hours: bool = False,
    ) -> RunReport:
        report = RunReport(
            run_id=str(uuid.uuid4()), mode=mode.value, started_at=self.clock().isoformat()
        )
        for instrument_id in instrument_ids:
            result = await self._one(
                instrument_id,
                interval,
                mode=mode,
                start=start,
                end=end,
                only=source,
                corporate_actions=corporate_actions,
                extended_hours=extended_hours,
            )
            log.info(
                "%s %s %s: %s +%d ~%d =%d missing=%d %s",
                result.symbol,
                interval,
                result.source,
                result.outcome,
                result.inserted,
                result.updated,
                result.unchanged,
                result.missing_bars,
                "; ".join(result.errors),
            )
            report.results.append(result)
        report.finished_at = self.clock().isoformat()
        return report

    def _record_skip(
        self,
        result: InstrumentResult,
        source: str,
        interval: Interval,
        *,
        mode: Mode,
        start: datetime | None,
        end: datetime | None,
    ) -> None:
        try:
            with session_scope(self.session_factory) as session:
                store.record_failure(
                    session,
                    source=source,
                    instrument_id=result.instrument_id,
                    interval=interval,
                    check_type=CheckType.MISSING,
                    severity=Severity.WARNING,
                    message="ingestion skipped: md.bars write lock held by maintenance",
                    details={
                        "kind": "skipped_write_lock",
                        "lock_key": MD_BARS_WRITE_LOCK,
                        "lock_mode": self.lock_mode,
                        "mode": mode.value,
                        "start": start.isoformat() if start else None,
                        "end": end.isoformat() if end else None,
                        "written": False,
                    },
                )
        except Exception:
            log.exception("could not record skipped ingestion for %s", result.symbol)
            result.errors.append("skip could not be recorded in dq.events")

    async def _one(
        self,
        instrument_id: int,
        interval: Interval,
        *,
        mode: Mode,
        start: datetime | None,
        end: datetime | None,
        only: str | None,
        corporate_actions: bool,
        extended_hours: bool,
    ) -> InstrumentResult:
        with session_scope(self.session_factory) as session:
            registry = InstrumentRegistry(session, actor="history")
            instrument = registry.get(instrument_id)
            result = InstrumentResult(
                instrument_id=instrument_id,
                symbol=instrument.canonical_symbol,
                asset_type=instrument.asset_type.value,
                interval=interval.value,
            )
            sources = self._sources(session, instrument, interval, only)
            if not sources:
                result.errors.append("no available source supports this request")
        for source in sources:
            try:
                await self._from_source(
                    result,
                    instrument,
                    interval,
                    source,
                    mode=mode,
                    start=start,
                    end=end,
                    corporate_actions=corporate_actions,
                    extended_hours=extended_hours,
                )
                return result
            except LockNotAcquiredError as exc:
                # The write transaction has already been rolled back in full (the lock is its
                # first statement), so nothing from this fetch reached raw/md/dq. The skip is
                # recorded afterwards in its own transaction; the next run re-fetches the
                # window because nothing was stored.
                result.outcome = Outcome.SKIPPED
                result.errors.append(f"skipped: {exc} (maintenance in progress); nothing written")
                self._record_skip(result, source, interval, mode=mode, start=start, end=end)
                return result
            except ProviderError as exc:
                result.errors.append(str(exc))
                result.outcome = Outcome.FAILED
                with session_scope(self.session_factory) as session:
                    store.record_failure(
                        session,
                        source=source,
                        instrument_id=instrument_id,
                        interval=interval,
                        check_type=CheckType.CONNECTION,
                        message=f"fetch failed: {exc}",
                        details={"error": type(exc).__name__, "retryable": exc.retryable},
                    )
            except Exception as exc:
                log.exception(
                    "unexpected failure for %s from %s", instrument.canonical_symbol, source
                )
                result.errors.append(f"{source}: unexpected {type(exc).__name__}: {exc}")
                result.outcome = Outcome.FAILED
        if not sources:
            result.outcome = Outcome.SKIPPED
        return result

    async def _from_source(
        self,
        result: InstrumentResult,
        instrument: Instrument,
        interval: Interval,
        source: str,
        *,
        mode: Mode,
        start: datetime | None,
        end: datetime | None,
        corporate_actions: bool,
        extended_hours: bool,
    ) -> None:
        provider: HistoricalBarsProvider = self._provider(source)
        basis, extra = price_basis(instrument.asset_type)
        if interval.is_intraday:
            extra = ()  # Yahoo-style adjusted closes are daily concepts; keep intraday lean
        with session_scope(self.session_factory) as session:
            registry = InstrumentRegistry(session, actor="history")
            mapping = registry.active_mapping(instrument.instrument_id, source)
            if mapping is None or mapping.vendor_symbol is None:
                raise _NoMapping(source, "no vendor symbol mapped")
            if mapping.verification_status is VerificationStatus.FAILED:
                raise _NoMapping(source, f"mapping {mapping.vendor_symbol} marked FAILED")
            window = self._window(session, instrument, source, interval, basis, mode, start, end)
        symbol = SymbolRef(
            instrument_id=instrument.instrument_id,
            vendor_symbol=mapping.vendor_symbol,
            asset_type=instrument.asset_type,
            verification=mapping.verification_status,
            attributes=mapping.attributes,
        )
        result.source = source
        result.window = (window[0].isoformat(), window[1].isoformat())
        if window[1] <= window[0]:
            result.outcome = Outcome.OK
            return
        request = BarsRequest(
            symbol=symbol,
            interval=interval,
            start=window[0],
            end=window[1],
            adjustment=basis,
            also_adjustments=extra,
            extended_hours=extended_hours,
        )
        fetched = await self._call(source, lambda: provider.fetch_bars(request))

        actions_result = None
        if (
            corporate_actions
            and not interval.is_intraday
            and isinstance(provider, CorporateActionsProvider)
            and provider.descriptor.supports(Capability.CORPORATE_ACTIONS, instrument.asset_type)
        ):
            ca_request = CorporateActionsRequest(
                symbol=symbol, start=window[0].date(), end=(window[1] + timedelta(days=1)).date()
            )
            actions_result = await self._call(
                source, lambda: provider.fetch_corporate_actions(ca_request)
            )

        with session_scope(self.session_factory) as session:
            # First statement of the write transaction: the lock shared with maintenance
            # apply/rollback; released automatically at commit/rollback.
            acquire_xact_lock(
                session,
                MD_BARS_WRITE_LOCK,
                wait=self.lock_mode == "wait",
                timeout_s=self.lock_timeout_s if self.lock_mode == "wait" else None,
            )
            regressions: list[QualityIssue] = []
            for batch in fetched.batches:
                raw_id = store.insert_raw(session, batch.raw, instrument.instrument_id)
                records = [b.model_copy(update={"raw_ref_id": raw_id}) for b in batch.records]
                result.received += len(records)
                if profile_for(instrument.asset_type).expects_volume:
                    primary = [r for r in records if r.adjustment is basis]
                    stored = store.load_stored_versions(session, primary)
                    regressions.extend(detect_volume_regressions(stored, primary, rules=self.rules))
                counts = store.upsert_bars(session, records)
                result.inserted += counts.inserted
                result.updated += counts.updated
                result.unchanged += counts.unchanged
            if actions_result is not None:
                for batch in actions_result.batches:
                    raw_id = store.insert_raw(session, batch.raw, instrument.instrument_id)
                    records = [a.model_copy(update={"raw_ref_id": raw_id}) for a in batch.records]
                    result.corporate_actions += store.upsert_corporate_actions(
                        session, records
                    ).inserted
            result.unavailable = list(fetched.unavailable)
            issues = self._quality(
                session,
                instrument,
                interval,
                source,
                basis,
                extra,
                window,
                extended_hours,
                result,
                regressions,
            )
            if fetched.unavailable:
                issues.extend(
                    QualityIssue(
                        check_type=CheckType.MISSING,
                        severity=Severity.INFO,
                        message=text,
                        source=source,
                        instrument_id=instrument.instrument_id,
                        interval=interval,
                    )
                    for text in fetched.unavailable
                )
            store.insert_quality_events(session, issues, DataCategory.BAR)
        errors = result.issues.get(Severity.ERROR.value, 0) + result.issues.get(
            Severity.CRITICAL.value, 0
        )
        result.outcome = Outcome.PARTIAL if (errors or result.missing_bars) else Outcome.OK

    def _quality(
        self,
        session: Session,
        instrument: Instrument,
        interval: Interval,
        source: str,
        basis: PriceAdjustment,
        extra: tuple[PriceAdjustment, ...],
        window: tuple[datetime, datetime],
        extended_hours: bool,
        result: InstrumentResult,
        regressions: Sequence[QualityIssue] = (),
    ) -> list[QualityIssue]:
        iid = instrument.instrument_id
        bars = store.load_bars(session, iid, source, interval, basis, *window)
        if not bars:
            return []
        adjusted = (
            store.load_bars(session, iid, source, interval, PriceAdjustment.SPLIT_DIVIDEND, *window)
            if PriceAdjustment.SPLIT_DIVIDEND in extra
            else []
        )
        ctx = CheckContext(
            instrument_id=iid,
            profile=profile_for(instrument.asset_type),
            thresholds=DEFAULT_THRESHOLDS.get(
                instrument.asset_type, DEFAULT_THRESHOLDS[AssetType.STOCK]
            ),
            interval=interval,
        )
        actions = store.load_corporate_actions(session, iid, source)
        # Completeness only for closed periods: the current, still-forming bar is not "missing".
        now = self.clock()
        checked = check_bars(
            bars,
            ctx,
            self.calendar,
            source=source,
            window=(window[0], min(window[1], now)),
            history=store.load_history(session, iid, source, interval, basis, window[0]),
            adjusted=adjusted,
            actions=actions,
            extended_hours=extended_hours,
            now=now,
            rules=self.rules,
            extra_issues=regressions,
        )
        statuses = checked.statuses(bars)
        store.set_bar_quality(session, (iid, source, interval, basis), statuses)
        extra_issues = self._adjusted_quality(
            session, instrument, interval, source, bars, statuses, adjusted, actions
        )
        score, components = checked.score(bars)
        stored_components: dict[str, Any] = {**components, "rule_version": self.rules.version}
        store.insert_quality_score(
            session,
            source=source,
            instrument_id=iid,
            interval=interval,
            window_start=window[0],
            window_end=min(window[1], now),
            score=score,
            components=stored_components,
        )
        result.quality_score = score
        result.missing_bars = checked.expected - checked.present
        all_issues = [*checked.issues, *extra_issues]
        for issue in all_issues:
            result.issues[issue.severity.value] = result.issues.get(issue.severity.value, 0) + 1
        return all_issues

    def _adjusted_quality(
        self,
        session: Session,
        instrument: Instrument,
        interval: Interval,
        source: str,
        bars: Sequence[Bar],
        statuses: Mapping[datetime, tuple[QualityStatus, int]],
        adjusted: Sequence[Bar],
        actions: Sequence[CorporateAction],
    ) -> list[QualityIssue]:
        """Status for SPLIT_DIVIDEND rows, inherited from their primary bars (quality.adjusted).
        Findings of the adjusted rows themselves (not plain inheritance) become dq events."""
        if not adjusted:
            return []
        primary = {b.bar_start_ts: PrimaryState(b.close, statuses[b.bar_start_ts][0]) for b in bars}
        decisions = adjusted_statuses(primary, adjusted, actions, interval, self.calendar)
        store.set_bar_quality(
            session,
            (instrument.instrument_id, source, interval, PriceAdjustment.SPLIT_DIVIDEND),
            {ts: (d.status, d.score) for ts, d in decisions.items()},
        )
        issues = []
        for ts, d in decisions.items():
            own_finding = d.primary_status is QualityStatus.VALID
            if own_finding and d.status in (QualityStatus.SUSPECT, QualityStatus.INVALID):
                severity = Severity.ERROR if d.status is QualityStatus.INVALID else Severity.WARNING
                issues.append(
                    QualityIssue(
                        check_type=CheckType.PRICE_ANOMALY,
                        severity=severity,
                        message=f"adjusted close: {'; '.join(d.reasons)}",
                        source=source,
                        instrument_id=instrument.instrument_id,
                        interval=interval,
                        affected_from=ts,
                        affected_to=ts,
                        record_ref={
                            "table": "md.bars",
                            "bar_start_ts": ts.isoformat(),
                            "adjustment": PriceAdjustment.SPLIT_DIVIDEND.value,
                        },
                        details={
                            "kind": "adjustment",
                            "rule_version": self.rules.version,
                            "factor": str(d.factor) if d.factor is not None else None,
                        },
                    )
                )
        return issues


class _NoMapping(ProviderError):
    """No usable vendor mapping for this source (not a vendor failure)."""


def parse_day(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.combine(date.fromisoformat(value), datetime.min.time(), tzinfo=UTC)
