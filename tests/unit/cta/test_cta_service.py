"""CTA-1 service and API: caching, COLLECTING, data-source failure, filters, validation, login.
In-memory fake loader; network refused."""

from __future__ import annotations

import asyncio
import math
import socket
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from pqp.api.config import ApiConfig
from pqp.api.container import build_container
from pqp.auth.models import Permission
from pqp.auth.service import create_user
from pqp.calendar import get_calendar
from pqp.services.cta import COLLECTING, CtaService, jsonable, load_universe
from pqp.services.errors import InvalidRequestError
from pqp.services.result import ContractStatus, Trust
from tests.unit.cta.synthetic import regime_path, walk
from tests.unit.phase9.conftest import PASSWORD, Clock, login, make_auth, make_client
from tests.unit.phase9.synthetic import repositories

NOW = datetime(2026, 12, 21, 22, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"cta test attempted a network connection: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    yield


def _daily(closes: list[float]) -> dict[str, Any]:
    cal = get_calendar()
    sess = cal.sessions(date(2010, 1, 1), date(2026, 12, 21))[-len(closes) :]
    rows, prev = [], closes[0]
    for s, c in zip(sess, closes, strict=True):
        rows.append(
            {
                "ts": s.regular_open,
                "day": s.session_date,
                "open": prev,
                "high": max(prev, c) * 1.01,
                "low": min(prev, c) * 0.99,
                "close": c,
                "volume": 2e6,
                "session": "REGULAR",
                "adj_close": c,
            }
        )
        prev = c
    return {
        "bars": rows,
        "forming": None,
        "expected_days": [s.session_date for s in sess],
        "unavailable": [],
    }


def _intraday(minutes: int, sessions: int, drift: float) -> dict[str, Any]:
    cal = get_calendar()
    rows, p = [], 100.0
    for s in cal.sessions(date(2026, 9, 1), date(2026, 12, 21))[-sessions:]:
        t = s.pre_open
        while t < s.post_close:
            kind = "PRE" if t < s.regular_open else "POST" if t >= s.regular_close else "REGULAR"
            p *= 1 + drift
            rows.append(
                {
                    "ts": t,
                    "day": s.session_date,
                    "open": p,
                    "high": p * 1.002,
                    "low": p * 0.998,
                    "close": p * (1 + drift),
                    "volume": 1e4,
                    "session": kind,
                }
            )
            t += timedelta(minutes=minutes)
    return {"bars": rows}


class Loader:
    def __init__(self, fail: set[str] | None = None, delay: float = 0.0) -> None:
        self.calls: list[str] = []
        self.fail = fail or set()
        self.delay = delay

    async def __call__(self, sym: str) -> dict[str, Any]:
        self.calls.append(sym)
        if self.delay:
            await asyncio.sleep(self.delay)
        if sym in self.fail:
            raise ConnectionError("yahoo unreachable")
        seed = sum(map(ord, sym))
        up = sym != "DOWN"
        closes = regime_path(seed % 7) + walk(300, 0.002 if up else -0.002, seed=seed, p0=100)
        return {
            "symbol": sym,
            "fetched_at": NOW,
            "errors": {},
            "1d": _daily(closes),
            "1h": _intraday(60, 40, 0.0005 if up else -0.0005),
            "15m": _intraday(15, 10, 0.0002 if up else -0.0002),
        }


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def svc(loader: Loader, wait: float = 5.0) -> CtaService:
    return CtaService(lambda: NOW, loader, wait_seconds=wait)


def test_overview_ranks_filters_and_labels_research_only() -> None:
    s = svc(Loader())
    r = run(s.overview("UPA,DOWN,SPY"))
    assert r.status is ContractStatus.PARTIAL and r.trust is Trust.UNVERIFIED
    assert {"NO_ADVICE", "UNVERIFIED_SIGNAL", "SIMULATED_POSITIONS_ONLY"} <= set(r.flags)
    rows = r.value["rows"]
    assert [x["symbol"] for x in rows][:1] != ["DOWN"]
    scores = [x["trend_score"] for x in rows]
    assert scores == sorted(scores, reverse=True)
    down = next(x for x in rows if x["symbol"] == "DOWN")
    assert down["direction"] == "SHORT" and down["position"]["weight"] < 0
    spy = next(x for x in rows if x["symbol"] == "SPY")
    assert spy["is_index"] and spy["sector"] == "Index"
    for x in rows:
        assert set(x["timeframes"]) == {"1d", "4h", "1h", "30m", "15m"}
        assert x["action"]["note"].startswith("Research reference only")
        assert x["momentum_lookbacks"].keys() == {"20", "60", "120", "250"}
    only_short = run(s.overview("UPA,DOWN,SPY", direction="SHORT")).value["rows"]
    assert [x["symbol"] for x in only_short] == ["DOWN"]
    by_tf = run(s.overview("UPA,DOWN,SPY", timeframe="1h")).value["rows"]
    tfs = [x["selected_timeframe_score"] for x in by_tf]
    assert tfs == sorted(tfs, reverse=True)
    etf = run(s.overview("UPA,DOWN,SPY", sector="index")).value["rows"]
    assert [x["symbol"] for x in etf] == ["SPY"]


def test_cache_shares_one_fetch_and_refresh_refetches() -> None:
    ld = Loader()
    s = svc(ld)
    run(s.overview("MU"))
    run(s.signal("MU"))
    assert ld.calls == ["MU"]
    run(s.signal("MU", refresh=True))
    assert ld.calls == ["MU", "MU"]


def test_failed_source_is_reported_never_faked() -> None:
    s = svc(Loader(fail={"BAD"}))
    r = run(s.overview("MU,BAD"))
    assert [x["symbol"] for x in r.value["failed"]] == ["BAD"]
    assert "SOME_SYMBOLS_UNAVAILABLE" in r.flags and r.errors
    sig = run(s.signal("BAD"))
    assert sig.status is ContractStatus.INSUFFICIENT_DATA
    assert "DATA_SOURCE_UNAVAILABLE" in sig.flags


def test_slow_first_fetch_answers_collecting_then_serves() -> None:
    async def scenario() -> tuple[Any, Any]:
        s = svc(Loader(delay=0.3), wait=0.01)
        first = await s.overview("MU")
        await asyncio.sleep(0.6)
        return first, await s.overview("MU")

    first, second = run(scenario())
    assert COLLECTING in first.flags and first.value["collecting"] == ["MU"]
    assert COLLECTING not in second.flags and second.value["rows"]


def test_signal_explains_every_family_and_keeps_the_parameter_record() -> None:
    v = run(svc(Loader()).signal("nvda")).value
    ex = v["explanation"]
    assert set(ex) == {
        "momentum",
        "moving_average",
        "breakout",
        "vol_trend",
        "regime",
        "multi_timeframe",
        "ensemble",
    }
    assert ex["regime"]["regime"] in ("TRENDING", "RANGING", "HIGH_VOLATILITY", "TRANSITION")
    contrib = ex["ensemble"]["contributions"]
    total = sum(c["contribution"] for c in contrib.values())
    assert total == pytest.approx(v["composite"], abs=1e-9)
    assert v["config"]["version"] == "cta-v1" and len(v["config"]["params_hash"]) == 12
    assert 0 < len(v["chart"]) <= 260
    assert v["data_quality"]["4h"]["built_from"] == "regular-session 1h"
    assert v["references"]["basis"]


def test_portfolio_applies_caps_and_reports_risk() -> None:
    r = run(svc(Loader()).portfolio("MU,NVDA,AMD,DOWN"))
    v = r.value
    assert len(v["positions"]) == 4
    risk = v["risk"]
    for k in (
        "gross",
        "net",
        "sectors",
        "heat",
        "correlation",
        "risk_contribution",
        "drawdown",
        "breaches",
    ):
        assert k in risk
    assert risk["gross"] <= CtaService().cfg.max_gross + 1e-9


def test_backtest_compares_every_mode_with_vol_matching() -> None:
    r = run(svc(Loader()).backtest("MU,DOWN", walk=True, sens=True))
    v = r.value
    assert set(v["summaries"]) == {
        "ensemble",
        "momentum",
        "moving_average",
        "breakout",
        "vol_trend",
        "buy_hold",
        "sma_cross",
    }
    assert v["summaries"]["buy_hold"]["vol_matched"]["k"] == pytest.approx(1.0, rel=1e-6)
    assert "SURVIVORSHIP_BIAS_PRESENT" in r.flags
    assert v["walk_forward"]["windows"] and v["sensitivity"]["points"]


def test_input_validation() -> None:
    s = svc(Loader())
    with pytest.raises(InvalidRequestError):
        run(s.overview("MU", sort="nonsense"))
    with pytest.raises(InvalidRequestError):
        run(s.overview("MU", timeframe="2h"))
    with pytest.raises(InvalidRequestError):
        run(s.overview(",".join(f"S{i}" for i in range(31))))
    with pytest.raises(InvalidRequestError):
        run(s.overview("M$U"))
    assert s._symbols("f5, mu ,MU") == ["FFIV", "MU"]
    assert len(s._symbols(None)) == 21


def test_universe_is_configuration(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    u = load_universe()  # the repository's config/cta_universe.yaml
    assert len(u.symbols) == 21 and u.aliases["F5"] == "FFIV"
    assert u.indexes == {"SPY", "QQQ", "SMH", "DIA", "IWM"} and u.sector("NVDA") == "Semiconductors"
    f = tmp_path / "pool.yaml"
    f.write_text("version: t1\nsymbols:\n  - {symbol: abc, sector: X}\naliases: {Z: ABC}\n")
    monkeypatch.setenv("PQP_CTA_UNIVERSE_FILE", str(f))
    s = CtaService(lambda: NOW, Loader())
    assert s.cfg.universe == ("ABC",) and s._symbols("z") == ["ABC"]
    monkeypatch.setenv("PQP_CTA_UNIVERSE_FILE", str(tmp_path / "missing.yaml"))
    empty = CtaService(lambda: NOW, Loader())
    assert empty.cfg.universe == ()
    with pytest.raises(InvalidRequestError):
        empty._symbols(None)
    assert empty._symbols("MU") == ["MU"]  # symbols can always be added on the page
    f.write_text("symbols:\n  - {symbol: A}\n  - {symbol: a}\n")
    monkeypatch.setenv("PQP_CTA_UNIVERSE_FILE", str(f))
    with pytest.raises(ValueError):
        load_universe()


def test_jsonable_drops_non_finite_numbers() -> None:
    assert jsonable({"a": math.nan, "b": [math.inf, 1.0], "d": date(2026, 1, 2)}) == {
        "a": None,
        "b": [None, 1.0],
        "d": "2026-01-02",
    }


# ---- API --------------------------------------------------------------------------------
def client(loader: Loader) -> Any:
    clk = Clock(NOW)
    auth = make_auth(clk)
    create_user(auth, "alice", PASSWORD, frozenset(Permission))
    c = build_container(ApiConfig(app_env="test"), repositories(), auth, clk)
    c = replace(c, services=replace(c.services, cta=svc(loader)))
    cl = make_client(c)
    login(cl)
    return cl


def test_api_needs_login_validates_and_serves() -> None:
    clk = Clock(NOW)
    anon = make_client(
        build_container(ApiConfig(app_env="test"), repositories(), make_auth(clk), clk)
    )
    for path in (
        "/api/v1/cta/overview",
        "/api/v1/cta/signal/MU",
        "/api/v1/cta/config",
        "/api/v1/cta/portfolio",
        "/api/v1/cta/backtest",
    ):
        assert anon.get(path).status_code == 401, path
    cl = client(Loader())
    assert cl.get("/api/v1/cta/overview?timeframe=2h").status_code == 422
    assert cl.get("/api/v1/cta/overview?direction=UP").status_code == 422
    assert cl.get("/api/v1/cta/overview?symbols=M$U").status_code == 422
    assert cl.get("/api/v1/cta/overview?symbols=MU&sort=zzz").status_code == 400
    assert cl.get("/api/v1/cta/overview?equity=-5").status_code == 422
    r = cl.get("/api/v1/cta/overview?symbols=MU,DOWN")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["meta"]["trust"] == "UNVERIFIED" and len(body["data"]["rows"]) == 2
    assert cl.get("/api/v1/cta/signal/MU").json()["data"]["explanation"]
    cfg = cl.get("/api/v1/cta/config").json()["data"]
    assert cfg["version"] == "cta-v1" and cfg["universe"]["FFIV"]
    assert cl.get("/api/v1/cta/portfolio?symbols=MU,DOWN").status_code == 200
    bt = cl.get("/api/v1/cta/backtest?symbols=MU&walk_forward=false&sensitivity=false")
    assert bt.status_code == 200 and "comparison" in bt.json()["data"]
