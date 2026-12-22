"""In-memory ingestion metrics and structured health reports (Phase 3D-4).

Per provider, three kinds of values are kept apart:
* cumulative counters  - only ever increase (attempts, events, reconnects, drops, ...);
* current state        - the latest value (ingestion state, connection state, last times);
* derived on read      - computed from stored samples when queried (events per minute,
                         latency distribution, queue utilization / rate).
Reading (`snapshot`, `health_report`) never does network I/O and never changes anything:
writers prune their sample windows, readers only filter.
Nothing here is persisted: a restart starts from zero (no database in Phase 3D).
"""

from __future__ import annotations

import time
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

LATENCY_BUCKETS: tuple[tuple[str, float], ...] = (
    ("<1s", 1.0), ("<5s", 5.0), ("<60s", 60.0), ("<15m", 900.0), ("<1h", 3600.0),
)  # fmt: skip
EVENT_WINDOW_S = 60.0


class QueueView(Protocol):
    def snapshot(self) -> dict[str, Any]: ...


@dataclass
class ProviderMetrics:
    provider: str
    # cumulative
    attempts: int = 0
    successes: int = 0
    failures: int = 0
    events: int = 0
    latency: Counter[str] = field(default_factory=Counter)
    latency_unknown: int = 0
    missing: int = 0
    duplicates: int = 0
    out_of_order: int = 0
    price_anomalies: int = 0
    stale: int = 0
    not_comparable: int = 0
    diverging: int = 0
    reconnects: int = 0
    heartbeat_failures: int = 0
    no_data_alerts: int = 0
    recoveries: int = 0
    # current state
    state: str = "STOPPED"
    connection: str | None = None  # None = provider has no stream
    consecutive_failures: int = 0
    last_success: datetime | None = None
    last_failure: datetime | None = None
    last_error: str | None = None
    last_disconnect: datetime | None = None
    last_recovery: datetime | None = None
    # samples for derived values (pruned on write only)
    _event_mono: deque[float] = field(default_factory=lambda: deque(maxlen=100_000))


class MetricsRegistry:
    def __init__(self, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._mono = monotonic
        self._providers: dict[str, ProviderMetrics] = {}
        self._queues: dict[str, QueueView] = {}

    def provider(self, code: str) -> ProviderMetrics:
        if code not in self._providers:
            self._providers[code] = ProviderMetrics(code)
        return self._providers[code]

    def register_queue(self, code: str, queue: QueueView) -> None:
        self._queues[code] = queue

    # ---- writers -----------------------------------------------------------------------------

    def attempt(self, code: str) -> None:
        self.provider(code).attempts += 1

    def success(self, code: str, at: datetime) -> None:
        m = self.provider(code)
        m.successes += 1
        m.consecutive_failures = 0
        m.last_success = at

    def failure(self, code: str, at: datetime, error: str) -> None:
        m = self.provider(code)
        m.failures += 1
        m.consecutive_failures += 1
        m.last_failure = at
        m.last_error = error[:300]

    def state(self, code: str, state: str) -> None:
        self.provider(code).state = state

    def event(self, code: str, latency: timedelta | None) -> None:
        m = self.provider(code)
        m.events += 1
        now = self._mono()
        m._event_mono.append(now)
        while m._event_mono and now - m._event_mono[0] > EVENT_WINDOW_S:
            m._event_mono.popleft()
        if latency is None:
            m.latency_unknown += 1  # unknown latency is never counted as zero
            return
        seconds = latency.total_seconds()
        if seconds < 0:
            m.latency["negative"] += 1
            return
        bucket = next((name for name, limit in LATENCY_BUCKETS if seconds < limit), ">=1h")
        m.latency[bucket] += 1

    def count(self, code: str, name: str, n: int = 1) -> None:
        m = self.provider(code)
        setattr(m, name, getattr(m, name) + n)

    def connection(self, code: str, state: str, at: datetime) -> None:
        m = self.provider(code)
        if state == "DISCONNECTED" and m.connection != "DISCONNECTED":
            m.last_disconnect = at
        m.connection = state

    def recovered(self, code: str, at: datetime) -> None:
        m = self.provider(code)
        m.recoveries += 1
        m.last_recovery = at

    # ---- readers (pure) ------------------------------------------------------------------------

    def events_per_minute(self, code: str) -> int:
        m = self._providers.get(code)
        if m is None:
            return 0
        now = self._mono()
        return sum(1 for t in m._event_mono if now - t <= EVENT_WINDOW_S)

    def snapshot(self, now: datetime) -> dict[str, Any]:
        out: dict[str, Any] = {"generated_at": now.isoformat(), "providers": {}}
        for code, m in sorted(self._providers.items()):
            queue = self._queues.get(code)
            out["providers"][code] = {
                "cumulative": {
                    "attempts": m.attempts, "successes": m.successes, "failures": m.failures,
                    "events": m.events, "latency_unknown": m.latency_unknown,
                    "latency_distribution": dict(m.latency), "missing": m.missing,
                    "duplicates": m.duplicates, "out_of_order": m.out_of_order,
                    "price_anomalies": m.price_anomalies, "stale": m.stale,
                    "not_comparable": m.not_comparable, "diverging": m.diverging,
                    "reconnects": m.reconnects, "heartbeat_failures": m.heartbeat_failures,
                    "no_data_alerts": m.no_data_alerts, "recoveries": m.recoveries,
                },
                "current": {
                    "state": m.state, "connection": m.connection,
                    "consecutive_failures": m.consecutive_failures,
                    "last_success": _iso(m.last_success), "last_failure": _iso(m.last_failure),
                    "last_error": m.last_error, "last_disconnect": _iso(m.last_disconnect),
                    "last_recovery": _iso(m.last_recovery),
                },
                "derived": {
                    "events_per_minute": self.events_per_minute(code),
                    "queue": queue.snapshot() if queue is not None else None,
                },
            }  # fmt: skip
        return out

    def health_report(self, now: datetime) -> dict[str, Any]:
        """Structured health: per provider a status and the reasons behind it."""
        providers: dict[str, Any] = {}
        for code, m in sorted(self._providers.items()):
            reasons: list[str] = []
            if m.state in ("FAILED", "DEGRADED"):
                reasons.append(f"ingestion {m.state}")
            if m.connection == "DISCONNECTED":
                reasons.append("stream disconnected")
            if m.consecutive_failures:
                reasons.append(f"{m.consecutive_failures} consecutive failures")
            queue = self._queues.get(code)
            q = queue.snapshot() if queue is not None else None
            if q and q["utilization"] >= 0.9:
                reasons.append(f"queue {q['utilization']:.0%} full")
            if q and q["overloads"]:
                reasons.append(f"{q['overloads']} overload events")
            status = ("FAILED" if m.state == "FAILED" else
                      "DEGRADED" if reasons else
                      "OK" if m.state == "RUNNING" else m.state)  # fmt: skip
            providers[code] = {"status": status, "reasons": reasons, "state": m.state,
                               "connection": m.connection,
                               "last_success": _iso(m.last_success)}  # fmt: skip
        statuses = [p["status"] for p in providers.values()]
        overall = ("FAILED" if statuses and all(s == "FAILED" for s in statuses)
                   else "DEGRADED" if any(s != "OK" for s in statuses) else "OK")  # fmt: skip
        return {"generated_at": now.isoformat(), "overall": overall, "providers": providers,
                "basis": "in-memory metrics; no network call; not persisted"}  # fmt: skip


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
