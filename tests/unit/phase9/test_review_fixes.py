"""Regression tests for the independent Phase 9 review (P1-1..P1-4, P2-1..P2-13). Each test
fails on the pre-fix code. SYNTHETIC-TEST-DATA only."""

from __future__ import annotations

import dataclasses
import logging
import threading
import time
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from pqp.api.config import ApiConfig
from pqp.api.container import AppContainer
from pqp.auth.models import Permission
from pqp.auth.ratelimit import SWEEP_EVERY, SlidingWindowRateLimiter, canonical_username
from pqp.auth.service import AuthError, create_user
from pqp.calendar import get_calendar
from pqp.core.enums import Interval
from pqp.portfolio.report import build_portfolio_report
from pqp.services.backtests import BacktestRequest, BacktestService
from pqp.services.bars import period_close, visible_bars
from pqp.services.container import Repositories, build_services
from pqp.services.repositories import (
    BarSeries,
    InMemoryMarketSetupRepository,
    InMemoryPriceBarRepository,
    StoredBar,
)
from pqp.services.result import ServiceResult
from tests.unit.phase9.conftest import (
    CSRF,
    PASSWORD,
    Clock,
    login,
    make_auth,
    make_client,
    make_container,
)
from tests.unit.phase9.synthetic import DECISION_TIME, LABEL, repositories

API = "/api/v1"
CAL = get_calendar("NYSE")
MONDAY = date(2026, 11, 16)
MID_SESSION = datetime(2026, 11, 16, 17, 0, tzinfo=UTC)  # 12:00 ET, the session is running


def _with_series(repos: Repositories, series: BarSeries) -> Repositories:
    rest = [
        s
        for k, s in repos.prices._by_key.items()  # type: ignore[attr-defined]
        if k != (series.instrument_id, series.interval)
    ]
    return dataclasses.replace(repos, prices=InMemoryPriceBarRepository([*rest, series]))


def _partial_bar_repos() -> Repositories:
    """Monday's session in progress: a live feed stored the partial daily bar (close 55.0)."""
    repos = repositories()
    s = repos.prices.get_series(1, Interval.D1)
    assert s is not None
    session = CAL.session(MONDAY)
    assert session is not None
    partial = StoredBar(session.regular_open, 100, 101, 54, 55.0, 1000)
    return _with_series(repos, dataclasses.replace(s, bars=(*s.bars, partial)))


def _unverified_market() -> Repositories:
    repos = repositories()
    setup = repos.market.get()
    assert setup is not None
    ids = {*setup.indices.values(), *setup.sectors.values(), *setup.members, *setup.leaders}
    if setup.vix is not None:
        ids.add(setup.vix)
    series = [
        dataclasses.replace(s, trust="UNVERIFIED") if k[0] in ids else s
        for k, s in repos.prices._by_key.items()  # type: ignore[attr-defined]
    ]
    return dataclasses.replace(repos, prices=InMemoryPriceBarRepository(series))


def client(repos: Repositories | None = None, **kw: Any) -> TestClient:
    c = make_client(make_container(repos or repositories(), **kw))
    login(c)
    return c


# ---- P1-1: a future as_of never makes a running bar final ----------------------------------------


def test_p1_1_future_as_of_is_rejected_everywhere() -> None:
    c = client(_partial_bar_repos(), clock=Clock(MID_SESSION))
    future = {"as_of": "2026-11-17T00:00:00+00:00"}
    for path in (
        "/instruments/1",
        "/instruments/1/intelligence",
        "/instruments/1/valuation",
        "/market/overview",
        "/watchlists/core",
        "/intelligence/feed",
        "/portfolio",
        "/portfolio/risk",
    ):
        r = c.get(API + path, params=future)
        assert r.status_code == 400, (path, r.text)
        assert r.json()["error"]["code"] == "VALIDATION_ERROR"
    body = {"as_of": future["as_of"], "cash": 1, "holdings": []}
    assert c.post(f"{API}/portfolio/analysis", json=body, headers=CSRF).status_code == 400
    bt = {
        "strategy": {"strategy_id": "s", "rules": [{"signal": "m", "op": ">", "threshold": 0}]},
        "start": "2026-01-02",
        "end": "2026-12-31",
    }
    assert c.post(f"{API}/backtests", json=bt, headers=CSRF).status_code == 400


