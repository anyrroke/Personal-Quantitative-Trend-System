"""HTTP middleware (pure ASGI): request id, CSRF header guard for POST, request timeout, and a
last-resort handler turning any unexpected exception into a stack-free INTERNAL_ERROR body.

The timeout answers 504 without waiting for the handler: a synchronous handler running in the
thread pool cannot be interrupted, so it is left to finish in the background and whatever it
sends or raises afterwards is discarded (and logged)."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import MutableMapping
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pqp.api.envelope import error_response

log = logging.getLogger(__name__)
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "pqp-web"


def _header(scope: Scope, name: bytes) -> str | None:
    for k, v in scope.get("headers", ()):
        if k.lower() == name:
            return bytes(v).decode("latin-1")
    return None


def _late(task: asyncio.Task[Any]) -> None:
    if not task.cancelled() and task.exception() is not None:
        log.warning("timed-out request finished with %s", type(task.exception()).__name__)


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp, timeout_seconds: float, max_body_bytes: int) -> None:
        self.app = app
        self._timeout = timeout_seconds
        self._max_body = max_body_bytes

    async def _read_body(self, scope: Scope, receive: Receive) -> bytes | None:
        """The whole request body, or None when it exceeds the cap (checked on Content-Length
        and while streaming - a lying or missing Content-Length cannot get past it)."""
        declared = _header(scope, b"content-length")
        if declared is not None and (not declared.isdecimal() or int(declared) > self._max_body):
            return None
        chunks: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > self._max_body:
                return None
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        return b"".join(chunks)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        rid = uuid.uuid4().hex
        state: MutableMapping[str, Any] = scope.setdefault("state", {})
        state["request_id"] = rid
        path = scope.get("path", "")
        csrf = _header(scope, CSRF_HEADER.lower().encode())
        if scope.get("method") == "POST" and csrf != CSRF_VALUE:
            await error_response(403, f"missing {CSRF_HEADER} header", rid)(scope, receive, send)
            return
        if scope.get("method") in ("POST", "PUT", "PATCH"):
            body = await self._read_body(scope, receive)
            if body is None:
                await error_response(413, "request body too large", rid)(scope, receive, send)
                return
            replayed = False

            async def replay() -> Message:
                nonlocal replayed
                if not replayed:
                    replayed = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return await receive()

            receive = replay
        started = False
        abandoned = False

        async def guarded_send(message: Message) -> None:
            nonlocal started
            if abandoned:
                return  # the client already received the 504
            if message["type"] == "http.response.start":
                started = True
                headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() not in (b"x-request-id", b"cache-control")
                ]
                headers += [(b"x-request-id", rid.encode()), (b"cache-control", b"no-store")]
                message = {**message, "headers": headers}
            await send(message)

        task = asyncio.ensure_future(self.app(scope, receive, guarded_send))
        done, _ = await asyncio.wait({task}, timeout=self._timeout)
        if not done:
            abandoned = True
            task.add_done_callback(_late)
            if not started:
                log.warning("request timed out request_id=%s path=%s", rid, path)
                await error_response(504, "request timed out", rid)(scope, receive, send)
            return
        exc = task.exception()
        if exc is None:
            return
        log.error("unhandled error request_id=%s path=%s", rid, path, exc_info=exc)
        if not started:  # never leak a stack trace / internal detail to the client
            await error_response(500, "internal error", rid)(scope, receive, send)


# WP10-6: conservative headers for a JSON API used only through the same-origin web app.
# HSTS is NOT sent: the local deployment is plain HTTP on 127.0.0.1 (no TLS terminator); it
# belongs to the reverse proxy of a future HTTPS deployment (Phase 10-C).
SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cross-origin-resource-policy", b"same-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=()"),
)


# API responses are data only; the web UI (served same-origin by pqp.runtime) may load its own
# scripts / styles and open its own WebSocket - nothing from any other origin.
API_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"),
    (b"cache-control", b"no-store"),
)
UI_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (
        b"content-security-policy",
        b"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        b"connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
        b"form-action 'self'; frame-ancestors 'none'",
    ),
    (b"cache-control", b"no-cache"),
)


class SecurityHeadersMiddleware:
    """Adds SECURITY_HEADERS (+ API or UI policy by path) to every HTTP response (pure ASGI;
    never removes headers)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        policy = API_HEADERS if str(scope.get("path", "")).startswith("/api/") else UI_HEADERS

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                present = {k.lower() for k, _ in message.get("headers", [])}
                extra = [(k, v) for k, v in (*SECURITY_HEADERS, *policy) if k not in present]
                message["headers"] = [*message.get("headers", []), *extra]
            await send(message)

        await self.app(scope, receive, send_with_headers)
