"""One-page stock view: EdgeService (cache, shared in-flight fetch, per-section failure) and
GET /api/v1/stock-page/{symbol}. Loaders are hand-made fakes; no network."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pqp.api.config import ApiConfig
from pqp.api.container import build_container
from pqp.auth.models import Permission
from pqp.auth.service import create_user
from pqp.services.edge import CACHE_TTL, EdgeService, read_iv_history
from pqp.services.errors import InvalidRequestError
from pqp.services.result import ContractStatus
from tests.unit.phase9.conftest import PASSWORD, Clock, login, make_auth, make_client
from tests.unit.phase9.synthetic import DECISION_TIME, repositories

T0 = datetime(2026, 12, 20, 15, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"stock page test attempted a network connection: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    yield


class Fakes:
    def __init__(self, fail: set[str] | None = None, delay: float = 0.0) -> None:
        self.calls: list[tuple[str, str, int]] = []
        self.fail = fail or set()
        self.delay = delay

    def loader(self, name: str) -> Any:
        async def load(symbol: str, history: list[float]) -> Any:
            self.calls.append((name, symbol, len(history)))
            if self.delay:
                await asyncio.sleep(self.delay)
            if name in self.fail:
                raise RuntimeError(f"{name} down")
            return {"section": name, "symbol": symbol}

        return load

    def loaders(self) -> dict[str, Any]:
        return {n: self.loader(n) for n in ("options_edge", "short", "news")}


def service(fakes: Fakes, now: list[datetime], archive: Path | None = None) -> EdgeService:
    return EdgeService(lambda: now[0], fakes.loaders(), archive=archive, find_archive=False)


def test_ticker_validation_and_adhoc_prefix() -> None:
    assert EdgeService.normalize(" brk.b ") == "BRK.B"
    assert EdgeService.normalize("adhoc:aapl") == "AAPL"
    for bad in ("", "1ABC", "AAPL;rm", "TOOLONGTICKER"):
        with pytest.raises(InvalidRequestError):
            EdgeService.normalize(bad)


def test_page_is_cached_for_ten_minutes_then_refetched() -> None:
    f, now = Fakes(), [T0]
    svc = service(f, now)

    async def scenario() -> None:
        first = await svc.page("nvda")
        assert first.value is not None and first.value["cached"] is False
        assert first.value["options_edge"] == {"section": "options_edge", "symbol": "NVDA"}
        now[0] = T0 + CACHE_TTL - timedelta(seconds=1)
        second = await svc.page("NVDA")
        assert second.value is not None and second.value["cached"] is True
        assert len(f.calls) == 3
        now[0] = T0 + CACHE_TTL
        await svc.page("NVDA")
        assert len(f.calls) == 6
        await svc.page("NVDA", refresh=True)
        assert len(f.calls) == 9

    asyncio.run(scenario())


def test_concurrent_requests_share_one_fetch() -> None:
    f, now = Fakes(delay=0.05), [T0]
    svc = service(f, now)

    async def scenario() -> None:
        a, b = await asyncio.gather(svc.page("AAPL"), svc.page("aapl"))
        assert a.value is not None and b.value is not None
        assert a.value["symbol"] == b.value["symbol"] == "AAPL"

    asyncio.run(scenario())
    assert len(f.calls) == 3


def test_failed_section_is_reported_others_still_shown() -> None:
    f, now = Fakes(fail={"short"}), [T0]
    res = asyncio.run(service(f, now).page("NVDA"))
    v = res.value
    assert v is not None
    assert v["short"] == {"error": "RuntimeError: short down"}
    assert v["news"]["section"] == "news"
    assert res.status is ContractStatus.PARTIAL
    assert "SECTION_FAILED_SHORT" in res.flags and "UNVERIFIED_SIGNAL" in res.flags
    assert res.errors == ("short: RuntimeError: short down",)
    every = asyncio.run(service(Fakes(fail={"options_edge", "short", "news"}), now).page("X"))
    assert every.status is ContractStatus.INSUFFICIENT_DATA


def test_iv_history_read_from_archive(tmp_path: Path) -> None:
    (tmp_path / "iv_daily.csv").write_text(
        "session_date,symbol,iv30\n2026-12-17,NVDA,0.5\n2026-12-18,NVDA,0.6\n"
        "2026-12-18,AAPL,0.2\n2026-12-19,NVDA,\n"
    )
    assert read_iv_history(tmp_path, "NVDA") == [0.5, 0.6]
    assert read_iv_history(None, "NVDA") == []
    f, now = Fakes(), [T0]
    res = asyncio.run(service(f, now, archive=tmp_path).page("NVDA"))
    assert res.value is not None and res.value["iv_history_sessions"] == 2
    assert ("options_edge", "NVDA", 2) in f.calls


def client(fakes: Fakes) -> Any:
    clk = Clock(DECISION_TIME)
    auth = make_auth(clk)
    create_user(auth, "alice", PASSWORD, frozenset(Permission))
    c = build_container(ApiConfig(app_env="test"), repositories(), auth, clk)
    edge = EdgeService(clk, fakes.loaders(), archive=None, find_archive=False)
    c = replace(c, services=replace(c.services, edge=edge))
    cl = make_client(c)
    login(cl)
    return cl


def test_api_needs_login_validates_and_serves() -> None:
    clk = Clock(DECISION_TIME)
    anon = make_client(build_container(ApiConfig(app_env="test"), repositories(),
                                       make_auth(clk), clk))  # fmt: skip
    assert anon.get("/api/v1/stock-page/NVDA").status_code == 401
    f = Fakes()
    cl = client(f)
    assert cl.get("/api/v1/stock-page/1NVDA").status_code == 422
    r = cl.get("/api/v1/stock-page/nvda")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["data"]["symbol"] == "NVDA"
    assert body["meta"]["trust"] == "UNVERIFIED" and body["meta"]["status"] == "PARTIAL"
    assert "NO_ADVICE" in body["meta"]["flags"]
    assert cl.get("/api/v1/stock-page/NVDA").json()["data"]["cached"] is True
    assert len(f.calls) == 3


def test_slow_first_fetch_answers_collecting_then_serves_the_result() -> None:
    f, now = Fakes(delay=0.2), [T0]
    svc = EdgeService(lambda: now[0], f.loaders(), archive=None, find_archive=False,
                      wait_seconds=0.01)  # fmt: skip

    async def scenario() -> None:
        first = await svc.page("NVDA")
        assert first.status is ContractStatus.INSUFFICIENT_DATA
        assert "STOCK_PAGE_COLLECTING" in first.flags
        assert first.value == {"symbol": "NVDA", "collecting": True,
                               "note": "first fetch still running"}  # fmt: skip
        again = await svc.page("NVDA")  # joins the same running fetch
        assert "STOCK_PAGE_COLLECTING" in again.flags
        await asyncio.sleep(0.3)
        done = await svc.page("NVDA")
        assert done.value is not None and done.value["cached"] is True
        assert done.status is ContractStatus.PARTIAL

    asyncio.run(scenario())
    assert len(f.calls) == 3
