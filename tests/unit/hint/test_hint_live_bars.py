"""hint-live-bars-v1: the hint's intraday momentum through the broker chain. TEST DATA only;
no network (the backend is a fake)."""

from __future__ import annotations

import asyncio
import math
from datetime import UTC, datetime, timedelta
from typing import Any

from pqp.api.config import ApiConfig
from pqp.api.container import build_container
from pqp.auth.models import Permission
from pqp.auth.service import create_user
from pqp.core.enums import Interval, PriceAdjustment
from pqp.services.broker_data import BrokerDataService
from pqp.services.hints import live_series
from tests.unit.phase9.conftest import PASSWORD, Clock, login, make_auth, make_client
from tests.unit.phase9.synthetic import DECISION_TIME, repositories

STEP = {"5m": 5, "15m": 15, "1h": 60}


def rows(interval: str, days: int) -> list[dict[str, Any]]:
    """Regular-session bars (14:30-21:00 UTC) of the last `days` weekdays before 13 Nov 2026."""
    out: list[dict[str, Any]] = []
    day = datetime(2026, 11, 13, tzinfo=UTC)
    sessions: list[datetime] = []
    while len(sessions) < days:
        if day.weekday() < 5:
            sessions.append(day)
        day -= timedelta(days=1)
    k = 0
    for d in reversed(sessions):
        t = d.replace(hour=14, minute=30)
        while t < d.replace(hour=21):
            px = 100 + 5 * math.sin(k / 9) + 0.05 * k
            out.append({"t": t.isoformat(), "o": px, "h": px + 0.4, "l": px - 0.4,
                        "c": px + 0.1, "v": 1000.0})  # fmt: skip
            t += timedelta(minutes=STEP[interval])
            k += 1
    return out


class Backend:
    """longbridge answers bars (no quote permission); ibkr answers a DELAYED quote."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def sources(self, section: str, kind: str) -> tuple[str, ...]:
        return ("longbridge", "ibkr", "yahoo")

    async def quote(self, source: str, symbol: str, kind: str) -> Any:
        if source == "longbridge":
            raise PermissionError("no quote permission")
        return {"last": 101.0, "feed": "DELAYED"}

    async def bars(self, source: str, symbol: str, kind: str, interval: str, days: int) -> Any:
        return []

    async def bar_series(self, source: str, symbol: str, kind: str, interval: str,
                         days: int) -> Any:  # fmt: skip
        self.calls.append((interval, source))
        if source != "longbridge":
            return {"rows": [], "basis": "NONE"}
        return {"rows": rows(interval, days), "basis": "SPLIT"}

    async def option_expiries(self, source: str, symbol: str) -> list[str]:
        return []


def client(backend: Any) -> Any:
    clk = Clock(DECISION_TIME)
    auth = make_auth(clk)
    create_user(auth, "alice", PASSWORD, frozenset(Permission))
    c = make_client(build_container(ApiConfig(app_env="test"), repositories(), auth, clk,
                                    broker_backend=backend))  # fmt: skip
    login(c)
    return c


def test_live_series_keeps_complete_bars_and_names_source_and_feed() -> None:
    got = {
        "5m": {"source": "longbridge", "data": {"rows": [
            {"t": "2026-11-13T14:30:00+00:00", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 9},
            {"t": "2026-11-13T14:35:00+00:00", "o": None, "h": 2, "l": 1, "c": 1.2, "v": 1},
            {"t": "2026-11-13T14:40:00+00:00", "o": 1.5, "h": 2, "l": 1, "c": 1.8, "v": None},
        ], "basis": "SPLIT"}},
        "15m": {"source": None, "data": None},
        "1h": {"source": "ibkr", "data": {"rows": [], "basis": "NONE"}},
        "feed": "DELAYED",
    }  # fmt: skip
    series, flags = live_series(7, got)
    assert set(series) == {Interval.M5}  # 15m nobody answered; 1h empty
    s = series[Interval.M5]
    assert len(s.bars) == 2 and s.basis is PriceAdjustment.SPLIT and s.trust == "UNVERIFIED"
    assert s.source.startswith("longbridge (delayed")
    assert flags == ["MOMENTUM_LIVE_BARS:5m=longbridge", "DELAYED_QUOTES"]


def test_unknown_feed_is_never_called_real_time() -> None:
    got = {"5m": {"source": "yahoo", "data": {"rows": rows("5m", 1), "basis": "?"}}}
    series, flags = live_series(1, got)
    assert series[Interval.M5].basis is PriceAdjustment.NONE
    assert "FEED_TYPE_UNKNOWN" in flags


def test_hint_momentum_uses_the_broker_chain() -> None:
    backend = Backend()
    body = client(backend).get("/api/v1/hints/1").json()
    flags = body["meta"]["flags"]
    assert "MOMENTUM_LIVE_BARS:5m=longbridge,15m=longbridge,1h=longbridge" in flags
    assert "DELAYED_QUOTES" in flags
    assert {iv for iv, _ in backend.calls} == {"5m", "15m", "1h"}
    m = next(c for c in body["data"]["components"] if c["name"] == "M")
    assert "longbridge" in m["source"]
    assert not any(f.startswith("MOMENTUM:5m") for f in flags)


def test_a_past_as_of_never_uses_live_bars() -> None:
    backend = Backend()
    clk = Clock(DECISION_TIME)
    c = build_container(ApiConfig(app_env="test"), repositories(), make_auth(clk), clk,
                        broker_backend=backend)  # fmt: skip
    r = asyncio.run(c.services.hints.hint("1", DECISION_TIME - timedelta(days=1)))
    assert not any(f.startswith("MOMENTUM_LIVE_BARS") for f in r.flags)
    assert backend.calls == []


def test_without_bar_series_the_hint_is_unchanged() -> None:
    assert asyncio.run(BrokerDataService(Clock(DECISION_TIME)).hint_series("NVDA")) == {}
