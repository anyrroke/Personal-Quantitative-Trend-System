"""P2 R2: JsonHttpClient rate limiting, retries, Retry-After and exact JSON decimals.

SYNTHETIC mock HTTP only (httpx.MockTransport); clock and sleep are fakes - nothing waits.
"""

import asyncio
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from email.utils import format_datetime

import httpx
import pytest

from pqp.market_data.http_client import JsonHttpClient, decode_json
from pqp.market_data.providers.config import RateLimit, RetryPolicy
from pqp.market_data.providers.errors import (
    AuthenticationError,
    DataFormatError,
    PermissionDeniedError,
    ProviderUnavailableError,
    RateLimitedError,
    SymbolNotFoundError,
)
from pqp.market_data.resilience import RateLimiter, RateLimiterRegistry, parse_retry_after
from tests.fakes.sec_fred import CIK_A, Router
from tests.unit.p2.helpers import RETRIEVED, run, settings

URL = "https://data.example.invalid/x.json"


class FakeTime:
    """Monotonic clock + sleep that advances it (and yields to other tasks)."""

    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds
        await asyncio.sleep(0)


class CountingLimiter(RateLimiter):
    def __init__(self, limits: list[RateLimit], ft: FakeTime) -> None:
        super().__init__(limits, clock=ft.clock, sleep=ft.sleep)
        self.ft = ft
        self.grants: list[float] = []

    async def acquire(self) -> None:
        await super().acquire()
        self.grants.append(self.ft.t)


def scripted(*responses: httpx.Response | Exception) -> Router:
    queue = list(responses)

    def next_response(_: httpx.Request) -> httpx.Response:
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return item

    return Router(override=next_response)


def client(
    router: Router,
    ft: FakeTime,
    retry: RetryPolicy | None = None,
    limiter: RateLimiter | None = None,
    max_wait: float = 300.0,
) -> JsonHttpClient:
    return JsonHttpClient("sec_edgar", transport=httpx.MockTransport(router), retry=retry,
                          limiter=limiter, max_retry_wait_s=max_wait, clock=lambda: RETRIEVED,
                          sleep=ft.sleep)  # fmt: skip


def policy(attempts: int = 4, base: float = 1.0, cap: float = 60.0) -> RetryPolicy:
    return RetryPolicy(max_attempts=attempts, base_delay_s=base, max_delay_s=cap, jitter=False)


OK = httpx.Response(200, json={"ok": 1})


# ---- R2-03 / R2-04: every attempt passes the limiter ----------------------------------------


def test_every_request_of_a_paginated_sec_call_acquires_the_limiter() -> None:
    from tests.unit.p2.helpers import sec

    ft = FakeTime()
    limiter = CountingLimiter([RateLimit(calls=100, per_seconds=1)], ft)
    p, router = sec()
    p._limiter = limiter
    run(p.fetch_xbrl_company(CIK_A))
    # submissions + 1 extra submissions page + companyfacts
    assert len(router.requests) == 3 and len(limiter.grants) == 3


def test_retries_reacquire_the_limiter() -> None:
    ft = FakeTime()
    limiter = CountingLimiter([RateLimit(calls=100, per_seconds=1)], ft)
    router = scripted(httpx.Response(503), httpx.Response(503), OK)
    payload, _ = run(client(router, ft, policy(), limiter).get_json(URL, "x"))
    assert payload == {"ok": 1}
    assert len(router.requests) == 3 and len(limiter.grants) == 3


# ---- R2-05 shared limiter -------------------------------------------------------------------


def test_shared_limiter_bounds_the_total_rate_of_concurrent_clients() -> None:
    ft = FakeTime()
    shared = RateLimiterRegistry(clock=ft.clock, sleep=ft.sleep)
    limiter = shared.get("sec_edgar", [RateLimit(calls=2, per_seconds=1)])
    assert limiter is shared.get("sec_edgar", [RateLimit(calls=99, per_seconds=1)])  # one per code
    assert shared.get("internal", []) is None
    grants: list[float] = []
    assert limiter is not None
    original = limiter.acquire

    async def recording() -> None:
        await original()
        grants.append(ft.t)

    limiter.acquire = recording  # type: ignore[method-assign]
    clients = [client(Router(override=lambda r: OK), ft, limiter=limiter) for _ in range(3)]

    async def burst() -> None:
        await asyncio.gather(*(c.get_json(URL, "x") for c in clients for _ in range(3)))

    run(burst())
    assert len(grants) == 9
    for a, b in zip(grants, grants[2:], strict=False):  # any 3 grants span >= 1 s
        assert b - a >= 1.0 - 1e-9


