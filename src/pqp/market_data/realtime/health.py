"""Provider health and watchdog (Phase 3D WP3D-3, NON-PERSISTENT).

`ProviderHealthBook` observes every FetchRecord (an IngestionOrchestrator observer) plus
stream connection events, and assesses each provider as HEALTHY / DEGRADED / UNAVAILABLE /
UNKNOWN, with the conditions a dashboard must keep apart (no source, unauthorized, connection
failed, rate limited, delayed, frozen, bad quality ...).

HEALTHY needs positive evidence, never just a successful call ("HTTP 200"): the last fetch
succeeded, delivered VALID data with a known vendor event time from a known feed type, the
data is fresh, nothing is missing and the price is not frozen. A provider never called is
UNKNOWN; repeated failures or an authorization error make it UNAVAILABLE; anything else that
is not HEALTHY is DEGRADED.

`Watchdog.check` detects lost worker heartbeats, timed-out task runs, providers without new
data, consecutive failures and abnormal data latency. Every finding is an `AlertEvent` (raised
once per episode, cleared when the condition ends). Restarts / cancellations are bounded: at
most `max_restarts` per subject within `restart_window_s`, then RESTART_LIMIT_REACHED and no
further restart (no restart loop). All state is in memory and lost on restart.
"""

from __future__ import annotations

import itertools
from collections import Counter, deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from pqp.core.enums import QualityStatus
from pqp.market_data.brokers.quality import FrozenPriceDetector, check_quote
from pqp.market_data.providers.base import FeedType, QuoteObservation, TimestampBasis
from pqp.market_data.quality.base import status_for
from pqp.market_data.realtime.events import HealthEvent, HealthEventKind
from pqp.market_data.realtime.tasks import (
    ErrorClass,
    FetchRecord,
    TaskRun,
    TaskState,
    error_code,
)


