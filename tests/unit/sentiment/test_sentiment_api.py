"""GET /api/v1/market/sentiment and the runtime archive reader. TEST DATA from the hand-made
series of test_indicators; the sources object is a fake; no network."""

from __future__ import annotations

import socket
from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pqp.api.config import ApiConfig
from pqp.api.container import build_container
from pqp.auth.models import Permission
from pqp.auth.service import create_user
from pqp.runtime.sentiment_sources import read_archive
from tests.unit.phase9.conftest import PASSWORD, Clock, login, make_auth, make_client
from tests.unit.phase9.synthetic import repositories
from tests.unit.sentiment.test_indicators import mood, vix_indices

NOW = datetime(2026, 12, 18, 22, 0, tzinfo=UTC)
URL = "/api/v1/market/sentiment"


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"sentiment API test attempted a network connection: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    yield


class FakeSources:
    def __init__(self, *, fail: tuple[str, ...] = (), quote: bool = True) -> None:
        self.data = mood(1.0)
        self.fail, self.quote = fail, quote
        self.calls: dict[str, int] = {}

    def _hit(self, key: str) -> None:
        self.calls[key] = self.calls.get(key, 0) + 1
        if key in self.fail:
            raise ConnectionError(key)

    async def closes(self, symbol: str) -> tuple[Mapping[date, float], str]:
        key = {"^GSPC": "gspc", "SPY": "spy", "IEF": "ief", "RSP": "rsp"}[symbol]
        self._hit(key)
        return dict(self.data[key]), f"fake {symbol} (TEST DATA)"

    async def vix_quote(self) -> dict[str, Any] | None:
        self._hit("vix_quote")
        if not self.quote:
            return None
        last = vix_indices()["VIX"][-1][1]
        return {"last": 14.1, "prev_close": last, "source": "fake ^VIX (TEST DATA)"}

    async def cboe_indices(self) -> tuple[dict[str, list[tuple[date, float]]], str]:
        self._hit("cboe_indices")
        idx = vix_indices()
        idx["VIX"] = self.data["vix"][-300:]
        return idx, "fake cboe (TEST DATA)"

    async def put_call(self) -> tuple[list[tuple[date, float]], str]:
        self._hit("equity_pc")
        return list(self.data["equity_pc"]), "fake put/call (TEST DATA)"

    async def fred(self, series_id: str) -> tuple[list[tuple[date, float]], str]:
        key = {"BAMLH0A0HYM2": "hy_oas", "BAMLC0A0CM": "ig_oas"}[series_id]
        self._hit(key)
        return list(self.data[key]), f"fake {series_id} (TEST DATA)"


def client(sources: Any = None, clk: Clock | None = None) -> Any:
    clk = clk or Clock(NOW)
    auth = make_auth(clk)
    create_user(auth, "alice", PASSWORD, frozenset(Permission))
    c = make_client(build_container(ApiConfig(app_env="test"), repositories(), auth, clk,
                                    sentiment_sources=sources))  # fmt: skip
    login(c)
    return c


def test_needs_login() -> None:
    clk = Clock(NOW)
    c = make_client(build_container(ApiConfig(app_env="test"), repositories(), make_auth(clk),
                                    clk))  # fmt: skip
    assert c.get(URL).status_code == 401


def test_without_sources_it_says_not_configured() -> None:
    body = client().get(URL).json()
    assert body["data"] is None
    assert "MARKET_SENTIMENT_DATA_NOT_CONFIGURED" in body["meta"]["flags"]


def test_full_answer() -> None:
    body = client(FakeSources()).get(URL).json()
    data, meta = body["data"], body["meta"]
    assert meta["status"] == "PARTIAL" and meta["trust"] == "UNVERIFIED"
    assert {"UNOFFICIAL_MARKET_DATA", "BREADTH_IS_PROXY"} <= set(meta["flags"])
    assert data["vix"]["value"] == 14.1 and data["vix"]["level"] == "LOW"
    fg = data["fear_greed"]
    assert fg["status"] == "OK" and fg["components_used"] == 6 and fg["band"] == "EXTREME_GREED"
    assert data["unavailable"] == []
    assert any("TEST DATA" in s for s in meta["sources"])


def test_failed_inputs_are_named_not_filled() -> None:
    body = client(FakeSources(fail=("hy_oas", "equity_pc"), quote=False)).get(URL).json()
    data, meta = body["data"], body["meta"]
    assert data["unavailable"] == ["equity_pc", "hy_oas", "vix_quote"]
    assert "SOME_INPUTS_UNAVAILABLE" in meta["flags"]
    by = {c["key"]: c["status"] for c in data["fear_greed"]["components"]}
    assert by["put_call"] == "NO_DATA" and by["junk_bond"] == "NO_DATA"
    assert data["fear_greed"]["components_used"] == 4
    assert data["vix"]["value_source"] == "official_close"


def test_cache_ttls() -> None:
    clk = Clock(NOW)
    src = FakeSources()
    c = client(src, clk)
    c.get(URL)
    c.get(URL)
    assert src.calls["gspc"] == 1 and src.calls["vix_quote"] == 1
    clk.at = NOW + timedelta(minutes=2)
    c.get(URL)
    assert src.calls["vix_quote"] == 2 and src.calls["gspc"] == 1


def test_read_archive(tmp_path: Path) -> None:
    p = tmp_path / "pc.csv"
    p.write_text("date,section,call_volume,put_volume,put_call,call_oi,put_oi\n"
                 "2026-12-17,EQUITY OPTIONS,100,60,0.6000,1,1\n"
                 "2026-12-17,INDEX OPTIONS,100,150,1.5000,1,1\n"
                 "2026-12-16,EQUITY OPTIONS,100,55,0.5500,1,1\n"
                 "2026-12-18,EQUITY OPTIONS,100,,bad,1,1\n")  # fmt: skip
    assert read_archive(p) == [(date(2026, 12, 16), 0.55), (date(2026, 12, 17), 0.6)]
    assert read_archive(tmp_path / "missing.csv") == []