# ---- R2-06 Retry-After ---------------------------------------------------------------------


def test_429_honours_retry_after_seconds() -> None:
    ft = FakeTime()
    router = scripted(httpx.Response(429, headers={"Retry-After": "7"}), OK)
    run(client(router, ft, policy()).get_json(URL, "x"))
    assert ft.sleeps == [7.0] and len(router.requests) == 2


def test_429_honours_retry_after_http_date() -> None:
    ft = FakeTime()
    when = format_datetime(RETRIEVED + timedelta(seconds=20), usegmt=True)
    router = scripted(httpx.Response(429, headers={"Retry-After": when}), OK)
    run(client(router, ft, policy()).get_json(URL, "x"))
    assert ft.sleeps == [20.0]


def test_retry_after_beyond_the_cap_fails_without_waiting() -> None:
    ft = FakeTime()
    router = scripted(httpx.Response(429, headers={"Retry-After": "1000"}), OK)
    with pytest.raises(RateLimitedError, match="not waiting"):
        run(client(router, ft, policy(), max_wait=300).get_json(URL, "x"))
    assert ft.sleeps == [] and len(router.requests) == 1


def test_retry_after_parsing() -> None:
    assert parse_retry_after("0", RETRIEVED) == 0.0
    assert parse_retry_after(" 12 ", RETRIEVED) == 12.0
    past = format_datetime(RETRIEVED - timedelta(seconds=5), usegmt=True)
    assert parse_retry_after(past, RETRIEVED) == 0.0
    for bad in (None, "", "soon", "-3"):
        assert parse_retry_after(bad, RETRIEVED) is None


def test_429_without_retry_after_uses_backoff() -> None:
    ft = FakeTime()
    router = scripted(httpx.Response(429), httpx.Response(429), OK)
    run(client(router, ft, policy(base=2.0)).get_json(URL, "x"))
    assert ft.sleeps == [2.0, 4.0]


# ---- R2-07 5xx backoff / R2-10 network errors ------------------------------------------------


def test_5xx_backoff_is_exponential_capped_and_bounded() -> None:
    ft = FakeTime()
    router = scripted(httpx.Response(502))
    with pytest.raises(ProviderUnavailableError, match="HTTP 502"):
        run(client(router, ft, policy(attempts=5, base=1.0, cap=3.0)).get_json(URL, "x"))
    assert ft.sleeps == [1.0, 2.0, 3.0, 3.0] and len(router.requests) == 5


def test_network_errors_are_retried_then_fail() -> None:
    ft = FakeTime()
    router = scripted(httpx.ConnectError("boom"), httpx.ReadTimeout("slow"), OK)
    payload, _ = run(client(router, ft, policy()).get_json(URL, "x"))
    assert payload == {"ok": 1} and len(router.requests) == 3
    router = scripted(httpx.ConnectError("https://secret.invalid/?api_key=ZZ"))
    with pytest.raises(ProviderUnavailableError) as info:
        run(client(router, ft, policy(attempts=2)).get_json(URL, "x"))
    assert "ConnectError" in str(info.value) and "secret" not in str(info.value)


def test_jitter_stays_within_bounds() -> None:
    ft = FakeTime()
    jittery = RetryPolicy(max_attempts=3, base_delay_s=2.0, max_delay_s=60.0, jitter=True)
    router = scripted(httpx.Response(503), httpx.Response(503), OK)
    c = JsonHttpClient("fred", transport=httpx.MockTransport(router), retry=jittery,
                       sleep=ft.sleep, rand=lambda: 1.0)  # fmt: skip
    run(c.get_json(URL, "x"))
    assert ft.sleeps == [3.0, 6.0]  # 150% of 2 and 4


