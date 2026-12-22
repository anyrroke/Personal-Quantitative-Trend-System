"""Stream lifecycle supervision: connect, heartbeat, reconnect, resubscribe (Phase 3D-3).

Works on any client with the QuoteStreamProvider shape (connect / subscribe / unsubscribe /
messages) - the Longbridge adapter today, an IBKR push backend later. Phase 3D runs it only
against fake streams; no real vendor stream is authorized.

Per stream ONE supervisor task (never one task per message):
* connect with a timeout; read with a heartbeat timeout (no message at all -> the link is
  considered dead -> reconnect);
* "connected but silent": subscriptions exist but no quote for `no_data_timeout_s` -> an
  alert is counted and published (the market may be closed; it is not a reconnect trigger);
* reconnect with exponential backoff + jitter, at most `max_reconnects` consecutive tries,
  then FAILED (the caller decides when to probe again);
* every reconnect re-subscribes the full symbol set (deduplicated - a symbol is subscribed
  once however often it is requested);
* after a recovery `on_recovered(outage_start, outage_end)` is awaited - the gap backfill
  hook (fake providers only in Phase 3D) - and a recovery record is kept.
RockFlow is refused by the stream registry: it is not a streaming source and must never be
attached to the core runtime (Phase 3C security assessment).
"""

from __future__ import annotations

import asyncio
import contextlib
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol

from pqp.core.errors import PQPError
from pqp.core.models import Quote
from pqp.market_data.providers.base import ConnectionEvent, ConnectionState, SymbolRef
from pqp.market_data.realtime.events import HealthEvent, HealthEventKind, HealthEventSink
from pqp.market_data.realtime.metrics import MetricsRegistry
from pqp.market_data.realtime.queue import cancel_and_wait

STREAM_DENYLIST = frozenset({"rockflow"})  # never a streaming source in the core runtime


class StreamClient(Protocol):
    async def connect(self) -> None: ...

    async def subscribe(self, symbols: tuple[SymbolRef, ...]) -> None: ...

    async def unsubscribe(self, symbols: tuple[SymbolRef, ...]) -> None: ...

    def messages(self) -> AsyncIterator[Any]: ...


class StreamState(StrEnum):
    IDLE = "IDLE"
    CONNECTING = "CONNECTING"
    CONNECTED = "CONNECTED"
    RECONNECTING = "RECONNECTING"
    FAILED = "FAILED"
    STOPPED = "STOPPED"


@dataclass(frozen=True, slots=True)
class StreamPolicy:
    connect_timeout_s: float = 10.0
    heartbeat_timeout_s: float = 30.0
    no_data_timeout_s: float = 60.0
    max_reconnects: int = 5
    base_backoff_s: float = 1.0
    max_backoff_s: float = 60.0
    jitter: bool = True

    def backoff(self, attempt: int, rand: Callable[[], float]) -> float:
        delay = float(min(self.max_backoff_s, self.base_backoff_s * 2 ** (attempt - 1)))
        return delay * (0.5 + rand()) if self.jitter else delay


@dataclass(frozen=True, slots=True)
class RecoveryRecord:
    provider: str
    outage_start: datetime
    recovered_at: datetime
    attempts: int
    resubscribed: tuple[str, ...]
    backfill: str  # "requested" / "no hook" / "failed: ..."


class StreamFailedError(PQPError):
    """Reconnect attempts exhausted."""


QuoteSink = Callable[[Quote], Awaitable[None]]
RecoveryHook = Callable[[datetime, datetime], Awaitable[None]]


