"""WebSocket /api/v1/ws (WP9-2). Cookie-authenticated (close 4401 otherwise); subscribe /
unsubscribe / ping; heartbeat; events from the in-process EventPublisher. Transport only: no
market-data collection is started and nothing external is connected."""

from __future__ import annotations

import contextlib
import json
import logging
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import anyio
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from pqp.api.container import AppContainer
from pqp.api.deps import ACCESS_COOKIE
from pqp.auth.models import Permission
from pqp.services.events import Subscription, parse_topic

log = logging.getLogger(__name__)
router = APIRouter()
CLOSE_UNAUTHENTICATED = 4401
CLOSE_FORBIDDEN_ORIGIN = 4403
MAX_MESSAGE_BYTES = 4096


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _origin_allowed(websocket: WebSocket, allowed: tuple[str, ...]) -> bool:
    """Cross-site WebSocket hijacking guard. Browsers always send Origin: it must be in the
    configured allow-list, or (empty list) be the same host as the request. A client without an
    Origin header is not a browser page and still needs the access cookie."""
    origin = websocket.headers.get("origin")
    if origin is None:
        return True
    if allowed:
        return origin.rstrip("/") in {a.rstrip("/") for a in allowed}
    host = websocket.headers.get("host", "")
    parsed = urlsplit(origin)
    return parsed.scheme in ("http", "https") and bool(host) and parsed.netloc == host


def _authorised(c: AppContainer, token: str | None) -> bool:
    p = c.auth.authenticate(token)
    return p is not None and p.can(Permission.RESEARCH_READ)


async def _handle(raw: str, sub: Subscription, max_topics: int) -> list[dict[str, Any]]:
    if len(raw.encode()) > MAX_MESSAGE_BYTES:
        return [{"type": "error", "code": "MESSAGE_TOO_LARGE", "message": "message too large"}]
    try:
        msg = json.loads(raw)
    except json.JSONDecodeError:
        return [{"type": "error", "code": "INVALID_MESSAGE", "message": "invalid JSON"}]
    op = msg.get("op") if isinstance(msg, dict) else None
    if op == "ping":
        return [{"type": "pong"}]
    if op not in ("subscribe", "unsubscribe"):
        return [{"type": "error", "code": "INVALID_MESSAGE", "message": "unknown op"}]
    topics = msg.get("topics")
    if not isinstance(topics, list) or not topics:
        return [{"type": "error", "code": "INVALID_MESSAGE", "message": "topics must be a list"}]
    valid = frozenset(t for t in topics if parse_topic(t) is not None)
    unknown = [str(t)[:80] for t in topics if parse_topic(t) is None]
    out: list[dict[str, Any]] = []
    if unknown:
        out.append(
            {
                "type": "error",
                "code": "UNKNOWN_TOPIC",
                "message": f"unknown topic(s): {', '.join(unknown[:10])}",
            }
        )
    if op == "subscribe":
        if len(sub.topics | valid) > max_topics:
            return [
                *out,
                {
                    "type": "error",
                    "code": "TOO_MANY_TOPICS",
                    "message": f"at most {max_topics} topics",
                },
            ]
        sub.add(valid)
    else:
        sub.remove(valid)
    out.append({"type": "subscribed", "topics": sorted(sub.topics)})
    return out


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    c = websocket.app.state.container
    assert isinstance(c, AppContainer)
    token = websocket.cookies.get(ACCESS_COOKIE)
    await websocket.accept()
    if not _origin_allowed(websocket, c.config.ws_allowed_origins):
        await websocket.close(code=CLOSE_FORBIDDEN_ORIGIN)
        return
    if not _authorised(c, token):
        await websocket.close(code=CLOSE_UNAUTHENTICATED)
        return
    sub = c.services.events.subscribe()
    counter = websocket.app.state.ws_connections
    counter.add(1)  # WP10-4: active connections, for /system/status
    send_out, recv_out = anyio.create_memory_object_stream[dict[str, Any]](1000)
    close_code: int | None = None

    async def sender() -> None:
        async for msg in recv_out:
            if not _authorised(c, token):  # re-checked before every send (digest lookup)
                raise PermissionError
            await websocket.send_json(msg)

    async def heartbeat() -> None:
        while True:
            await anyio.sleep(c.config.ws_heartbeat_seconds)
            if not _authorised(c, token):  # expired / revoked session: close the socket
                raise PermissionError
            await send_out.send({"type": "heartbeat", "ts": _now()})

    async def pump() -> None:
        while True:
            ev = await sub.next()
            await send_out.send(
                {"type": "event", "topic": ev.topic, "data": ev.data, "ts": ev.ts.isoformat()}
            )

    async def receiver() -> None:
        while True:
            raw = await websocket.receive_text()
            if not _authorised(c, token):
                raise PermissionError
            for reply in await _handle(raw, sub, c.config.ws_max_topics):
                await send_out.send(reply)

    try:
        async with anyio.create_task_group() as tg:
            for f in (sender, heartbeat, pump, receiver):
                tg.start_soon(f)
    except* WebSocketDisconnect:
        pass  # the client went away
    except* PermissionError:  # expired / revoked session
        close_code = CLOSE_UNAUTHENTICATED
    except* Exception as eg:
        log.warning("websocket closed after error: %s", type(eg.exceptions[0]).__name__)
        close_code = 1011
    finally:
        counter.add(-1)
        sub.close()
        send_out.close()
        recv_out.close()
    if close_code is not None:
        with contextlib.suppress(Exception):
            await websocket.close(code=close_code)
