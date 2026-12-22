"""WP10-4 / WP10-6: liveness vs readiness vs business status, security headers, no CORS,
graceful shutdown, WebSocket connection gauge, and log redaction / rotation. No database."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pqp.api.app import create_app
from pqp.api.config import ApiConfig
from pqp.api.container import build_container
from pqp.core.logging import configure_logging, redact
from tests.unit.phase9.conftest import CSRF, PASSWORD, login, make_auth, make_container
from tests.unit.phase9.synthetic import DECISION_TIME

API = "/api/v1"
BASE = "https://testserver"


def _client(probes: dict[str, object] | None = None, hooks: tuple[object, ...] = ()) -> TestClient:
    from pqp.auth.models import Permission
    from pqp.auth.service import create_user

    auth = make_auth(lambda: DECISION_TIME)
    create_user(auth, "alice", PASSWORD, frozenset(Permission))
    c = build_container(ApiConfig(app_env="test"), None, auth, lambda: DECISION_TIME,
                        probes=probes, on_shutdown=hooks)  # type: ignore[arg-type]  # fmt: skip
    return TestClient(create_app(c), base_url=BASE)


def test_liveness_is_public_and_independent_of_dependencies() -> None:
    c = _client({"db": lambda: (False, "down")})
    r = c.get(f"{API}/health/live")
    assert r.status_code == 200 and r.json()["data"]["alive"] is True


def test_readiness_reflects_dependencies_and_never_shows_config() -> None:
    ok = _client({"application_database": lambda: (True, "application database reachable")})
    r = ok.get(f"{API}/health/ready")
    assert r.status_code == 200 and r.json()["data"]["ready"] is True
    down = _client({"application_database": lambda: (False, "unreachable (OperationalError)")})
    r = down.get(f"{API}/health/ready")
    body = r.json()
    assert r.status_code == 503 and body["data"]["ready"] is False
    assert "DEPENDENCY_DOWN:application_database" in body["meta"]["flags"]
    assert "postgresql" not in r.text.lower() and "password" not in r.text.lower()

    def boom() -> tuple[bool, str]:
        raise RuntimeError("secret detail postgresql://u:pw@h/db")

    raising = _client({"db": boom})
    r = raising.get(f"{API}/health/ready")
    assert r.status_code == 503 and "secret detail" not in r.text and "pw@" not in r.text


def test_in_memory_auth_is_flagged_as_non_production_in_readiness() -> None:
    r = _client().get(f"{API}/health/ready").json()
    assert "AUTH_STORE_IN_MEMORY_NON_PRODUCTION" in r["meta"]["flags"]


def test_system_status_requires_login_and_reports_missing_data_honestly() -> None:
    c = _client()
    assert c.get(f"{API}/system/status").status_code == 401
    login(c)
    body = c.get(f"{API}/system/status").json()
    assert body["meta"]["status"] == "INSUFFICIENT_DATA"
    assert "NO_DATA_SOURCE_CONFIGURED" in body["meta"]["flags"]
    assert body["data"]["data_source"] == {"configured": False, "status": "INSUFFICIENT_DATA"}
    assert body["data"]["event_bus"]["persistent"] is False
    assert body["data"]["providers"]["enabled"] == []


def test_websocket_connections_are_counted() -> None:
    c = TestClient(create_app(make_container()), base_url=BASE)
    login(c)
    token = c.cookies.get("pqp_access")
    hdr = {"cookie": f"pqp_access={token}", "origin": BASE}
    with c.websocket_connect(f"{API}/ws", headers=hdr) as ws:
        ws.send_json({"op": "ping"})
        assert ws.receive_json()["type"] == "pong"
        status = c.get(f"{API}/system/status").json()
        assert status["data"]["websocket"]["connections"] == 1
    assert c.get(f"{API}/system/status").json()["data"]["websocket"]["connections"] == 0


@pytest.mark.parametrize("path", ["/health", "/health/live", "/market/overview", "/nope"])
def test_security_headers_on_every_response_and_no_cors(path: str) -> None:
    r = _client().get(API + path, headers={"Origin": "https://evil.example"})
    h = {k.lower(): v for k, v in r.headers.items()}
    assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"
    assert h["referrer-policy"] == "no-referrer" and h["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in h["content-security-policy"]
    assert "access-control-allow-origin" not in h  # no CORS: same-origin through the web app
    assert "strict-transport-security" not in h  # plain-HTTP localhost: HSTS belongs to TLS


def test_graceful_shutdown_drains_and_runs_hooks() -> None:
    calls: list[str] = []
    c = _client(hooks=(lambda: calls.append("dispose"),))
    with c:  # lifespan start ... stop
        assert c.get(f"{API}/health/ready").status_code == 200
    assert calls == ["dispose"]
    assert c.app.state.draining.is_set()  # type: ignore[attr-defined]


def test_post_without_csrf_header_is_refused_even_with_security_headers() -> None:
    c = _client()
    login(c)
    r = c.post(f"{API}/reports", json={"kind": "risk", "subject": "portfolio"})
    assert r.status_code == 403 and r.headers["x-frame-options"] == "DENY"
    assert c.post(f"{API}/reports", json={"kind": "risk", "subject": "portfolio"},
                  headers=CSRF).status_code == 200  # fmt: skip


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        ("connect postgresql+psycopg://pqp_app:S3cretPw@127.0.0.1:5432/pqp", "S3cretPw"),
        ("password=hunter2 next", "hunter2"),
        ('api_key: "abcd1234efgh"', "abcd1234efgh"),
        ("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig", "eyJhbGciOiJIUzI1NiJ9"),
        ("cookie pqp_refresh=Zm9vYmFyYmF6cXV4", "Zm9vYmFyYmF6cXV4"),
        ("token=abc.def-ghi", "abc.def-ghi"),
        # independent review P1-3 (2026-12-04)
        ("PGPASSWORD=sekret pg_dump", "sekret"),
        ('{"password": "hunter2", "user": "a"}', "hunter2"),
        ('{"refresh_token":"abc.def"}', "abc.def"),
        ("postgresql+psycopg://u:pa/ss@localhost/db", "pa/ss"),
        ("postgresql://u:p@ss@localhost/db", "p@ss"),
        ("db_password: 's3cr3t value'", "s3cr3t"),
        ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA"),
        ("Cookie: session=abc123def456; theme=dark", "abc123def456"),
    ],
)
def test_redaction_removes_secrets(raw: str, secret: str) -> None:
    out = redact(raw)
    assert secret not in out and "***" in out


def test_request_ids_and_normal_text_are_not_redacted() -> None:
    text = "request 3f9a8c7d6e5b4a39 finished: status OK, 12 rows (token count 5 is fine)"
    assert redact("request 3f9a8c7d6e5b4a39 finished: status OK") == (
        "request 3f9a8c7d6e5b4a39 finished: status OK"
    )
    assert "3f9a8c7d6e5b4a39" in redact(text)


def test_json_rotating_file_log_is_redacted_and_private(tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "api.log"
    configure_logging("INFO", json_format=True, log_file=log_file, max_bytes=2000, backup_count=2)
    try:
        log = logging.getLogger("pqp.test")
        log.info("login password=%s for %s", "hunter2", "alice")
        try:
            raise ValueError("db postgresql://u:topsecret@h/db failed")
        except ValueError:
            log.exception("boom")
        for i in range(60):  # force rotation
            log.info("filler line %d %s", i, "x" * 40)
    finally:
        configure_logging("INFO")
    content = "".join(p.read_text() for p in log_file.parent.iterdir())
    assert "hunter2" not in content and "topsecret" not in content
    first = json.loads(log_file.read_text().splitlines()[0])
    assert {"ts", "level", "logger", "message"} <= set(first)
    assert first["ts"].endswith("+00:00")
    assert (log_file.stat().st_mode & 0o777) == 0o600
    assert len(list(log_file.parent.iterdir())) == 3  # api.log + 2 rotated backups


def test_third_party_handlers_are_redacted_too(caplog: pytest.LogCaptureFixture) -> None:
    root_handler = logging.StreamHandler()
    logging.getLogger().addHandler(root_handler)
    try:
        configure_logging("INFO")
        from pqp.core.logging import RedactingFilter

        assert any(isinstance(f, RedactingFilter) for f in root_handler.filters)
    finally:
        logging.getLogger().removeHandler(root_handler)


def test_readiness_is_false_while_draining() -> None:
    from pqp.services.container import HealthService

    h = HealthService("POSTGRESQL_PERSISTENT", "IN_PROCESS", lambda: DECISION_TIME,
                      {"db": lambda: (True, "ok")})  # fmt: skip
    assert h.readiness().value["ready"] is True  # type: ignore[index]
    drained = h.readiness(draining=True)
    assert drained.value["ready"] is False and "DRAINING" in drained.flags  # type: ignore[index]
