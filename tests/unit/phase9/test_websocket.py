"""WebSocket /api/v1/ws (WP9-2): cookie auth (4401), subscribe / unsubscribe / ping, events
from the in-process publisher, heartbeat, UNKNOWN_TOPIC. Nothing external is connected."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from pqp.api.config import ApiConfig
from pqp.services.events import InProcessEventPublisher, parse_topic
from tests.unit.phase9.conftest import CSRF, login, make_client, make_container

WS = "/api/v1/ws"


def _client(heartbeat: float = 30.0) -> tuple[TestClient, str]:
    c = make_client(
        make_container(config=ApiConfig(app_env="test", ws_heartbeat_seconds=heartbeat))
    )
    login(c)
    token = c.cookies.get("pqp_access")
    assert token
    return c, token


def test_rejects_missing_or_invalid_cookie_with_4401() -> None:
    c = make_client(make_container())
    for headers in ({}, {"cookie": "pqp_access=forged"}):
        with (
            pytest.raises(WebSocketDisconnect) as e,
            c.websocket_connect(WS, headers=headers) as ws,
        ):
            ws.receive_json()
        assert e.value.code == 4401


def test_rejects_a_logged_out_session() -> None:
    c, token = _client()
    assert c.post("/api/v1/auth/logout", headers=CSRF).status_code == 200
    with (
        pytest.raises(WebSocketDisconnect) as e,
        c.websocket_connect(WS, headers={"cookie": f"pqp_access={token}"}) as ws,
    ):
        ws.receive_json()
    assert e.value.code == 4401


def test_subscribe_event_unsubscribe_and_ping() -> None:
    c, token = _client()
    publisher = c.app.state.container.services.events  # type: ignore[attr-defined]
    assert isinstance(publisher, InProcessEventPublisher)
    with c.websocket_connect(WS, headers={"cookie": f"pqp_access={token}"}) as ws:
        ws.send_json({"op": "ping"})
        assert ws.receive_json() == {"type": "pong"}
        ws.send_json({"op": "subscribe", "topics": ["quotes:1", "risk_alerts"]})
        assert ws.receive_json() == {"type": "subscribed", "topics": ["quotes:1", "risk_alerts"]}
        assert publisher.publish("quotes:2", {"ignored": True}) == 0  # not subscribed
        assert publisher.publish("quotes:1", {"label": "SYNTHETIC-TEST-DATA", "last": 1.5}) == 1
        ev = ws.receive_json()
        assert ev["type"] == "event" and ev["topic"] == "quotes:1"
        assert ev["data"] == {"label": "SYNTHETIC-TEST-DATA", "last": 1.5} and ev["ts"]
        ws.send_json({"op": "unsubscribe", "topics": ["quotes:1"]})
        assert ws.receive_json() == {"type": "subscribed", "topics": ["risk_alerts"]}
        publisher.publish("quotes:1", {"after": "unsubscribe"})
        publisher.publish("risk_alerts", {"level": "R3"})
        ev2 = ws.receive_json()
        assert ev2["topic"] == "risk_alerts"  # the quotes:1 event was not delivered
    assert publisher.subscribers() == 0  # cleaned up on disconnect


def test_unknown_topic_and_invalid_messages() -> None:
    c, token = _client()
    with c.websocket_connect(WS, headers={"cookie": f"pqp_access={token}"}) as ws:
        ws.send_json({"op": "subscribe", "topics": ["orders:1", "watchlist:core"]})
        err = ws.receive_json()
        assert err["type"] == "error" and err["code"] == "UNKNOWN_TOPIC"
        assert "orders:1" in err["message"]
        assert ws.receive_json() == {"type": "subscribed", "topics": ["watchlist:core"]}
        ws.send_text("not json")
        assert ws.receive_json()["code"] == "INVALID_MESSAGE"
        ws.send_json({"op": "trade"})
        assert ws.receive_json()["code"] == "INVALID_MESSAGE"
        ws.send_text("x" * 5000)
        assert ws.receive_json()["code"] == "MESSAGE_TOO_LARGE"


def test_heartbeat_with_injected_interval() -> None:
    c, token = _client(heartbeat=0.05)
    with c.websocket_connect(WS, headers={"cookie": f"pqp_access={token}"}) as ws:
        first, second = ws.receive_json(), ws.receive_json()
        assert first["type"] == second["type"] == "heartbeat" and first["ts"]


def test_topic_grammar() -> None:
    for ok in ("quotes:1", "quotes:123456", "risk_alerts", "watchlist:core-1"):
        assert parse_topic(ok) == ok
    for bad in (
        "quotes:0",
        "quotes:x",
        "orders:1",
        "watchlist:",
        "risk_alerts:1",
        5,
        None,
        "watchlist:" + "a" * 65,
    ):
        assert parse_topic(bad) is None
    with pytest.raises(ValueError, match="unknown topic"):
        InProcessEventPublisher().publish("orders:1", {})


def test_session_expiring_during_the_connection_is_closed_with_4401() -> None:
    from datetime import timedelta

    from tests.unit.phase9.conftest import Clock
    from tests.unit.phase9.synthetic import DECISION_TIME

    clock = Clock(DECISION_TIME)
    cfg = ApiConfig(app_env="test", ws_heartbeat_seconds=0.05)
    c = make_client(make_container(config=cfg, clock=clock))
    login(c)
    token = c.cookies.get("pqp_access")
    with c.websocket_connect(WS, headers={"cookie": f"pqp_access={token}"}) as ws:
        assert ws.receive_json()["type"] == "heartbeat"
        clock.at += timedelta(minutes=11)  # the 10-minute access token has expired
        with pytest.raises(WebSocketDisconnect) as e:
            for _ in range(100):
                ws.receive_json()
        assert e.value.code == 4401