def test_without_a_retry_policy_exactly_one_attempt_is_made() -> None:
    ft = FakeTime()
    router = scripted(httpx.Response(503), OK)
    with pytest.raises(ProviderUnavailableError):
        run(client(router, ft).get_json(URL, "x"))
    assert len(router.requests) == 1


# ---- R2-08 not retried ----------------------------------------------------------------------


@pytest.mark.parametrize(("status", "error"), [
    (400, DataFormatError), (401, AuthenticationError), (402, PermissionDeniedError),
    (403, PermissionDeniedError),
    (404, SymbolNotFoundError), (302, DataFormatError),
])  # fmt: skip
def test_client_errors_are_not_retried(status: int, error: type[Exception]) -> None:
    ft = FakeTime()
    router = scripted(httpx.Response(status), OK)
    with pytest.raises(error):
        run(client(router, ft, policy()).get_json(URL, "x"))
    assert len(router.requests) == 1 and ft.sleeps == []


def test_malformed_json_is_not_retried() -> None:
    ft = FakeTime()
    router = scripted(httpx.Response(200, text="<html>"), OK)
    with pytest.raises(DataFormatError, match="not JSON"):
        run(client(router, ft, policy()).get_json(URL, "x"))
    assert len(router.requests) == 1


# ---- exact decimals ------------------------------------------------------------------------


def test_json_decimals_never_pass_through_float() -> None:
    text = b'{"a": 0.1000000000000000000000000001, "b": 12345678901234567890.5, "c": 3, "d": 1e3}'
    data = decode_json(text)
    assert data["a"] == Decimal("0.1000000000000000000000000001")
    assert str(data["b"]) == "12345678901234567890.5" and data["c"] == 3
    assert data["d"] == Decimal("1E+3") and isinstance(data["d"], Decimal)
    for bad in (b'{"v": NaN}', b'{"v": Infinity}', b'{"v": -Infinity}'):
        with pytest.raises(ValueError):
            decode_json(bad)


def test_non_finite_json_number_is_a_format_error() -> None:
    ft = FakeTime()
    router = scripted(httpx.Response(200, content=b'{"v": NaN}'))
    with pytest.raises(DataFormatError, match="non-finite"):
        run(client(router, ft, policy()).get_json(URL, "x"))
    assert len(router.requests) == 1


def test_sec_fact_values_keep_every_digit() -> None:
    from tests.unit.p2.helpers import sec

    precise = "123456789012.123456789012345"
    body = (b'{"cik": 999999, "entityName": "ZZ", "facts": {"us-gaap": {"Revenues": {"units": '
            b'{"USD": [{"start": "2024-10-01", "end": "2025-09-30", "val": ' + precise.encode()
            + b', "accn": "0000999999-25-000005", "fy": 2025, "fp": "FY", "form": "10-K", '
            b'"filed": "2025-11-14"}]}}}}}')  # fmt: skip

    def facts_only(req: httpx.Request) -> httpx.Response | None:
        return httpx.Response(200, content=body) if "companyfacts" in req.url.path else None

    p, _ = sec(Router(override=facts_only))
    bundle = run(p.fetch_xbrl_company(CIK_A))
    (fact,) = bundle.facts.records
    assert str(fact.value) == precise and bundle.fiscal_year_end == "0930"


def test_adapter_instances_keep_one_client_and_share_the_injected_limiter() -> None:
    from pqp.market_data.providers.sec_edgar import SecEdgarProvider

    ft = FakeTime()
    limiter = RateLimiter([RateLimit(calls=5, per_seconds=1)], clock=ft.clock, sleep=ft.sleep)
    make: Callable[[], SecEdgarProvider] = lambda: SecEdgarProvider(  # noqa: E731
        settings(), transport=httpx.MockTransport(Router()), rate_limiter=limiter
    )
    a, b = make(), make()
    assert a._client() is a._client()
    assert a._client()._limiter is b._client()._limiter is limiter