def test_p1_1_running_session_bar_is_never_the_last_close() -> None:
    c = client(_partial_bar_repos(), clock=Clock(MID_SESSION))
    now = c.get(f"{API}/instruments/1").json()
    assert now["data"]["last"] != 55.0  # the previous (final) close
    pf = c.get(f"{API}/portfolio").json()
    assert all(p["price"] != 55.0 for p in pf["data"]["positions"])
    # the service layer also caps finality at min(as_of, now)
    s = build_services(_partial_bar_repos(), auth_store="T", clock=lambda: MID_SESSION)
    data = s.instruments._data
    inst = data.instrument(1)
    assert inst is not None
    last = data.last_close(inst, datetime(2030, 1, 1, tzinfo=UTC))
    assert last is not None and last.close != 55.0


# ---- P1-2: news is point in time  ----------------------------------------------------------------


def test_p1_2_news_published_later_is_invisible() -> None:
    c = client()
    early = (DECISION_TIME - timedelta(days=5)).isoformat()
    j = c.get(f"{API}/instruments/1/intelligence", params={"as_of": early}).json()
    assert j["data"]["news"] == []
    assert not any(
        "bearish" in e.lower() or "lawsuit" in e.lower()
        for e in j["data"]["stock_risk"]["evidence"]
    )
    between = (DECISION_TIME - timedelta(days=1) + timedelta(hours=1)).isoformat()
    j = c.get(f"{API}/instruments/1/intelligence", params={"as_of": between}).json()
    assert [n["title"] for n in j["data"]["news"]] == [
        "ZZS1 Corp reports record revenue, raises guidance"
    ]
    j = c.get(f"{API}/instruments/1/intelligence").json()
    assert len(j["data"]["news"]) == 2


# ---- P1-3: market / benchmark trust and quality reach the instrument  ----------------------------


@pytest.mark.parametrize(
    "path",
    ["/instruments/2", "/instruments/2/intelligence", "/watchlists/core", "/intelligence/feed"],
)
def test_p1_3_unverified_market_context_lowers_instrument_trust(path: str) -> None:
    j = client(_unverified_market()).get(API + path).json()
    assert j["meta"]["trust"] == "UNVERIFIED" and j["meta"]["status"] != "OK"


def test_p1_3_missing_benchmark_is_flagged_and_partial() -> None:
    no_market = dataclasses.replace(repositories(), market=InMemoryMarketSetupRepository(None))
    c = client(no_market)
    for path in ("/instruments/2", "/instruments/2/intelligence"):
        j = c.get(API + path).json()
        assert "BENCHMARK_UNAVAILABLE" in j["meta"]["flags"] and j["meta"]["status"] != "OK"


# ---- P1-4: report / job envelopes never improve their content  -----------------------------------


def test_p1_4_valuation_report_envelope_is_unverified() -> None:
    c = client()
    r = c.post(f"{API}/reports", json={"kind": "valuation", "subject": "1"}, headers=CSRF).json()
    assert r["meta"]["trust"] == "UNVERIFIED" and r["meta"]["status"] != "OK"
    assert "VALUATION_IN_DECISIONS_DISABLED" in r["meta"]["flags"]
    assert r["data"]["trust"] == "UNVERIFIED" and r["data"]["status"] == r["meta"]["status"]
    g = c.get(f"{API}/reports/{r['data']['id']}").json()
    assert g["meta"]["trust"] == "UNVERIFIED" and g["meta"]["status"] == r["meta"]["status"]
    lst = c.get(f"{API}/reports").json()
    assert lst["meta"]["trust"] == "UNVERIFIED" and lst["meta"]["status"] != "OK"


def test_p1_4_job_envelope_carries_the_report_status() -> None:
    c = client()
    j = c.post(f"{API}/jobs/watchlist-analysis", json={"watchlist_id": "core"}, headers=CSRF).json()
    rep = c.get(f"{API}/reports/{j['data']['report_id']}").json()
    assert j["meta"]["status"] == rep["meta"]["status"] != "OK"
    assert j["meta"]["trust"] == rep["meta"]["trust"]
    failed = c.post(
        f"{API}/jobs/watchlist-analysis", json={"watchlist_id": "nope"}, headers=CSRF
    ).json()
    assert (
        failed["meta"]["status"] == "INSUFFICIENT_DATA" and "JOB_FAILED" in failed["meta"]["flags"]
    )