class HealthStatus(StrEnum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    UNAVAILABLE = "UNAVAILABLE"
    UNKNOWN = "UNKNOWN"


class Condition(StrEnum):
    """What a monitoring view must distinguish (several can hold at once)."""

    NO_SOURCE = "NO_SOURCE"  # no provider configured at all
    NEVER_FETCHED = "NEVER_FETCHED"
    UNAUTHORIZED = "UNAUTHORIZED"  # AUTH / PERMISSION error
    CONNECTION_FAILED = "CONNECTION_FAILED"  # transient errors / stream disconnected
    RATE_LIMITED = "RATE_LIMITED"
    DATA_FORMAT_ERROR = "DATA_FORMAT_ERROR"
    NO_DATA_RETURNED = "NO_DATA_RETURNED"  # call succeeded, requested data missing
    DELAYED = "DELAYED"  # delayed / delayed-frozen feed
    FROZEN = "FROZEN"  # frozen feed or frozen price
    FEED_UNKNOWN = "FEED_UNKNOWN"  # vendor does not say: never treated as real time
    EVENT_TIME_UNKNOWN = "EVENT_TIME_UNKNOWN"
    STALE_DATA = "STALE_DATA"
    BAD_QUALITY = "BAD_QUALITY"  # SUSPECT / INVALID data
    HIGH_LATENCY = "HIGH_LATENCY"
    INCOMPLETE = "INCOMPLETE"  # some requested instruments failed


DELAYED_FEEDS = frozenset({FeedType.DELAYED.value, FeedType.DELAYED_FROZEN.value})
FEED_DELAY_ALLOWANCE = timedelta(minutes=20)


@dataclass
class ProviderHealthStats:
    provider: str
    attempts: int = 0
    successes: int = 0
    failures: int = 0
    consecutive_failures: int = 0
    rate_limited: int = 0
    disconnects: int = 0
    reconnects: int = 0
    last_success: datetime | None = None
    last_failure: datetime | None = None
    last_error: str | None = None
    last_error_class: str | None = None
    request_latency_last_s: float | None = None
    request_latency_max_s: float | None = None
    data_latency_last_s: float | None = None  # received_at - event_time; None = unknown
    last_event_time: datetime | None = None
    last_received_at: datetime | None = None
    last_valid_data_at: datetime | None = None
    last_feed: str | None = None
    last_quality: str | None = None
    last_flags: tuple[str, ...] = ()
    last_event_known: bool = True  # the latest successful record carried a vendor event time
    feed_types: Counter[str] = field(default_factory=Counter)
    connected: bool | None = None  # None: no stream
    frozen: set[int] = field(default_factory=set)  # instruments with a frozen price
    recent_ok: deque[bool] = field(default_factory=lambda: deque(maxlen=50))
    ignored_events: int = 0  # duplicate / out-of-order health events (never applied)


class ProviderHealthBook:
    def __init__(self, *, clock: Callable[[], datetime] | None = None,
                 freshness: timedelta = timedelta(minutes=2), unavailable_after: int = 3,
                 max_data_latency: timedelta = timedelta(seconds=60),
                 frozen_repeats: int = 5) -> None:  # fmt: skip
        self.clock = clock or (lambda: datetime.now(UTC))
        self.freshness, self.unavailable_after = freshness, unavailable_after
        self.max_data_latency = max_data_latency
        self._frozen = FrozenPriceDetector(frozen_repeats)
        self.stats: dict[str, ProviderHealthStats] = {}
        self._last_seq: dict[tuple[str, str], int] = {}

    def provider(self, code: str) -> ProviderHealthStats:
        if code not in self.stats:
            self.stats[code] = ProviderHealthStats(code)
        return self.stats[code]

    # ---- observation -------------------------------------------------------------------------

    def observe(self, record: FetchRecord, request_latency_s: float | None) -> None:
        """FetchObserver for IngestionOrchestrator."""
        s = self.provider(record.provider_id)
        s.attempts += 1
        if request_latency_s is not None:
            s.request_latency_last_s = round(request_latency_s, 6)
            s.request_latency_max_s = max(s.request_latency_max_s or 0.0, s.request_latency_last_s)
        s.recent_ok.append(record.ok)
        if record.error_code is not None:
            s.failures += 1
            s.consecutive_failures += 1
            s.last_failure = record.completed_at
            s.last_error = record.error_code
            s.last_error_class = record.error_code.split(":", 1)[0]
            if s.last_error_class == ErrorClass.RATE_LIMIT.value:
                s.rate_limited += 1
            s.last_flags = record.flags
            return
        s.successes += 1
        s.consecutive_failures = 0
        s.last_success = record.completed_at
        s.last_error_class = None
        s.last_feed = record.feed_type
        if record.feed_type:
            s.feed_types[record.feed_type] += 1
        s.last_quality = record.data_quality.value if record.data_quality else None
        s.last_flags = record.flags
        s.last_received_at = record.received_at
        s.last_event_known = record.event_time is not None
        if record.event_time is not None and (
            s.last_event_time is None or record.event_time > s.last_event_time
        ):
            s.last_event_time = record.event_time  # fmt: skip
        s.data_latency_last_s = (
            (record.received_at - record.event_time).total_seconds()
            if record.event_time is not None and record.received_at is not None else None
        )  # fmt: skip
        if record.data_quality is QualityStatus.VALID and record.event_time is not None:
            s.last_valid_data_at = record.completed_at
        if isinstance(record.normalized, QuoteObservation):
            if self._frozen.observe(record.normalized):
                s.frozen.add(record.instrument_id)
            else:
                s.frozen.discard(record.instrument_id)

    # ---- Phase 3D-R1 bridges (engine runners and streams) ------------------------------------

    def publish_health(self, event: HealthEvent) -> bool:
        """HealthEventSink. Idempotent: a seq that is not newer than the last one seen from the
        same (provider, origin) is ignored (duplicate / out of order) and counted - it never
        changes the connection state, so a late CONNECTED cannot fake a recovery."""
        key = (event.provider, event.origin)
        if event.seq <= self._last_seq.get(key, 0):
            self.provider(event.provider).ignored_events += 1
            return False
        self._last_seq[key] = event.seq
        if event.kind in (HealthEventKind.CONNECTED, HealthEventKind.RECONNECTED):
            self.connection(event.provider, True)
        elif event.kind in (HealthEventKind.DISCONNECTED, HealthEventKind.FAILED):
            self.connection(event.provider, False)
        else:  # STOPPED: deliberate - no longer a stream to judge, not a failure
            self.provider(event.provider).connected = None
        return True

    def observe_quote(self, provider: str, obs: QuoteObservation, now: datetime) -> None:
        """An engine / stream quote goes through the SAME judgement as an orchestrator fetch."""
        known = obs.timestamp_basis is not TimestampBasis.RECEIVED
        quality = status_for(check_quote(obs, now))
        rec = FetchRecord("engine", 1, provider, obs.quote.instrument_id, obs.vendor_symbol,
                          "QUOTE", now, now, now, obs.quote.received_at,
                          obs.quote.source_ts if known else None, quality, obs.feed.value, None,
                          obs.timestamp_basis.value, flags=() if known else ("EVENT_TIME_UNKNOWN",),
                          normalized=obs)  # fmt: skip
        self.observe(rec, None)

    def observe_failure(self, provider: str, exc: BaseException, now: datetime) -> None:
        self.observe(FetchRecord("engine", 1, provider, 0, "*", "QUOTE", now, now, now, None,
                                 None, None, None, error_code(exc)), None)  # fmt: skip

    def connection(self, provider: str, connected: bool) -> None:
        s = self.provider(provider)
        if s.connected is True and not connected:
            s.disconnects += 1
        elif s.connected is False and connected:
            s.reconnects += 1
        s.connected = connected

    # ---- assessment (pure read) ----------------------------------------------------------------

    def assess(self, code: str, now: datetime | None = None) -> dict[str, Any]:
        now = now or self.clock()
        s = self.stats.get(code)
        if s is None or s.attempts == 0:
            return {"provider": code, "status": HealthStatus.UNKNOWN.value,
                    "conditions": [Condition.NEVER_FETCHED.value], "reasons": ["never fetched"],
                    "metrics": _metrics(s or ProviderHealthStats(code))}  # fmt: skip
        cond: list[Condition] = []
        reasons: list[str] = []
        err = s.last_error_class if s.consecutive_failures else None
        if err in (ErrorClass.AUTH.value, ErrorClass.PERMISSION.value):
            cond.append(Condition.UNAUTHORIZED)
        elif err == ErrorClass.TRANSIENT.value or s.connected is False:
            cond.append(Condition.CONNECTION_FAILED)
        elif err == ErrorClass.RATE_LIMIT.value:
            cond.append(Condition.RATE_LIMITED)
        elif err == ErrorClass.FORMAT.value:
            cond.append(Condition.NO_DATA_RETURNED if "NO_DATA_RETURNED" in s.last_flags
                        else Condition.DATA_FORMAT_ERROR)  # fmt: skip
        if s.last_feed in DELAYED_FEEDS:
            cond.append(Condition.DELAYED)
        if s.last_feed == FeedType.FROZEN.value or s.frozen:
            cond.append(Condition.FROZEN)
        if s.last_feed == FeedType.UNKNOWN.value:
            cond.append(Condition.FEED_UNKNOWN)
        if s.successes and (s.last_event_time is None or not s.last_event_known):
            cond.append(Condition.EVENT_TIME_UNKNOWN)
        allowance = self.freshness + (FEED_DELAY_ALLOWANCE if s.last_feed in DELAYED_FEEDS
                                      else timedelta(0))  # fmt: skip
        if s.last_event_time is not None and now - s.last_event_time > allowance:
            cond.append(Condition.STALE_DATA)
        if s.last_quality in (QualityStatus.SUSPECT.value, QualityStatus.INVALID.value):
            cond.append(Condition.BAD_QUALITY)
        limit = self.max_data_latency + (FEED_DELAY_ALLOWANCE if s.last_feed in DELAYED_FEEDS
                                         else timedelta(0))  # fmt: skip
        if s.data_latency_last_s is not None and s.data_latency_last_s > limit.total_seconds():
            cond.append(Condition.HIGH_LATENCY)
        if s.recent_ok and not all(s.recent_ok):
            cond.append(Condition.INCOMPLETE)
        if s.consecutive_failures:
            reasons.append(f"{s.consecutive_failures} consecutive failure(s): {s.last_error}")
        unauthorized = Condition.UNAUTHORIZED in cond
        if s.consecutive_failures >= self.unavailable_after or unauthorized or not s.successes:
            status = HealthStatus.UNAVAILABLE
        else:
            fresh_valid = (s.last_valid_data_at is not None and s.last_event_time is not None
                           and now - s.last_event_time <= allowance)  # fmt: skip
            blocking = set(cond) - {Condition.DELAYED}
            status = HealthStatus.HEALTHY if fresh_valid and not blocking else HealthStatus.DEGRADED
            if status is HealthStatus.DEGRADED and not fresh_valid:
                reasons.append("no fresh VALID data with a known event time")
        reasons += [f"condition {c.value}" for c in cond]
        return {"provider": code, "status": status.value, "conditions": [c.value for c in cond],
                "reasons": reasons, "metrics": _metrics(s)}  # fmt: skip

    def report(self, configured: Iterable[str], now: datetime | None = None) -> dict[str, Any]:
        codes = sorted(set(configured) | set(self.stats))
        if not codes:
            return {"overall": HealthStatus.UNKNOWN.value, "providers": [],
                    "conditions": [Condition.NO_SOURCE.value]}  # fmt: skip
        providers = [self.assess(c, now) for c in codes]
        statuses = {p["status"] for p in providers}
        overall = (HealthStatus.HEALTHY if statuses == {HealthStatus.HEALTHY.value} else
                   HealthStatus.UNAVAILABLE if statuses == {HealthStatus.UNAVAILABLE.value} else
                   HealthStatus.UNKNOWN if statuses == {HealthStatus.UNKNOWN.value} else
                   HealthStatus.DEGRADED)  # fmt: skip
        return {"overall": overall.value, "providers": providers, "conditions": []}


def _iso(v: datetime | None) -> str | None:
    return v.isoformat() if v else None


def _metrics(s: ProviderHealthStats) -> dict[str, Any]:
    done = list(s.recent_ok)
    return {
        "attempts": s.attempts, "successes": s.successes, "failures": s.failures,
        "consecutive_failures": s.consecutive_failures, "rate_limited": s.rate_limited,
        "disconnects": s.disconnects, "reconnects": s.reconnects,
        "last_success": _iso(s.last_success), "last_failure": _iso(s.last_failure),
        "last_error": s.last_error, "request_latency_last_s": s.request_latency_last_s,
        "request_latency_max_s": s.request_latency_max_s,
        "data_latency_last_s": s.data_latency_last_s,
        "last_event_time": _iso(s.last_event_time), "last_received_at": _iso(s.last_received_at),
        "feed_type": s.last_feed, "feed_types_seen": dict(s.feed_types),
        "data_quality": s.last_quality,
        "completeness": round(sum(done) / len(done), 4) if done else None,
        "frozen_instruments": sorted(s.frozen),
        "connected": s.connected, "ignored_health_events": s.ignored_events,
    }  # fmt: skip


# ---- watchdog -----------------------------------------------------------------------------------


class AlertKind(StrEnum):
    WORKER_HEARTBEAT_LOST = "WORKER_HEARTBEAT_LOST"
    TASK_TIMEOUT = "TASK_TIMEOUT"
    NO_NEW_DATA = "NO_NEW_DATA"
    CONSECUTIVE_FAILURES = "CONSECUTIVE_FAILURES"
    DATA_LATENCY_HIGH = "DATA_LATENCY_HIGH"
    RESTARTED = "RESTARTED"
    RESTART_FAILED = "RESTART_FAILED"
    RESTART_LIMIT_REACHED = "RESTART_LIMIT_REACHED"


@dataclass(frozen=True, slots=True)
class AlertEvent:
    alert_id: int
    at: datetime
    kind: AlertKind
    subject: str  # worker name, run id or provider code
    severity: str  # WARNING | ERROR
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "alert_id": self.alert_id,
            "at": self.at.isoformat(),
            "kind": self.kind.value,
            "subject": self.subject,
            "severity": self.severity,
            "detail": self.detail,
        }


