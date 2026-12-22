"""REST API (WP9-1) through FastAPI's TestClient: every contract endpoint, envelope, error
format, auth / CSRF / permissions, pagination, timeout, no stack traces or secrets."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pqp.api.app import create_app
from pqp.api.config import ApiConfig
from pqp.api.container import AppContainer
from pqp.auth.models import Permission
from pqp.core.errors import ConfigurationError
from pqp.services.research import MarketOverviewService
from pqp.services.result import ServiceResult
from tests.unit.phase9.conftest import CSRF, login, make_client, make_container
from tests.unit.phase9.synthetic import repositories

API = "/api/v1"
META_KEYS = {
    "status",
    "trust",
    "calibration",
    "as_of",
    "known_at",
    "sources",
    "flags",
    "errors",
    "request_id",
}
READ_GETS = [
    "/market/overview",
    "/watchlists",
    "/watchlists/core",
    "/instruments/1",
    "/instruments/1/bars",
    "/instruments/1/intelligence",
    "/instruments/1/valuation",
    "/portfolio",
    "/portfolio/risk",
    "/intelligence/feed",
]
PAGED = {
    "/watchlists",
    "/watchlists/core",
    "/instruments/1/bars",
    "/intelligence/feed",
    "/reports",
    "/jobs",
}
OTHER_GETS = ["/reports", "/jobs", "/auth/me", "/backtests/abc", "/reports/abc", "/jobs/abc"]
BT: dict[str, Any] = {
    "strategy": {
        "strategy_id": "ZZ-MOM",
        "rules": [{"signal": "momentum", "op": ">", "threshold": -1}],
        "rank_by": "momentum",
        "max_positions": 2,
    },
    "start": "2022-01-03",
    "end": "2023-06-30",
}
PF = {
    "cash": 5000,
    "holdings": [
        {"instrument_id": 1, "symbol": "ZZS1", "quantity": 10},
        {"instrument_id": 3, "symbol": "ZZS3", "quantity": 5},
    ],
    "optimization": "RISK_PARITY",
    "max_weight": 0.8,
}
SIZE = {"symbol": "ZZS1", "entry_price": 100, "equity": 100000, "available_cash": 50000, "atr": 2}
POSTS: list[tuple[str, dict[str, Any]]] = [
    ("/backtests", BT),
    ("/portfolio/analysis", PF),
    ("/sizing", SIZE),
    ("/reports", {"kind": "risk", "subject": "portfolio"}),
    ("/jobs/watchlist-analysis", {"watchlist_id": "core"}),
]


@pytest.fixture(scope="module")
def full() -> TestClient:
    c = make_client(make_container(repositories()))
    login(c)
    return c


def check_envelope(body: dict[str, Any], paged: bool = False) -> dict[str, Any]:
    assert set(body) == ({"meta", "data", "page"} if paged else {"meta", "data"}), body.keys()
    meta: dict[str, Any] = body["meta"]
    assert set(meta) == META_KEYS
    assert meta["calibration"] == "UNVALIDATED" and len(meta["request_id"]) == 32
    assert meta["status"] in (
        "OK",
        "PARTIAL",
        "STALE",
        "INSUFFICIENT_DATA",
        "NOT_COMPARABLE",
        "INVALID_INPUT",
    )
    if paged:
        assert set(body["page"]) == {"limit", "next_cursor"}
    return meta


def check_error(r: Any, status: int, code: str) -> dict[str, Any]:
    assert r.status_code == status, r.text
    body: dict[str, Any] = r.json()
    assert set(body) == {"error"} and set(body["error"]) == {"code", "message", "request_id"}
    assert body["error"]["code"] == code
    assert r.headers["X-Request-ID"] == body["error"]["request_id"]
    assert "Traceback" not in r.text and 'File "' not in r.text
    err: dict[str, Any] = body["error"]
    return err


# ---- health / authentication boundary ---------------------------------------------------------


def test_health_is_public_and_reports_non_production_stores() -> None:
    c = make_client(make_container())
    r = c.get(f"{API}/health")
    assert r.status_code == 200
    body = r.json()
    check_envelope(body)
    assert body["data"] == {
        "service": "pqp-api",
        "version": "0.1.0",
        "auth_store": "IN_MEMORY_NON_PRODUCTION",
        "event_bus": "IN_PROCESS_NON_PERSISTENT",
    }
    for word in ("database", "postgres", "secret", "password", "token", "url"):
        assert word not in r.text.lower()


@pytest.mark.parametrize("path", READ_GETS + OTHER_GETS)
def test_every_get_requires_a_valid_access_cookie(path: str) -> None:
    c = make_client(make_container())
    check_error(c.get(API + path), 401, "UNAUTHENTICATED")
    c.cookies.set("pqp_access", "forged-token", domain="testserver.local")
    check_error(c.get(API + path), 401, "UNAUTHENTICATED")


@pytest.mark.parametrize(("path", "body"), [*POSTS, ("/auth/logout", {}), ("/auth/refresh", {})])
def test_every_post_requires_auth_and_the_csrf_header(path: str, body: dict[str, Any]) -> None:
    c = make_client(make_container())
    check_error(c.post(API + path, json=body, headers=CSRF), 401, "UNAUTHENTICATED")
    login(c)
    check_error(c.post(API + path, json=body), 403, "FORBIDDEN")  # no X-Requested-With
    check_error(
        c.post(API + path, json=body, headers={"X-Requested-With": "other"}), 403, "FORBIDDEN"
    )


def test_login_needs_the_csrf_header_too() -> None:
    c = make_client(make_container())
    r = c.post(f"{API}/auth/login", json={"username": "alice", "password": "x"})
    check_error(r, 403, "FORBIDDEN")


@pytest.mark.parametrize(("path", "body"), POSTS)
def test_research_run_permission_is_required_for_posts(path: str, body: dict[str, Any]) -> None:
    c = make_client(
        make_container(repositories(), permissions=frozenset({Permission.RESEARCH_READ}))
    )
    login(c)
    check_error(c.post(API + path, json=body, headers=CSRF), 403, "FORBIDDEN")
    assert c.get(f"{API}/market/overview").status_code == 200


def test_no_trading_permission_exists() -> None:
    assert {p.value for p in Permission} == {"research:read", "research:run"}


# ---- empty runtime: INSUFFICIENT_DATA + NO_DATA_SOURCE_CONFIGURED -----------------------------


@pytest.mark.parametrize("path", READ_GETS)
def test_empty_runtime_answers_insufficient_data(empty_client: TestClient, path: str) -> None:
    r = empty_client.get(API + path)
    assert r.status_code == 200, r.text
    body = r.json()
    meta = check_envelope(body, path in PAGED)
    assert meta["status"] == "INSUFFICIENT_DATA" and body["data"] is None
    assert "NO_DATA_SOURCE_CONFIGURED" in meta["flags"]
    assert r.headers["X-Request-ID"] == meta["request_id"]
    if path.endswith("/valuation"):
        assert meta["trust"] == "UNVERIFIED"


@pytest.mark.parametrize(("path", "body"), POSTS[:2])
def test_empty_runtime_posts_compute_nothing(
    empty_client: TestClient, path: str, body: dict[str, Any]
) -> None:
    r = empty_client.post(API + path, json=body, headers=CSRF)
    meta = check_envelope(r.json())
    assert meta["status"] == "INSUFFICIENT_DATA" and r.json()["data"] is None
    assert "NO_DATA_SOURCE_CONFIGURED" in meta["flags"]


# ---- populated synthetic repositories: real engine outputs


@pytest.mark.parametrize("path", READ_GETS)
def test_every_research_get_returns_engine_output(full: TestClient, path: str) -> None:
    r = full.get(API + path)
    assert r.status_code == 200, r.text
    body = r.json()
    meta = check_envelope(body, path in PAGED)
    assert body["data"] is not None
    assert "SYNTHETIC-TEST-DATA" in meta["sources"] or path == "/watchlists"
    assert meta["as_of"] is not None and meta["as_of"].endswith("+00:00")


def test_valuation_meta_is_always_unverified(full: TestClient) -> None:
    body = full.get(f"{API}/instruments/1/valuation").json()
    assert body["meta"]["trust"] == "UNVERIFIED" and body["meta"]["status"] != "OK"
    assert body["data"]["disabled_downstream"] is True
    r = full.get(f"{API}/instruments/1/valuation", params={"allow_unverified_valuation": "true"})
    assert r.json()["meta"]["trust"] == "UNVERIFIED"  # unknown parameters change nothing


def test_bars_pagination_oldest_first(full: TestClient) -> None:
    first = full.get(f"{API}/instruments/1/bars", params={"limit": 5}).json()
    assert len(first["data"]) == 5 and first["page"]["limit"] == 5
    ts = [b["ts"] for b in first["data"]]
    assert ts == sorted(ts) and all(b["is_final"] for b in first["data"])
    nxt = full.get(
        f"{API}/instruments/1/bars", params={"limit": 5, "cursor": first["page"]["next_cursor"]}
    ).json()
    assert nxt["data"][0]["ts"] > ts[-1]
    weekly = full.get(f"{API}/instruments/1/bars", params={"interval": "1w", "limit": 200}).json()
    assert weekly["meta"]["status"] == "INSUFFICIENT_DATA"  # no stored weekly bars
    assert weekly["data"] is None


def test_posts_and_follow_up_gets(full: TestClient) -> None:
    sub = full.post(f"{API}/backtests", json=BT, headers=CSRF).json()
    check_envelope(sub)
    run = full.get(f"{API}/backtests/{sub['data']['run_id']}").json()
    check_envelope(run)
    assert run["data"]["equity"] and set(run["data"]["metrics"]) == {
        "cagr",
        "volatility",
        "sharpe",
        "max_drawdown",
        "win_rate",
        "trades",
    }
    pf = full.post(f"{API}/portfolio/analysis", json=PF, headers=CSRF).json()
    check_envelope(pf)
    assert pf["data"]["optimization"]["method"] == "RISK_PARITY"
    sz = full.post(f"{API}/sizing", json=SIZE, headers=CSRF).json()
    assert isinstance(sz["data"]["shares"], int)
    rep = full.post(
        f"{API}/reports", json={"kind": "research", "subject": "1"}, headers=CSRF
    ).json()
    got = full.get(f"{API}/reports/{rep['data']['id']}").json()
    assert got["data"]["fingerprint"] == rep["data"]["fingerprint"] and got["data"]["content"]
    listed = full.get(f"{API}/reports", params={"limit": 1}).json()
    check_envelope(listed, paged=True)
    assert len(listed["data"]) == 1
    job = full.post(
        f"{API}/jobs/watchlist-analysis", json={"watchlist_id": "pair"}, headers=CSRF
    ).json()
    assert job["data"]["state"] == "SUCCEEDED"
    assert full.get(f"{API}/jobs/{job['data']['id']}").json()["data"]["id"] == job["data"]["id"]
    check_envelope(full.get(f"{API}/jobs").json(), paged=True)


# ---- errors


@pytest.mark.parametrize(
    "path",
    [
        "/instruments/999",
        "/watchlists/missing",
        "/backtests/none",
        "/reports/none",
        "/jobs/none",
        "/no/such/route",
    ],
)
def test_not_found(full: TestClient, path: str) -> None:
    check_error(full.get(API + path), 404, "NOT_FOUND")


@pytest.mark.parametrize(
    "params", [{"limit": 0}, {"limit": 201}, {"limit": "x"}, {"cursor": "y" * 300}]
)
def test_pagination_validation(full: TestClient, params: dict[str, Any]) -> None:
    check_error(full.get(f"{API}/watchlists", params=params), 422, "VALIDATION_ERROR")


def test_invalid_cursor_is_a_validation_error(full: TestClient) -> None:
    check_error(
        full.get(f"{API}/watchlists", params={"cursor": "garbage"}), 400, "VALIDATION_ERROR"
    )


def test_naive_as_of_and_bad_bodies_are_rejected(full: TestClient) -> None:
    check_error(
        full.get(f"{API}/market/overview", params={"as_of": "2026-11-13T22:00:00"}),
        422,
        "VALIDATION_ERROR",
    )
    extra = {**BT, "strategy": {**BT["strategy"], "allow_unverified": True}}
    err = check_error(
        full.post(f"{API}/backtests", json=extra, headers=CSRF), 422, "VALIDATION_ERROR"
    )
    assert "allow_unverified" in err["message"] and "True" not in err["message"]
    nan = '{"cash": NaN, "holdings": []}'
    check_error(
        full.post(
            f"{API}/portfolio/analysis",
            content=nan,
            headers={**CSRF, "Content-Type": "application/json"},
        ),
        422,
        "VALIDATION_ERROR",
    )
    check_error(
        full.post(f"{API}/reports", json={"kind": "trade", "subject": "1"}, headers=CSRF),
        422,
        "VALIDATION_ERROR",
    )
    check_error(
        full.post(f"{API}/reports", json={"kind": "research", "subject": "abc"}, headers=CSRF),
        400,
        "VALIDATION_ERROR",
    )


def _with_market(c: AppContainer, market: MarketOverviewService) -> AppContainer:
    return replace(c, services=replace(c.services, market=market))


class _Boom(MarketOverviewService):
    def __init__(self) -> None:
        pass

    def overview(self, as_of: datetime | None = None) -> ServiceResult[dict[str, Any]]:
        raise RuntimeError("SECRET-DETAIL postgresql://user:pw@host/db")


class _Slow(MarketOverviewService):
    def __init__(self) -> None:
        pass

    def overview(self, as_of: datetime | None = None) -> ServiceResult[dict[str, Any]]:
        time.sleep(0.5)
        raise RuntimeError("late failure after the timeout (must not reach the client)")


def test_unexpected_error_is_a_stack_free_500(caplog: pytest.LogCaptureFixture) -> None:
    c = make_client(_with_market(make_container(), _Boom()))
    login(c)
    r = c.get(f"{API}/market/overview")
    err = check_error(r, 500, "INTERNAL_ERROR")
    assert "SECRET-DETAIL" not in r.text and "postgresql" not in r.text
    assert err["message"] == "internal error"


def test_request_timeout_returns_504(caplog: pytest.LogCaptureFixture) -> None:
    cfg = ApiConfig(app_env="test", request_timeout_seconds=0.05)
    with make_client(_with_market(make_container(config=cfg), _Slow())) as c:
        login(c)
        started = time.monotonic()
        r = c.get(f"{API}/market/overview")
        assert time.monotonic() - started < 0.45  # answered without waiting for the handler
        check_error(r, 504, "TIMEOUT")
        assert "late failure" not in r.text
        time.sleep(0.7)  # let the abandoned handler finish inside the client's event loop
    assert any("timed-out request finished with RuntimeError" in m for m in caplog.messages)


def test_prod_refuses_the_in_memory_auth_store() -> None:
    c = make_container(config=ApiConfig(app_env="prod"))
    with pytest.raises(ConfigurationError, match="in-memory auth store"):
        create_app(c)


def test_responses_never_contain_tokens(full: TestClient) -> None:
    access = full.cookies.get("pqp_access")
    assert access
    for path in READ_GETS:
        assert access not in full.get(API + path).text
    me = full.get(f"{API}/auth/me")
    assert access not in me.text and json.loads(me.text)["data"]["user"]["username"] == "alice"
