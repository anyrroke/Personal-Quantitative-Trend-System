"""Runner restarts under control (Phase 3D-R1, 2026-12-12).

`RunnerSupervisor.restart(provider)` really stops the provider's runner (its jobs are cancelled,
its stream stopped, its queue drained) and starts a FRESH runner with the same configuration.
Guarantees:
* one restart per provider at a time (per-provider lock; a concurrent request gets
  ALREADY_RESTARTING and does nothing);
* never during engine shutdown (REFUSED_SHUTDOWN) and never for a runner an operator stopped
  (REFUSED_STOPPED) or that is not registered (REFUSED_UNKNOWN);
* every restart is first written to the RestartLedger; if that write fails the restart does
  NOT happen (REFUSED_LEDGER_UNAVAILABLE, fail closed) - so an unavailable store can never
  lead to unbounded restarts;
* a failed start leaves the runner in a known state and returns RESTART_FAILED with the reason.
The restart LIMIT (max restarts per window) is enforced by the Watchdog, which counts through
the same ledger (`count_since`).
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Protocol

from pqp.market_data.realtime.engine import IngestionEngine, IngestionState


class RestartLedger(Protocol):
    """Where restarts are recorded and counted (in-memory here; persistent in Phase 3D-P)."""

    durable: bool

    def record_restart(self, subject: str, at: datetime, reason: str) -> None:
        """Raise if the record cannot be written (the caller must then NOT restart)."""
        ...

    def count_since(self, subject: str, since: datetime) -> int: ...


class InMemoryRestartLedger:
    durable = False  # lost on process restart

    def __init__(self) -> None:
        self._events: dict[str, deque[tuple[datetime, str]]] = {}

    def record_restart(self, subject: str, at: datetime, reason: str) -> None:
        self._events.setdefault(subject, deque(maxlen=10_000)).append((at, reason))

    def count_since(self, subject: str, since: datetime) -> int:
        return sum(1 for at, _ in self._events.get(subject, ()) if at > since)


class RestartOutcome(StrEnum):
    RESTARTED = "RESTARTED"
    ALREADY_RESTARTING = "ALREADY_RESTARTING"
    REFUSED_SHUTDOWN = "REFUSED_SHUTDOWN"
    REFUSED_STOPPED = "REFUSED_STOPPED"
    REFUSED_UNKNOWN = "REFUSED_UNKNOWN"
    REFUSED_LEDGER_UNAVAILABLE = "REFUSED_LEDGER_UNAVAILABLE"
    RESTART_FAILED = "RESTART_FAILED"


class RestartError(RuntimeError):
    """Raised by `restart_or_raise` (the Watchdog callback) for every non-RESTARTED outcome."""


class RunnerSupervisor:
    def __init__(self, engine: IngestionEngine, ledger: RestartLedger | None = None, *,
                 drain_timeout_s: float = 1.0,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self.engine = engine
        self.ledger = ledger or InMemoryRestartLedger()
        self.drain_timeout_s = drain_timeout_s
        self.clock = clock or (lambda: datetime.now(UTC))
        self._locks: dict[str, asyncio.Lock] = {}
        self.history: deque[tuple[datetime, str, RestartOutcome, str]] = deque(maxlen=1000)
        self.operator_stopped: set[str] = set()

    @staticmethod
    def subject(provider: str) -> str:
        return f"runner:{provider}"

    def provider_of(self, worker: str) -> str:
        return worker.removeprefix("runner:")

    async def stop_by_operator(self, provider: str) -> None:
        """An operator stop: the runner is never restarted automatically afterwards."""
        self.operator_stopped.add(provider)
        await self.engine.stop(provider, self.drain_timeout_s)

    async def restart(self, provider: str, reason: str = "watchdog") -> RestartOutcome:
        outcome, detail = await self._restart(provider, reason)
        self.history.append((self.clock(), provider, outcome, detail))
        return outcome

    async def _restart(self, provider: str, reason: str) -> tuple[RestartOutcome, str]:
        if self.engine.stopping:
            return RestartOutcome.REFUSED_SHUTDOWN, "engine is shutting down"
        if provider not in self.engine.runners:
            return RestartOutcome.REFUSED_UNKNOWN, "no such runner"
        if provider in self.operator_stopped:
            return RestartOutcome.REFUSED_STOPPED, "stopped by an operator"
        lock = self._locks.setdefault(provider, asyncio.Lock())
        if lock.locked():
            return RestartOutcome.ALREADY_RESTARTING, "a restart is in progress"
        async with lock:
            try:  # fail closed: no durable / countable record -> no restart
                self.ledger.record_restart(self.subject(provider), self.clock(), reason)
            except Exception as exc:
                return RestartOutcome.REFUSED_LEDGER_UNAVAILABLE, f"{type(exc).__name__}: {exc}"[
                    :200
                ]
            old = self.engine.runners[provider]
            try:
                if old.state is not IngestionState.STOPPED:
                    await old.stop(self.drain_timeout_s)
                if self.engine.stopping:  # shutdown began while the old runner was stopping
                    return RestartOutcome.REFUSED_SHUTDOWN, "engine began shutting down"
                fresh = self.engine.replace_runner(provider)
                await fresh.start()
            except Exception as exc:
                return RestartOutcome.RESTART_FAILED, f"{type(exc).__name__}: {exc}"[:200]
            return RestartOutcome.RESTARTED, reason

    async def restart_or_raise(self, worker: str) -> None:
        """Watchdog `restart_worker` callback: worker name -> provider runner restart."""
        outcome = await self.restart(self.provider_of(worker), "watchdog: heartbeat lost")
        if outcome is not RestartOutcome.RESTARTED:
            detail = self.history[-1][3] if self.history else ""
            raise RestartError(f"{outcome.value}: {detail}")

    def status(self) -> dict[str, object]:
        window_start = self.clock() - timedelta(hours=1)
        return {
            "ledger": "durable" if self.ledger.durable else "in-memory (lost on restart)",
            "restarts_last_hour": {p: self.ledger.count_since(self.subject(p), window_start)
                                   for p in sorted(self.engine.runners)},
            "operator_stopped": sorted(self.operator_stopped),
            "recent": [{"at": at.isoformat(), "provider": p, "outcome": o.value, "detail": d}
                       for at, p, o, d in list(self.history)[-20:]],
        }  # fmt: skip


__all__ = ["InMemoryRestartLedger", "RestartError", "RestartLedger", "RestartOutcome",
           "RunnerSupervisor"]  # fmt: skip