Action = Callable[[str], Awaitable[Any]]


class Watchdog:
    def __init__(self, health: ProviderHealthBook, *, clock: Callable[[], datetime] | None = None,
                 heartbeat_timeout: timedelta = timedelta(seconds=60),
                 no_data_after: timedelta = timedelta(minutes=5),
                 max_consecutive_failures: int = 3,
                 max_data_latency: timedelta = timedelta(minutes=2),
                 task_timeout: timedelta = timedelta(minutes=5),
                 max_restarts: int = 3, restart_window: timedelta = timedelta(hours=1),
                 restart_worker: Action | None = None, cancel_run: Action | None = None,
                 ledger: Any = None, restart_on_failures: bool = False,
                 listeners: Iterable[Callable[[AlertEvent], None]] = (),
                 history: int = 1000) -> None:  # fmt: skip
        if max_restarts < 0:
            raise ValueError("max_restarts must be >= 0")
        self.health = health
        self.clock = clock or (lambda: datetime.now(UTC))
        self.heartbeat_timeout, self.no_data_after = heartbeat_timeout, no_data_after
        self.max_consecutive_failures = max_consecutive_failures
        self.max_data_latency, self.task_timeout = max_data_latency, task_timeout
        self.max_restarts, self.restart_window = max_restarts, restart_window
        self.restart_worker, self.cancel_run = restart_worker, cancel_run
        self.ledger, self.restart_on_failures = ledger, restart_on_failures
        self.listeners = list(listeners)
        self.alerts: deque[AlertEvent] = deque(maxlen=history)
        self.beats: dict[str, datetime] = {}
        self._open: set[tuple[AlertKind, str]] = set()
        self._restarts: dict[str, deque[datetime]] = {}
        self._cancelled: set[str] = set()
        self._ids = itertools.count(1)

    def register_worker(self, name: str) -> None:
        self.beats.setdefault(name, self.clock())

    def heartbeat(self, name: str) -> None:
        self.beats[name] = self.clock()

    def _alert(self, kind: AlertKind, subject: str, severity: str, detail: str) -> AlertEvent:
        ev = AlertEvent(next(self._ids), self.clock(), kind, subject, severity, detail)
        self.alerts.append(ev)
        for listener in self.listeners:
            listener(ev)
        return ev

    def _episode(self, active: bool, kind: AlertKind, subject: str, severity: str,
                 detail: str, out: list[AlertEvent]) -> bool:  # fmt: skip
        """Raise once when a condition starts; clear it when it ends. True if newly raised."""
        key = (kind, subject)
        if not active:
            self._open.discard(key)
            return False
        if key in self._open:
            return False
        self._open.add(key)
        out.append(self._alert(kind, subject, severity, detail))
        return True

    def restarts_left(self, subject: str) -> int:
        now = self.clock()
        if self.ledger is not None:  # the same ledger the RunnerSupervisor writes (3D-R1 / 3D-P)
            used: int = self.ledger.count_since(subject, now - self.restart_window)
            return self.max_restarts - used
        window = self._restarts.setdefault(subject, deque())
        while window and now - window[0] > self.restart_window:
            window.popleft()
        return self.max_restarts - len(window)

    async def check(self, runs: Iterable[TaskRun] = (),
                    providers: Iterable[str] = ()) -> list[AlertEvent]:  # fmt: skip
        now = self.clock()
        out: list[AlertEvent] = []
        for worker, beat in sorted(self.beats.items()):
            lost = now - beat > self.heartbeat_timeout
            raised = self._episode(lost, AlertKind.WORKER_HEARTBEAT_LOST, worker, "ERROR",
                                   f"no heartbeat since {beat.isoformat()}", out)  # fmt: skip
            if lost and raised and self.restart_worker is not None:
                await self._restart(worker, out)
        for run in runs:
            late = (run.state is TaskState.RUNNING and run.started_at is not None
                    and now - run.started_at > self.task_timeout)  # fmt: skip
            raised = self._episode(late, AlertKind.TASK_TIMEOUT, run.run_id, "ERROR",
                                   f"running since {_iso(run.started_at)}", out)  # fmt: skip
            if (
                late
                and raised
                and self.cancel_run is not None
                and run.run_id not in self._cancelled
            ):
                self._cancelled.add(run.run_id)  # cancelled at most once
                await self.cancel_run(run.run_id)
        for code in sorted(set(providers) | set(self.health.stats)):
            s = self.health.provider(code)
            seen = s.last_received_at or s.last_success
            no_data = s.attempts > 0 and (seen is None or now - seen > self.no_data_after)
            self._episode(no_data, AlertKind.NO_NEW_DATA, code, "WARNING",
                          f"no new data since {_iso(seen)}", out)  # fmt: skip
            failing = self._episode(s.consecutive_failures >= self.max_consecutive_failures,
                                    AlertKind.CONSECUTIVE_FAILURES, code, "ERROR",
                                    f"{s.consecutive_failures} consecutive failures: "
                                    f"{s.last_error}", out)  # fmt: skip
            if failing and self.restart_on_failures and self.restart_worker is not None:
                await self._restart(f"runner:{code}", out)  # bounded like any other restart
            slow = (s.data_latency_last_s is not None
                    and s.data_latency_last_s > self.max_data_latency.total_seconds()
                    and s.last_feed not in DELAYED_FEEDS)  # fmt: skip
            self._episode(slow, AlertKind.DATA_LATENCY_HIGH, code, "WARNING",
                          f"data latency {s.data_latency_last_s}s", out)  # fmt: skip
        return out

    async def _restart(self, worker: str, out: list[AlertEvent]) -> None:
        assert self.restart_worker is not None
        if self.restarts_left(worker) <= 0:
            if (AlertKind.RESTART_LIMIT_REACHED, worker) not in self._open:
                self._open.add((AlertKind.RESTART_LIMIT_REACHED, worker))
                out.append(self._alert(AlertKind.RESTART_LIMIT_REACHED, worker, "ERROR",
                                       f"{self.max_restarts} restart(s) within "
                                       f"{self.restart_window}: not restarted again"))  # fmt: skip
            return
        if self.ledger is None:  # with a ledger the supervisor records (and may refuse) itself
            self._restarts[worker].append(self.clock())
        try:
            await self.restart_worker(worker)
        except Exception as exc:
            out.append(self._alert(AlertKind.RESTART_FAILED, worker, "ERROR",
                                   f"{type(exc).__name__}: {exc}"[:300]))  # fmt: skip
            return
        self.beats[worker] = self.clock()  # grace: a restarted worker gets a full timeout
        self._open.discard((AlertKind.WORKER_HEARTBEAT_LOST, worker))
        out.append(self._alert(AlertKind.RESTARTED, worker, "WARNING", "worker restarted"))

    def status(self, recent: int = 50) -> dict[str, Any]:
        now = self.clock()
        return {
            "workers": {w: {"last_heartbeat": b.isoformat(),
                            "alive": now - b <= self.heartbeat_timeout,
                            "restarts_left": self.restarts_left(w)}
                        for w, b in sorted(self.beats.items())},
            "open_alerts": sorted(f"{k.value}:{s}" for k, s in self._open),
            "recent_alerts": [a.to_dict() for a in list(self.alerts)[-recent:]],
        }  # fmt: skip


__all__ = ["AlertEvent", "AlertKind", "Condition", "HealthStatus", "ProviderHealthBook",
           "ProviderHealthStats", "Watchdog"]  # fmt: skip
