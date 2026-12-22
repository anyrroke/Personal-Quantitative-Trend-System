"""Small JSON-over-HTTP helper shared by the SEC EDGAR and FRED adapters (P2, R2).

* Network access goes through an injectable `httpx` transport, so tests run on mocked
  responses only. Secrets passed as query parameters are redacted from the raw envelope and
  from every error message.
* Every HTTP attempt - first try, every retry, every page - first acquires the (shared) rate
  limiter, so a provider's configured rate holds across retries, pages and concurrent tasks.
* Retries live here, not in callers: 429 honours Retry-After (seconds or HTTP-date, capped by
  `max_retry_wait_s`), 5xx / network errors back off exponentially (RetryPolicy, capped,
  optional jitter), and 400/401/403/404 / malformed responses fail at once. Without a
  RetryPolicy exactly one attempt is made.
* JSON numbers with a fraction or exponent are decoded straight to Decimal (never float);
  NaN / Infinity literals are rejected as malformed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from pqp.market_data.providers.base import RawEnvelope
from pqp.market_data.providers.config import RateLimit, RetryPolicy
from pqp.market_data.providers.errors import (
    AuthenticationError,
    DataFormatError,
    PermissionDeniedError,
    ProviderError,
    ProviderUnavailableError,
    RateLimitedError,
    SymbolNotFoundError,
)
from pqp.market_data.resilience import RateLimiter, parse_retry_after

__all__ = ["DEFAULT_MAX_RETRY_WAIT_S", "JsonHttpClient", "RateLimiter", "Sleep", "decode_json"]

log = logging.getLogger(__name__)
Sleep = Callable[[float], Awaitable[None]]
DEFAULT_MAX_RETRY_WAIT_S = 300.0


class _NonFiniteJson(ValueError):
    pass


def _reject_constant(name: str) -> Any:
    raise _NonFiniteJson(name)


def decode_json(content: bytes) -> Any:
    """JSON with exact decimals: 0.1 -> Decimal('0.1'); NaN / Infinity are refused."""
    return json.loads(content, parse_float=Decimal, parse_constant=_reject_constant)


REDACTED = "***"


class JsonHttpClient:
    def __init__(
        self,
        source: str,
        *,
        headers: Mapping[str, str] | None = None,
        secret_params: Sequence[str] = (),
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 30.0,
        limits: Sequence[RateLimit] = (),
        limiter: RateLimiter | None = None,
        retry: RetryPolicy | None = None,
        max_retry_wait_s: float = DEFAULT_MAX_RETRY_WAIT_S,
        clock: Callable[[], datetime] | None = None,
        sleep: Sleep = asyncio.sleep,
        rand: Callable[[], float] = random.random,
        follow_redirects: bool = False,
    ) -> None:
        self.source = source
        self._headers = dict(headers or {})
        self._secret = set(secret_params)
        self._transport = transport
        self._timeout = timeout_s
        # a shared limiter wins; `limits` alone gives this client a private one (legacy)
        self._limiter = limiter or (RateLimiter(limits) if limits else None)
        self._retry = retry
        self._max_wait = max_retry_wait_s
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep
        self._rand = rand
        self._follow = follow_redirects  # e.g. a CDN answering 307 to the real host
        self.attempts = 0  # HTTP attempts sent by this client (observability / tests)
        self.last_headers: dict[str, str] = {}  # response headers of the last success

    def _public(self, params: Mapping[str, Any]) -> dict[str, Any]:
        return {k: (REDACTED if k in self._secret else v) for k, v in params.items()}

    def _error(self, response: httpx.Response, endpoint: str) -> ProviderError | None:
        status = response.status_code
        if status == 200:
            return None
        if status == 401:
            return AuthenticationError(self.source, f"{endpoint}: HTTP 401")
        if status == 403:
            return PermissionDeniedError(self.source, f"{endpoint}: HTTP 403")
        if status == 402:  # Payment Required: the subscription plan does not include this endpoint
            return PermissionDeniedError(self.source, f"{endpoint}: HTTP 402 (not in plan)")
        if status == 404:
            return SymbolNotFoundError(self.source, f"{endpoint}: HTTP 404")
        if status == 429:
            wait = parse_retry_after(response.headers.get("Retry-After"), self._clock())
            return RateLimitedError(self.source, f"{endpoint}: HTTP 429", wait)
        if status >= 500:
            return ProviderUnavailableError(self.source, f"{endpoint}: HTTP {status}")
        return DataFormatError(self.source, f"{endpoint}: unexpected HTTP {status}")

    def _delay(self, attempt: int, error: ProviderError) -> float:
        """Wait before retry number `attempt`; raises when Retry-After exceeds the cap."""
        assert self._retry is not None
        delay = self._retry.delay(attempt)
        if self._retry.jitter:
            delay *= 0.5 + self._rand()  # 50%-150%
        if isinstance(error, RateLimitedError) and error.retry_after is not None:
            if error.retry_after > self._max_wait:
                raise RateLimitedError(
                    self.source,
                    f"{error}; Retry-After {error.retry_after:.0f}s exceeds the "
                    f"{self._max_wait:.0f}s limit - not waiting",
                    error.retry_after,
                ) from None
            delay = max(delay, error.retry_after)
        return delay

    async def get_json(
        self, url: str, endpoint: str, params: Mapping[str, Any] | None = None
    ) -> tuple[Any, RawEnvelope]:
        params = dict(params or {})
        public = {"url": url, **self._public(params)}
        return await self._send("GET", url, endpoint, public, params=params)

    async def get_text(
        self, url: str, endpoint: str, params: Mapping[str, Any] | None = None
    ) -> tuple[str, RawEnvelope]:
        """GET a non-JSON body (CSV, HTML) with the same limiter, retries and error mapping.
        The envelope keeps the text; nothing is decoded."""
        params = dict(params or {})
        public = {"url": url, **self._public(params)}
        payload, raw = await self._send("GET", url, endpoint, public, params=params, text=True)
        return str(payload), raw

    async def post_json(
        self,
        url: str,
        endpoint: str,
        body: Mapping[str, Any],
        *,
        headers: Mapping[str, str] | None = None,
        public_body: Mapping[str, Any] | None = None,
    ) -> tuple[Any, RawEnvelope]:
        """POST a JSON body (e.g. JSON-RPC). `headers` (auth) never reach the raw envelope or
        errors; `public_body` is what the envelope records (default: the body itself).
        Server-sent-event responses (text/event-stream) are reduced to their last JSON event."""
        public = {"url": url, "body": dict(public_body if public_body is not None else body)}
        return await self._send("POST", url, endpoint, public, json_body=dict(body),
                                extra_headers=dict(headers or {}))  # fmt: skip

    async def get_bytes(
        self, url: str, endpoint: str, params: Mapping[str, Any] | None = None
    ) -> tuple[bytes, RawEnvelope]:
        """GET a binary body (e.g. a zip file) with the same limiter, retries and error mapping.
        The envelope records the size and content type, not the bytes."""
        params = dict(params or {})
        public = {"url": url, **self._public(params)}
        payload, raw = await self._send("GET", url, endpoint, public, params=params, binary=True)
        return bytes(payload), raw

    async def _send(
        self,
        method: str,
        url: str,
        endpoint: str,
        public: dict[str, Any],
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        text: bool = False,
        binary: bool = False,
    ) -> tuple[Any, RawEnvelope]:
        attempt = 0
        async with httpx.AsyncClient(
            transport=self._transport,
            timeout=self._timeout,
            headers=self._headers,
            follow_redirects=self._follow,
        ) as client:
            while True:
                attempt += 1
                if self._limiter is not None:
                    await self._limiter.acquire()  # every attempt, including retries
                self.attempts += 1
                error: ProviderError | None
                try:
                    if method == "GET":
                        response = await client.get(url, params=params)
                    else:
                        response = await client.post(url, json=json_body, headers=extra_headers)
                except httpx.HTTPError as exc:  # the message may contain the URL: never echo it
                    error = ProviderUnavailableError(
                        self.source, f"{endpoint}: {type(exc).__name__}"
                    )
                else:
                    error = self._error(response, endpoint)
                    if error is None:
                        self.last_headers = dict(response.headers)
                        if binary:
                            env = self._text_envelope(
                                response, endpoint, public, f"<{len(response.content)} bytes>"
                            )
                            return response.content, env
                        if text:
                            return response.text, self._text_envelope(response, endpoint, public)
                        return self._parse(response, endpoint, public)
                retries = self._retry.max_attempts if self._retry else 1
                if not error.retryable or attempt >= retries:
                    raise error
                delay = self._delay(attempt, error)
                log.warning("%s; retry %d/%d in %.1fs", error, attempt, retries - 1, delay)
                await self._sleep(delay)

    def _text_envelope(
        self,
        response: httpx.Response,
        endpoint: str,
        public: dict[str, Any],
        text: str | None = None,
    ) -> RawEnvelope:
        return RawEnvelope(
            source=self.source,
            endpoint=endpoint,
            request_params=public,
            received_at=self._clock(),
            http_status=response.status_code,
            content_type=response.headers.get("content-type"),
            payload_json=None,
            payload_text=response.text if text is None else text,
        )

    def _parse(
        self, response: httpx.Response, endpoint: str, public: dict[str, Any]
    ) -> tuple[Any, RawEnvelope]:
        content = response.content
        if response.headers.get("content-type", "").startswith("text/event-stream"):
            events = [line[5:].strip() for line in response.text.splitlines()
                      if line.startswith("data:")]  # fmt: skip
            content = events[-1].encode() if events else b""
        try:
            payload = decode_json(content)
        except _NonFiniteJson as exc:
            raise DataFormatError(
                self.source, f"{endpoint}: non-finite JSON number {exc}"
            ) from None
        except ValueError:
            raise DataFormatError(self.source, f"{endpoint}: response is not JSON") from None
        raw = RawEnvelope(
            source=self.source,
            endpoint=endpoint,
            request_params=public,
            received_at=self._clock(),
            http_status=response.status_code,
            content_type=response.headers.get("content-type"),
            payload_json=payload if isinstance(payload, dict | list) else None,
            payload_text=None if isinstance(payload, dict | list) else response.text,
        )
        return payload, raw
