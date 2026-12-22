"""Calling providers safely: rate limiting, retry with backoff, circuit breaking.

Vendor-agnostic: decisions are made from pqp.market_data.providers.errors only.
Clock, sleep and randomness are injectable so behaviour is testable without waiting.
"""

import asyncio
import logging
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import TypeVar

from pqp.core.enums import ProviderState
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.providers.base import Capability, ProviderHealth
from pqp.market_data.providers.config import RateLimit, RetryPolicy
from pqp.market_data.providers.errors import (
    ProviderError,
    ProviderUnavailableError,
    RateLimitedError,
)

log = logging.getLogger(__name__)

T = TypeVar("T")
Sleep = Callable[[float], Awaitable[None]]


class LimiterLoopError(RuntimeError):
    """A RateLimiter (or RateLimiterRegistry) was used from a second event loop."""


def _running_loop(owner: str) -> asyncio.AbstractEventLoop:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        raise LimiterLoopError(f"{owner} must be used inside a running event loop") from None


class RateLimiter:
    """Sliding-window limiter honouring every configured window at once.

    `persistent` windows (daily plan quotas) are enforced in memory only until the quota
    table of migration 0004 exists; a restart resets them. The limiter logs this once.

    Event loops (P2 I-11): a limiter belongs to the first event loop that uses it. Using it
    from another loop (e.g. a second asyncio.run) raises LimiterLoopError at once instead of
    failing only under contention - several loops would otherwise each get their own budget.
    It is an in-process limiter: it does NOT coordinate several processes or workers.
    """

    def __init__(
        self,
        limits: Sequence[RateLimit],
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._limits = list(limits)
        self._calls: list[deque[float]] = [deque() for _ in self._limits]
        self._clock = clock
        self._sleep = sleep
        self._lock: asyncio.Lock | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        if any(limit.persistent for limit in self._limits):
            log.warning(
                "persistent rate limits are enforced in memory only (pending migration 0004)"
            )

    def _bound_lock(self) -> asyncio.Lock:
        loop = _running_loop("RateLimiter")
        if self._loop is None:
            self._loop, self._lock = loop, asyncio.Lock()
        elif loop is not self._loop:
            raise LimiterLoopError(
                "RateLimiter is bound to another event loop; create one RateLimiterRegistry "
                "per event loop (never share a limiter across asyncio.run calls)"
            )
        assert self._lock is not None
        return self._lock

    async def acquire(self) -> None:
        async with self._bound_lock():
            while True:
                now = self._clock()
                wait = 0.0
                for limit, calls in zip(self._limits, self._calls, strict=True):
                    while calls and calls[0] <= now - limit.per_seconds:
                        calls.popleft()
                    if len(calls) >= limit.calls:
                        wait = max(wait, calls[0] + limit.per_seconds - now)
                if wait <= 0:
                    for calls in self._calls:
                        calls.append(now)
                    return
                await self._sleep(wait)


class RateLimiterRegistry:
    """One shared RateLimiter per provider code (per process / event loop).

    Every adapter instance and every concurrent task of the same provider must draw from the
    same limiter, otherwise N tasks would get N times the configured rate.
    """

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._limiters: dict[str, RateLimiter] = {}
        self._clock = clock
        self._sleep = sleep

    def get(self, code: str, limits: Sequence[RateLimit]) -> RateLimiter | None:
        """The shared limiter of `code` (created on first use); None when `limits` is empty.
        Limiters are bound to the event loop that first acquires them (see RateLimiter)."""
        if code not in self._limiters:
            if not limits:
                return None
            self._limiters[code] = RateLimiter(limits, clock=self._clock, sleep=self._sleep)
        return self._limiters[code]


def parse_retry_after(value: str | None, now: datetime) -> float | None:
    """Seconds to wait from an HTTP Retry-After header: delta-seconds or an HTTP-date.
    Unparsable values give None (the caller falls back to its own backoff)."""
    if value is None or not value.strip():
        return None
    text = value.strip()
    if text.isdigit():
        return float(text)
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:  # RFC 9110: HTTP-dates are always GMT
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - now).total_seconds())