# ---- P2-1 / P2-2: rate limiting  -----------------------------------------------------------------


def test_p2_1_rotating_clients_cannot_bypass_the_per_user_cap() -> None:
    clock = Clock(DECISION_TIME)
    auth = make_auth(clock, max_failures=3)  # per user: 3 x 3 = 9 across all clients
    create_user(auth, "alice", PASSWORD, frozenset(Permission))
    for i in range(9):
        with pytest.raises(AuthError) as e:
            auth.login("alice", "wrong", f"10.0.0.{i}")
        assert e.value.code == "INVALID_CREDENTIALS"
    with pytest.raises(AuthError) as e:
        auth.login("alice", PASSWORD, "10.9.9.9")  # fresh client, right password
    assert e.value.code == "RATE_LIMITED"
    for variant in (
        "ALICE",
        " alice ",
        "alice" + chr(0x200B),
        "".join(chr(0xFEE0 + ord(ch)) for ch in "alice"),
    ):
        assert canonical_username(variant) == "alice"
        with pytest.raises(AuthError) as e:
            auth.login(variant, PASSWORD, "10.9.9.9")
        assert e.value.code == "RATE_LIMITED"


def test_p2_2_attempts_are_atomic_and_memory_is_bounded() -> None:
    lim = SlidingWindowRateLimiter(5, timedelta(minutes=1), max_per_user=100)
    results: list[bool] = []
    barrier = threading.Barrier(40)

    def attempt() -> None:
        barrier.wait()
        results.append(lim.try_attempt("u", "c", DECISION_TIME))

    threads = [threading.Thread(target=attempt) for _ in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(True) == 5
    for i in range(SWEEP_EVERY * 2):  # many distinct keys, then the window passes
        lim.try_attempt(f"user{i}", "c", DECISION_TIME)
    later = DECISION_TIME + timedelta(minutes=5)
    for _ in range(SWEEP_EVERY):
        lim.try_attempt("x", "c", later)
    assert lim.tracked_keys() <= 2  # expired keys evicted


# ---- P2-3 / P2-4: WebSocket session re-check and Origin  -----------------------------------------


def _ws_client(**cfg: Any) -> tuple[TestClient, str]:
    c = make_client(make_container(config=ApiConfig(app_env="test", **cfg)))
    login(c)
    token = c.cookies.get("pqp_access")
    assert token
    return c, token


def test_p2_3_no_event_is_delivered_after_logout() -> None:
    c, token = _ws_client(ws_heartbeat_seconds=300)
    pub = c.app.state.container.services.events  # type: ignore[attr-defined]
    with c.websocket_connect(f"{API}/ws", headers={"cookie": f"pqp_access={token}"}) as ws:
        ws.send_json({"op": "subscribe", "topics": ["risk_alerts"]})
        assert ws.receive_json()["type"] == "subscribed"
        assert c.post(f"{API}/auth/logout", headers=CSRF).status_code == 200
        pub.publish("risk_alerts", {"label": LABEL})
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
        assert e.value.code == 4401


def test_p2_4_websocket_origin_check() -> None:
    c, token = _ws_client()
    cookie = {"cookie": f"pqp_access={token}"}
    with (
        pytest.raises(WebSocketDisconnect) as e,
        c.websocket_connect(
            f"{API}/ws", headers={**cookie, "origin": "https://evil.example"}
        ) as ws,
    ):
        ws.receive_json()
    assert e.value.code == 4403
    with c.websocket_connect(f"{API}/ws", headers={**cookie, "origin": "https://testserver"}) as ws:
        ws.send_json({"op": "ping"})
        assert ws.receive_json() == {"type": "pong"}
    c2, t2 = _ws_client(ws_allowed_origins=("https://app.example",))
    hdr = {"cookie": f"pqp_access={t2}"}
    with c2.websocket_connect(f"{API}/ws", headers={**hdr, "origin": "https://app.example"}) as ws:
        ws.send_json({"op": "ping"})
        assert ws.receive_json() == {"type": "pong"}
    with (
        pytest.raises(WebSocketDisconnect) as e,
        c2.websocket_connect(f"{API}/ws", headers={**hdr, "origin": "https://testserver"}) as ws,
    ):
        ws.receive_json()
    assert e.value.code == 4403


# ---- P2-5: unicode digits  -----------------------------------------------------------------------


def test_p2_5_unicode_digits_are_400_not_500() -> None:
    import base64

    c = make_client(make_container(repositories()), raise_server_exceptions=False)
    login(c)
    cur = base64.urlsafe_b64encode("pqp1:²".encode()).decode().rstrip("=")
    r = c.get(f"{API}/watchlists", params={"cursor": cur})
    assert r.status_code == 400 and r.json()["error"]["code"] == "VALIDATION_ERROR"
    for subject in (chr(0xB2), chr(0x661)):  # superscript two, Arabic-Indic one
        r = c.post(f"{API}/reports", json={"kind": "valuation", "subject": subject}, headers=CSRF)
        assert r.status_code == 400 and r.json()["error"]["code"] == "VALIDATION_ERROR"


# ---- P2-6: bars off the calendar grid are never final  -------------------------------------------


def test_p2_6_misaligned_bars_fail_closed() -> None:
    midnight = datetime(2026, 11, 16, 0, 0, tzinfo=UTC)  # not the regular open
    assert period_close(Interval.D1, midnight, CAL) is None
    series = BarSeries(1, Interval.D1, (StoredBar(midnight, 1, 1, 1, 1, 1),), LABEL)
    pit = visible_bars(series, datetime(2026, 11, 16, 15, 0, tzinfo=UTC), CAL)
    assert len(pit) == 1 and not pit[0].is_final and pit[0].known_at >= pit[0].bar.ts
    tuesday = CAL.session(date(2026, 11, 17))
    assert tuesday is not None
    assert period_close(Interval.W1, tuesday.regular_open, CAL) is None  # week starts Monday
    open_ = tuesday.regular_open
    assert period_close(Interval.M5, open_ + timedelta(minutes=2), CAL) is None  # off grid
    assert period_close(Interval.M5, open_, CAL) == open_ + timedelta(minutes=5)
    assert period_close(Interval.D1, open_, CAL) == tuesday.regular_close


# ---- P2-7 / P2-8 / P2-9: served surface, body size, run concurrency  -----------------------------


def test_p2_7_docs_and_schema_are_not_served() -> None:
    anon = make_client(make_container())
    for path in ("/openapi.json", "/docs", "/redoc"):
        assert anon.get(API + path).status_code == 404
        assert anon.get(path).status_code == 404


def test_p2_8_request_body_is_capped() -> None:
    anon = make_client(make_container())
    big = b'{"username":"a","password":"' + b"x" * (2 * 1024 * 1024) + b'"}'
    r = anon.post(
        f"{API}/auth/login", content=big, headers={**CSRF, "content-type": "application/json"}
    )
    assert r.status_code == 413 and r.json()["error"]["code"] == "VALIDATION_ERROR"

    def chunks() -> Iterator[bytes]:  # streamed, no Content-Length
        yield b'{"username":"a","password":"'
        for _ in range(40):
            yield b"x" * 65536
        yield b'"}'

    r = anon.post(
        f"{API}/auth/login", content=chunks(), headers={**CSRF, "content-type": "application/json"}
    )
    assert r.status_code == 413
    ok = anon.post(
        f"{API}/auth/login", json={"username": "alice", "password": PASSWORD}, headers=CSRF
    )
    assert ok.status_code == 200


class _SlowBacktests(BacktestService):
    def __init__(self) -> None:
        pass

    def submit(self, req: BacktestRequest, owner_id: str) -> ServiceResult[dict[str, Any]]:
        time.sleep(0.5)
        raise RuntimeError("late")


def test_p2_9_run_endpoints_are_concurrency_limited(caplog: pytest.LogCaptureFixture) -> None:
    cfg = ApiConfig(app_env="test", request_timeout_seconds=0.05, run_concurrency=1)
    base = make_container(config=cfg)
    cont = AppContainer(
        base.config, dataclasses.replace(base.services, backtests=_SlowBacktests()), base.auth
    )
    bt = {
        "strategy": {"strategy_id": "s", "rules": [{"signal": "m", "op": ">", "threshold": 0}]},
        "start": "2024-01-02",
        "end": "2024-03-01",
    }
    with make_client(cont) as c:
        login(c)
        assert c.post(f"{API}/backtests", json=bt, headers=CSRF).status_code == 504
        busy = c.post(f"{API}/backtests", json=bt, headers=CSRF)
        assert busy.status_code == 429 and busy.json()["error"]["code"] == "RATE_LIMITED"
        assert c.get(f"{API}/auth/me").status_code == 200  # reads are not affected
        time.sleep(0.7)  # the abandoned handler finishes and frees its slot
        assert c.post(f"{API}/backtests", json=bt, headers=CSRF).status_code == 504


# ---- P2-10 / P2-11 / P2-13  ----------------------------------------------------------------------


def test_p2_10_disabled_user_still_runs_the_password_hash() -> None:
    auth = make_auth(Clock(DECISION_TIME))
    user = create_user(auth, "dora", PASSWORD, frozenset(Permission))
    auth.users._by_id[user.id] = dataclasses.replace(user, disabled=True)  # type: ignore[attr-defined]
    calls: list[str] = []
    real = auth.passwords.verify

    def counting(stored: str, password: str) -> bool:
        calls.append("verify")
        return real(stored, password)

    auth.passwords.verify = counting  # type: ignore[method-assign]
    with pytest.raises(AuthError):
        auth.login("dora", PASSWORD, "c")
    assert calls == ["verify"]


def test_p2_11_usernames_are_logged_escaped(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    auth = make_auth(Clock(DECISION_TIME))
    with pytest.raises(AuthError):
        auth.login("evil\r\nINFO login ok user=admin", "x", "c")
    msgs = [r.getMessage() for r in caplog.records if "login failed" in r.getMessage()]
    assert msgs and all("\n" not in m and "\r" not in m for m in msgs)


def test_p2_13_missing_optimiser_weight_stays_none(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(*a: Any, **k: Any) -> Any:
        r = build_portfolio_report(*a, **k)
        assert r.target_weights is not None
        ids = list(r.target_weights.weights)
        tw = dataclasses.replace(
            r.target_weights, weights={ids[0]: float("nan"), **{i: 0.5 for i in ids[1:]}}
        )
        return dataclasses.replace(r, target_weights=tw)

    monkeypatch.setattr("pqp.services.portfolio.build_portfolio_report", fake)
    c = client()
    body = {
        "cash": 1000,
        "holdings": [
            {"instrument_id": 1, "symbol": "ZZS1", "quantity": 5},
            {"instrument_id": 3, "symbol": "ZZS3", "quantity": 5},
        ],
        "optimization": "EQUAL_WEIGHT",
    }
    j = c.post(f"{API}/portfolio/analysis", json=body, headers=CSRF).json()
    assert j["data"]["optimization"]["weights"]["ZZS1"] is None


def test_p1_4_non_valuation_report_inherits_unverified_sections() -> None:
    """A research report built on UNVERIFIED market data is UNVERIFIED (not only valuation)."""
    c = client(_unverified_market())
    r = c.post(f"{API}/reports", json={"kind": "research", "subject": "2"}, headers=CSRF).json()
    assert r["meta"]["trust"] == "UNVERIFIED" and r["data"]["trust"] == "UNVERIFIED"
    assert r["meta"]["status"] != "OK"


def test_p1_4_valuation_report_is_unverified_even_if_a_section_claims_verified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defence in depth: the report itself forces Phase 6 output to UNVERIFIED."""
    from pqp.services.result import ContractStatus, Trust
    from pqp.services.valuation import ValuationService

    def claims_verified(
        self: object, instrument_id: int, as_of: object = None
    ) -> ServiceResult[Any]:
        return ServiceResult(ContractStatus.OK, {"fair_value": 1.0}, Trust.VERIFIED)

    monkeypatch.setattr(ValuationService, "valuation", claims_verified)
    c = client()
    r = c.post(f"{API}/reports", json={"kind": "valuation", "subject": "1"}, headers=CSRF).json()
    assert r["meta"]["trust"] == "UNVERIFIED" and r["meta"]["status"] != "OK"
    assert "VALUATION_IN_DECISIONS_DISABLED" in r["meta"]["flags"]
