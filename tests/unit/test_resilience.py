"""Rate limiter, retry/backoff and circuit breaker with a fake clock (no real waiting)."""

import asyncio

import pytest

from pqp.market_data.providers.config import RateLimit, RetryPolicy
from pqp.market_data.providers.errors import (
    AuthenticationError,
    ProviderUnavailableError,
    QuotaExhaustedError,
    RateLimitedError,
)
from pqp.market_data.resilience import (
    CircuitBreaker,
    CircuitOpenError,
    RateLimiter,
    call_with_retry,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_rate_limiter_spaces_calls() -> None:
    clock = FakeClock()
    limiter = RateLimiter([RateLimit(calls=2, per_seconds=10)], clock=clock, sleep=clock.sleep)

    async def go() -> None:
        for _ in range(5):
            await limiter.acquire()

    asyncio.run(go())
    assert clock.sleeps == [10.0, 10.0]  # calls at t=0,0,10,10,20
    assert clock.now == 20.0


def test_rate_limiter_honours_all_windows() -> None:
    clock = FakeClock()
    limiter = RateLimiter(
        [RateLimit(calls=5, per_seconds=60), RateLimit(calls=1, per_seconds=1)],
        clock=clock,
        sleep=clock.sleep,
    )

    async def go() -> None:
        for _ in range(6):
            await limiter.acquire()

    asyncio.run(go())
    assert clock.now == pytest.approx(60.0)  # 5 per minute dominates after spacing by 1s


def run_retry(errors: list[Exception], policy: RetryPolicy) -> tuple[str | Exception, list[float]]:
    clock = FakeClock()
    attempts = iter(errors)

    async def call() -> str:
        err = next(attempts, None)
        if err is not None:
            raise err
        return "ok"

    async def go() -> str:
        return await call_with_retry(call, policy, sleep=clock.sleep, rand=lambda: 0.5)

    try:
        return asyncio.run(go()), clock.sleeps
    except Exception as exc:
        return exc, clock.sleeps


def test_retry_recovers_after_transient_failures() -> None:
    result, sleeps = run_retry(
        [ProviderUnavailableError("x", "down"), ProviderUnavailableError("x", "down")],
        RetryPolicy(max_attempts=4, base_delay_s=1, jitter=True),
    )
    assert result == "ok" and sleeps == [1.0, 2.0]  # jitter factor 0.5 + 0.5 = 1.0


def test_retry_gives_up_after_max_attempts() -> None:
    errors = [ProviderUnavailableError("x", "down")] * 5
    result, sleeps = run_retry(errors, RetryPolicy(max_attempts=3, base_delay_s=1, jitter=False))
    assert isinstance(result, ProviderUnavailableError) and len(sleeps) == 2


def test_retry_after_is_respected() -> None:
    result, sleeps = run_retry(
        [RateLimitedError("x", "429", retry_after=30)], RetryPolicy(base_delay_s=1, jitter=False)
    )
    assert result == "ok" and sleeps == [30.0]


@pytest.mark.parametrize(
    "error", [AuthenticationError("x", "bad key"), QuotaExhaustedError("x", "daily")]
)
def test_non_retryable_errors_fail_fast(error: Exception) -> None:
    result, sleeps = run_retry([error], RetryPolicy())
    assert result is error and sleeps == []


def test_circuit_breaker() -> None:
    breaker = CircuitBreaker("x", threshold=2)
    breaker.record(ProviderUnavailableError("x", "down"))
    breaker.check()
    breaker.record(AuthenticationError("x", "not a connectivity failure"))  # does not count
    breaker.check()
    breaker.record(RateLimitedError("x", "429"))
    with pytest.raises(CircuitOpenError):
        breaker.check()
    breaker.record(None)
    breaker.check()