@dataclass
class StreamSupervisor:
    provider: str
    client: StreamClient
    sink: QuoteSink
    metrics: MetricsRegistry
    policy: StreamPolicy = field(default_factory=StreamPolicy)
    on_recovered: RecoveryHook | None = None
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    rand: Callable[[], float] = random.random
    state: StreamState = StreamState.IDLE
    recoveries: list[RecoveryRecord] = field(default_factory=list)
    _subs: dict[str, dict[int, SymbolRef]] = field(default_factory=dict)
    _task: asyncio.Task[None] | None = None
    _connected: bool = False
    _outage_start: datetime | None = None
    _stopping: bool = False
    health: HealthEventSink | None = None  # Phase 3D-R1: connection facts -> health book
    _seq: int = 0

    def __post_init__(self) -> None:
        if self.provider in STREAM_DENYLIST:
            raise PermissionError(f"{self.provider} may not be a streaming source")

    # ---- subscriptions (deduplicated) -------------------------------------------------------

    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(sorted(self._subs))

    async def subscribe(self, refs: tuple[SymbolRef, ...]) -> tuple[SymbolRef, ...]:
        """Returns the refs actually new; duplicates (same symbol + instrument) are ignored."""
        new: list[SymbolRef] = []
        for r in refs:
            slot = self._subs.setdefault(r.vendor_symbol, {})
            if r.instrument_id not in slot:
                slot[r.instrument_id] = r
                new.append(r)
        if new and self._connected:
            await self.client.subscribe(tuple(new))
        return tuple(new)

    async def unsubscribe(self, refs: tuple[SymbolRef, ...]) -> None:
        gone = []
        for r in refs:
            slot = self._subs.get(r.vendor_symbol, {})
            if slot.pop(r.instrument_id, None) is not None:
                gone.append(r)
            if not slot:
                self._subs.pop(r.vendor_symbol, None)
        if gone and self._connected:
            await self.client.unsubscribe(tuple(gone))

    def _all_refs(self) -> tuple[SymbolRef, ...]:
        return tuple(r for slot in self._subs.values() for r in slot.values())

    # ---- lifecycle ----------------------------------------------------------------------------

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            raise RuntimeError(f"{self.provider}: stream supervisor already running")
        self.state = StreamState.CONNECTING
        self._stopping = False
        self._task = asyncio.get_running_loop().create_task(
            self._run(), name=f"stream:{self.provider}"
        )

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def stop(self) -> None:
        self._stopping = True
        await cancel_and_wait(self._task)
        self._connected = False
        self._set(StreamState.STOPPED)

    async def wait(self) -> None:
        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError, StreamFailedError):
                await self._task

    def _set(self, state: StreamState) -> None:
        previous, self.state = self.state, state
        mapped = {StreamState.CONNECTED: "CONNECTED", StreamState.CONNECTING: "CONNECTING",
                  StreamState.RECONNECTING: "DISCONNECTED", StreamState.FAILED: "FAILED"}.get(
            state, state.value)  # fmt: skip
        self.metrics.connection(self.provider, mapped, self.clock())
        kind = {StreamState.RECONNECTING: HealthEventKind.DISCONNECTED,
                StreamState.FAILED: HealthEventKind.FAILED,
                StreamState.STOPPED: HealthEventKind.STOPPED}.get(state)  # fmt: skip
        if state is StreamState.CONNECTED:
            kind = (HealthEventKind.RECONNECTED if previous is StreamState.RECONNECTING
                    else HealthEventKind.CONNECTED)  # fmt: skip
        if kind is not None and self.health is not None:
            self._seq += 1
            self.health.publish_health(HealthEvent(
                provider=self.provider, origin=f"stream#{id(self)}", seq=self._seq, kind=kind,
                at=self.clock()))  # fmt: skip

    async def _connect(self) -> None:
        async with asyncio.timeout(self.policy.connect_timeout_s):
            await self.client.connect()
        refs = self._all_refs()
        if refs:
            await self.client.subscribe(refs)
        self._connected = True

    async def _run(self) -> None:
        attempt = 0
        while not self._stopping:
            self._set(StreamState.CONNECTING if attempt == 0 else StreamState.RECONNECTING)
            try:
                await self._connect()
            except (TimeoutError, ConnectionError, OSError, PQPError) as exc:
                self._connected = False
                attempt += 1
                self.metrics.failure(self.provider, self.clock(), f"connect: {type(exc).__name__}")
                if attempt > self.policy.max_reconnects:
                    self._set(StreamState.FAILED)
                    raise StreamFailedError(f"{self.provider}: {attempt - 1} reconnects failed") \
                        from None  # fmt: skip
                self.metrics.count(self.provider, "reconnects")
                await self.sleep(self.policy.backoff(attempt, self.rand))
                continue
            if self._outage_start is not None:
                await self._recovered(attempt)
            attempt = 0
            self._set(StreamState.CONNECTED)
            reason = await self._read()
            self._connected = False
            self._outage_start = self._outage_start or self.clock()
            self.metrics.failure(self.provider, self.clock(), reason)
            attempt = 1
            self.metrics.count(self.provider, "reconnects")
            self._set(StreamState.RECONNECTING)
            await self.sleep(self.policy.backoff(attempt, self.rand))

    async def _read(self) -> str:
        """Read until the link is lost; returns why."""
        iterator = self.client.messages().__aiter__()
        last_quote = asyncio.get_running_loop().time()
        silent_alerted = False
        while not self._stopping:
            try:
                async with asyncio.timeout(self.policy.heartbeat_timeout_s):
                    msg = await iterator.__anext__()
            except TimeoutError:
                self.metrics.count(self.provider, "heartbeat_failures")
                return "heartbeat timeout: no message"
            except StopAsyncIteration:
                return "stream ended"
            except (ConnectionError, OSError, PQPError) as exc:
                return f"stream error: {type(exc).__name__}"
            now_loop = asyncio.get_running_loop().time()
            if isinstance(msg, ConnectionEvent):
                if msg.state is ConnectionState.DISCONNECTED:
                    return f"vendor reported disconnect: {msg.reason or ''}"[:200]
            elif isinstance(msg, Quote):
                last_quote, silent_alerted = now_loop, False
                await self.sink(msg)
            if (self._subs and not silent_alerted
                    and now_loop - last_quote > self.policy.no_data_timeout_s):  # fmt: skip
                self.metrics.count(self.provider, "no_data_alerts")
                silent_alerted = True
        return "stop requested"

    async def _recovered(self, attempts: int) -> None:
        start, end = self._outage_start, self.clock()
        assert start is not None
        status = "no hook"
        if self.on_recovered is not None:
            try:
                await self.on_recovered(start, end)
                status = "requested"
            except Exception as exc:
                status = f"failed: {type(exc).__name__}"
        self.recoveries.append(RecoveryRecord(self.provider, start, end, attempts, self.symbols,
                                              status))  # fmt: skip
        self.metrics.recovered(self.provider, end)
        self._outage_start = None


class StreamRegistry:
    """At most one supervisor per provider; RockFlow is refused outright."""

    def __init__(self) -> None:
        self._streams: dict[str, StreamSupervisor] = {}

    def register(self, supervisor: StreamSupervisor) -> None:
        if supervisor.provider in STREAM_DENYLIST:
            raise PermissionError(f"{supervisor.provider} may not be a streaming source")
        if supervisor.provider in self._streams:
            raise ValueError(f"{supervisor.provider} already has a stream supervisor")
        self._streams[supervisor.provider] = supervisor

    def get(self, provider: str) -> StreamSupervisor | None:
        return self._streams.get(provider)

    def all(self) -> dict[str, StreamSupervisor]:
        return dict(self._streams)