class HealthTracker:
    """Per-provider health from the outcome of real calls - no network I/O of its own.

    State: OK after a success; after a failure the provider error's state (UNREACHABLE,
    RATE_LIMITED, NO_PERMISSION, MISSING_CREDENTIALS, ...); `circuit_open` after
    `threshold` consecutive failures (callers skip the provider until a success)."""

    def __init__(self, source: str, threshold: int = 3) -> None:
        self.source = source
        self.threshold = threshold
        self.consecutive_failures = 0
        self.last_success: datetime | None = None
        self.last_failure: datetime | None = None
        self.last_error: str | None = None
        self.state: ProviderState | None = None  # None = never called
        self.connected: bool | None = None  # for connection-based backends

    def success(self, at: datetime) -> None:
        self.consecutive_failures = 0
        self.last_success = at
        self.state = ProviderState.OK

    def failure(self, at: datetime, error: BaseException) -> None:
        self.consecutive_failures += 1
        self.last_failure = at
        self.last_error = f"{type(error).__name__}: {error}"[:300]
        if isinstance(error, ProviderError):
            self.state = error.state
        elif isinstance(error, MissingCredentialsError):
            self.state = ProviderState.MISSING_CREDENTIALS
        else:
            self.state = ProviderState.ERROR

    @property
    def circuit_open(self) -> bool:
        return self.consecutive_failures >= self.threshold

    def snapshot(self, now: datetime, capabilities: Sequence[Capability] = ()) -> ProviderHealth:
        state = self.state or ProviderState.NOT_IMPLEMENTED  # never called: unproven
        if self.connected is False and state is ProviderState.OK:
            state = ProviderState.UNREACHABLE
        return ProviderHealth(
            source=self.source,
            checked_at=now,
            state=state,
            capabilities={c: state for c in capabilities},
            message=None if state is ProviderState.OK else (self.last_error or "no call yet"),
            details={
                "consecutive_failures": self.consecutive_failures,
                "circuit_open": self.circuit_open,
                "connected": self.connected,
                "last_success": self.last_success.isoformat() if self.last_success else None,
                "last_failure": self.last_failure.isoformat() if self.last_failure else None,
                "basis": "tracked call outcomes (no network call made for this report)",
            },
        )


class CircuitOpenError(ProviderUnavailableError):
    """Source skipped for the rest of the run after repeated failures."""

    retryable = False


class CircuitBreaker:
    """Opens after `threshold` consecutive provider-level failures; any success resets it."""

    def __init__(self, source: str, threshold: int = 3) -> None:
        self.source = source
        self.threshold = threshold
        self.failures = 0

    @property
    def is_open(self) -> bool:
        return self.failures >= self.threshold

    def check(self) -> None:
        if self.is_open:
            raise CircuitOpenError(
                self.source, f"circuit open after {self.failures} consecutive failures"
            )

    def record(self, error: BaseException | None) -> None:
        if error is None:
            self.failures = 0
        elif isinstance(error, ProviderUnavailableError | RateLimitedError):
            self.failures += 1


async def call_with_retry(
    call: Callable[[], Awaitable[T]],
    policy: RetryPolicy,
    limiter: RateLimiter | None = None,
    *,
    sleep: Sleep = asyncio.sleep,
    rand: Callable[[], float] = random.random,
    on_retry: Callable[[int, ProviderError, float], None] | None = None,
) -> T:
    """Run `call`, retrying retryable ProviderErrors with exponential backoff (+ jitter).
    Non-retryable errors and the last failure propagate unchanged."""
    attempt = 0
    while True:
        attempt += 1
        if limiter is not None:
            await limiter.acquire()
        try:
            return await call()
        except ProviderError as exc:
            if not exc.retryable or attempt >= policy.max_attempts:
                raise
            delay = policy.delay(attempt)
            if isinstance(exc, RateLimitedError) and exc.retry_after:
                delay = max(delay, exc.retry_after)
            if policy.jitter:
                delay *= 0.5 + rand()  # 50%-150%
            if on_retry is not None:
                on_retry(attempt, exc, delay)
            log.warning("%s; retry %d/%d in %.1fs", exc, attempt, policy.max_attempts - 1, delay)
            await sleep(delay)
