"""Phase 11 services and API: COLLECTING, MODEL / MANUAL portfolios, report, what-if,
optimiser, custom stress, coordination, JSON store, login, CSRF and validation.
In-memory fake loaders (seeded synthetic closes); every network connection is refused."""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from pqp.api.config import ApiConfig
from pqp.api.container import build_container
from pqp.auth.models import Permission
from pqp.auth.service import create_user
from pqp.coordination.config import CoordinationConfig
from pqp.services.coordination import CoordinationService
from pqp.services.errors import InvalidRequestError, NotFoundError
from pqp.services.portfolio_risk import PortfolioRiskService, load_settings, occ_code
from pqp.services.result import ContractStatus
from tests.unit.phase9.conftest import CSRF, PASSWORD, Clock, login, make_auth, make_client
from tests.unit.phase9.synthetic import repositories
from tests.unit.portfolio_risk.test_coordination import CLOSES, cta_row

NOW = datetime(2026, 12, 18, 22, 0, tzinfo=UTC)
CONFIG = """
version: test-config
risk: {window: 252, mc_sims: 400, min_obs: 40, benchmark: SPY}
budget: {max_sector_risk_contribution: 0.45, max_asset_risk_contribution: 0.5}
coordination: {timing_conflict_scale: 0.5}
custom_scenarios:
  - {key: MEM, label: mem, method: FACTOR, shocks: {SOX: -0.15}}
model_portfolios:
  - {id: model-semi, name: semi model, nav: 100000,
     weights: {MU: 0.2, NVDA: 0.2, XLU: 0.2, NOPE: 0.1}}
"""
TAXONOMY = """
version: tax-test-v1
updated: "2026-12-23"
symbols:
  MU: {sector: Semiconductors, themes: [Semiconductor, AI Infrastructure]}
  NVDA: {sector: Semiconductors, themes: [Semiconductor, AI Infrastructure]}
  AMD: {sector: Semiconductors, themes: [Semiconductor]}
  XLU: {sector: Utilities}
  SPY: {sector: Index}
"""


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"portfolio-risk test attempted a network connection: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    yield


class Loader:
    def __init__(self, delay: float = 0.0) -> None:
        self.calls: list[str] = []
        self.delay = delay

    async def __call__(self, sym: str) -> dict[str, Any]:
        self.calls.append(sym)
        if self.delay:
            await asyncio.sleep(self.delay)
        data = {**CLOSES, "^SOX": CLOSES["MRVL"]}  # test stand-in for the SOX index
        if sym not in data:
            raise LookupError(f"{sym}: unknown symbol")
        return {"bars": [{"day": d, "close": c, "adj_close": c}
                         for d, c in sorted(data[sym].items())]}  # fmt: skip


def settings(tmp: Path) -> Any:
    (tmp / "pr.yaml").write_text(CONFIG)
    (tmp / "tax.yaml").write_text(TAXONOMY)
    return load_settings(tmp / "pr.yaml", tmp / "tax.yaml")


def svc(tmp: Path, loader: Loader | None = None, wait: float = 5.0,
        store: Path | None = None) -> PortfolioRiskService:  # fmt: skip
    return PortfolioRiskService(Clock(NOW), loader or Loader(), settings(tmp), store,
                                wait_seconds=wait)  # fmt: skip


MANUAL = {
    "id": "my-book", "name": "mine", "kind": "MANUAL",
    "positions": [
        {"symbol": "MU", "quantity": 100},
        {"symbol": "XLU", "quantity": 200},
        {"asset_type": "OPTION", "underlying": "MU", "right": "P", "strike": 90,
         "expiry": "2027-03-19", "multiplier": 100, "quantity": 2, "iv": 0.5, "price": 4.0},
    ],
    "cash": {"USD": 20000},
}  # fmt: skip


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_settings_load_scenarios_and_taxonomy(tmp_path: Path) -> None:
    s = settings(tmp_path)
    assert s.taxonomy.version == "tax-test-v1"
    assert s.scenarios[-1].key == "MEM" and s.budget.max_sector_risk_contribution == 0.45
    assert s.risk.mc_sims == 400


def test_real_config_files_parse() -> None:
    s = load_settings()
    assert s.models and s.taxonomy.of("MU").sector == "Semiconductors"
    assert "AI Infrastructure" in s.taxonomy.of("NVDA").themes
    assert all(e.source for e in s.taxonomy.entries.values())
    # user decision 2026-12-23 (P11-I7): lose at most 5% of capital, warn at 4%
    assert s.budget.max_drawdown == 0.05 and s.budget.drawdown_warning == 0.04


def test_collecting_then_report_and_unpriced_model_weight(tmp_path: Path) -> None:
    loader = Loader(delay=0.05)
    p = svc(tmp_path, loader, wait=0.0)

    async def go() -> tuple[Any, Any]:
        first = await p.report("model-semi")
        await asyncio.sleep(0.3)
        p.prices._wait = 5.0
        return first, await p.report("model-semi")

    first, second = run(go())
    assert first.status is ContractStatus.INSUFFICIENT_DATA
    assert "PORTFOLIO_RISK_COLLECTING" in first.flags
    v = second.value
    assert v["portfolio"]["kind"] == "MODEL"
    assert v["model_unpriced"] == {"NOPE": 0.1} and "MODEL_WEIGHTS_UNPRICED" in second.flags
    # a model portfolio was never bought: unrealised P&L is unknown, not 0
    assert all(p["unrealized_pnl"] is None for p in v["valuation"]["positions"])
    assert v["risk"]["volatility"]["value"] > 0
    assert v["governance"]["taxonomy_version"] == "tax-test-v1"
    assert any(s["key"] == "MEM" for s in v["stress"]["scenarios"])
    assert "NOPE" in loader.calls and "NO_EXECUTION" in second.flags


def test_manual_portfolio_with_option_whatif_optimize_and_stress(tmp_path: Path) -> None:
    p = svc(tmp_path)
    made: Any = p.create(MANUAL).value
    assert made["id"] == "my-book"
    rep = run(p.report("my-book")).value
    opt = rep["options"]["positions"][0]
    assert opt["greeks_source"] == "MODEL_FROM_IV" and opt["multiplier"] == 100
    w = run(p.whatif("my-book", [{"op": "add_weight", "symbol": "AMD", "weight": 0.05}])).value
    assert w["applied"] == 1 and w["after"]["portfolio"]["kind"] == "WHAT_IF"
    o = run(p.optimize("my-book", {"method": "MIN_VARIANCE", "add_symbols": ["AMD"]})).value
    assert o["result"]["status"] in ("OK", "PARTIAL") and o["sensitivity"]
    bad = run(p.optimize("my-book", {"method": "MIN_VARIANCE", "lower": {"MU": 0.7, "XLU": 0.7}}))
    assert bad.value["result"]["status"] == "INFEASIBLE"
    st = run(p.stress_custom("my-book", {"label": "x", "shocks": {"SOX": -0.2}})).value
    assert st["scenario"]["pnl"] is not None and st["scenario"]["pnl"] < 0
    vix = run(p.stress_custom("my-book", {"shocks": {"VIX": 0.5}})).value
    assert vix["scenario"]["pnl"] is None  # no VIX history in this test: not invented
    with pytest.raises(InvalidRequestError):
        run(p.stress_custom("my-book", {"shocks": {"SOX": -3}}))
    with pytest.raises(InvalidRequestError):
        run(p.optimize("my-book", {"method": "YOLO"}))


def test_create_validation_and_json_store(tmp_path: Path) -> None:
    store = tmp_path / "store"
    p = svc(tmp_path, store=store)
    with pytest.raises(InvalidRequestError):
        p.create({"id": "Bad Id"})
    with pytest.raises(InvalidRequestError):
        p.create({"id": "x", "kind": "WHAT_IF"})
    with pytest.raises(InvalidRequestError):
        p.create({"id": "x", "positions": [{"symbol": "MU", "quantity": -1}]})  # no shorts
    with pytest.raises(InvalidRequestError):
        p.create({"id": "model-semi"})
    p.create(MANUAL)
    assert json.loads((store / "my-book.json").read_text())["id"] == "my-book"
    again = svc(tmp_path, store=store)
    listed: Any = again.portfolios().value
    assert "my-book" in {r["id"] for r in listed["portfolios"]}
    with pytest.raises(NotFoundError):
        run(again.report("nope"))


def test_occ_code() -> None:
    from pqp.portfolio_risk.book import OptionSpec

    assert occ_code(OptionSpec("MU", "C", 92.5, date(2027, 1, 15), 100)) == "MU270115C00092500"


class FakeCta:
    class cfg:
        universe = ("MU", "NVDA", "SPY")

    async def rows(self, symbols: Any, equity: float, refresh: bool = False) -> Any:
        rows = {s: cta_row(s, 0.7, target=0.15) for s in symbols if s in CLOSES}
        return rows, {}, []


def test_coordination_service_overview_and_whatif(tmp_path: Path) -> None:
    p = svc(tmp_path)
    p.create(MANUAL)
    c = CoordinationService(Clock(NOW), p, FakeCta())
    assert isinstance(c.cfg, CoordinationConfig) and c.cfg.timing_conflict_scale == 0.5
    out = run(c.overview("my-book")).value
    assert {r["symbol"] for r in out["instruments"]} >= {"MU", "NVDA"}
    nv = next(r for r in out["instruments"] if r["symbol"] == "NVDA")
    opt = next(s for s in nv["signals"] if s["strategy"] == "OPTIONS")
    assert opt["direction"] == "UNKNOWN" and "NOT_REQUESTED" in opt["flags"]
    assert out["regime"]["regime"] == "BULL_TREND"  # from the benchmark's CTA row
    assert out["suggestions"] and out["plans"]
    hv = run(c.overview("my-book", regime="HIGH_VOLATILITY")).value
    assert hv["regime"]["override"] is True
    with pytest.raises(InvalidRequestError):
        run(c.overview("my-book", regime="MOON"))
    w = run(c.whatif("my-book", [{"op": "scale_group", "dimension": "sector",
                                 "group": "Semiconductors", "factor": 0.5}])).value  # fmt: skip
    assert w["strategy_alignment"]["before"]["cta_alignment"] is not None


# ---- API --------------------------------------------------------------------------------
def client(tmp: Path) -> Any:
    clk = Clock(NOW)
    auth = make_auth(clk)
    create_user(auth, "alice", PASSWORD, frozenset(Permission))
    c = build_container(ApiConfig(app_env="test"), repositories(), auth, clk)
    pr = svc(tmp)
    co = CoordinationService(Clock(NOW), pr, FakeCta())
    c = replace(c, services=replace(c.services, portfolio_risk=pr, coordination=co))
    cl = make_client(c)
    login(cl)
    return cl


def test_api_login_csrf_validation_and_serving(tmp_path: Path) -> None:
    clk = Clock(NOW)
    anon = make_client(
        build_container(ApiConfig(app_env="test"), repositories(), make_auth(clk), clk)
    )
    for path in ("/api/v1/portfolio-risk/config", "/api/v1/portfolio-risk/portfolios",
                 "/api/v1/portfolio-risk/report/model-semi",
                 "/api/v1/coordination/overview/model-semi"):  # fmt: skip
        assert anon.get(path).status_code == 401, path
    cl = client(tmp_path)
    assert cl.get("/api/v1/portfolio-risk/config").json()["data"]["no_execution"] is True
    assert cl.get("/api/v1/portfolio-risk/report/Bad_Id").status_code == 422
    assert cl.get("/api/v1/portfolio-risk/report/unknown").status_code == 404
    r = cl.get("/api/v1/portfolio-risk/report/model-semi")
    assert r.status_code == 200, r.text
    assert r.json()["meta"]["trust"] == "UNVERIFIED"
    assert cl.post("/api/v1/portfolio-risk/portfolios", json=MANUAL).status_code == 403  # CSRF
    assert cl.post("/api/v1/portfolio-risk/portfolios", json=MANUAL,
                   headers=CSRF).status_code == 200  # fmt: skip
    bad = {**MANUAL, "positions": [{"symbol": "MU", "quantity": 1, "hack": True}]}
    assert cl.post("/api/v1/portfolio-risk/portfolios", json=bad,
                   headers=CSRF).status_code == 422  # fmt: skip
    w = cl.post("/api/v1/portfolio-risk/whatif/my-book", headers=CSRF,
                json={"edits": [{"op": "set_cash_weight", "weight": 0.5}]})  # fmt: skip
    assert w.status_code == 200 and w.json()["data"]["original_untouched"] is True
    o = cl.post("/api/v1/portfolio-risk/optimize/my-book", headers=CSRF,
                json={"method": "RISK_PARITY"})  # fmt: skip
    assert o.status_code == 200, o.text
    assert (
        cl.post(
            "/api/v1/portfolio-risk/optimize/my-book",
            headers=CSRF,
            json={"method": "MIN_VARIANCE", "max_weight": 5},
        ).status_code
        == 422
    )
    co = cl.get("/api/v1/coordination/overview/my-book?symbols=MU,NVDA")
    assert co.status_code == 200, co.text
    assert co.json()["data"]["instruments"]
    assert cl.get("/api/v1/coordination/overview/my-book?symbols=M$U").status_code == 422
    cw = cl.post(
        "/api/v1/coordination/whatif/my-book",
        headers=CSRF,
        json={"edits": [{"op": "add_weight", "symbol": "NVDA", "weight": 0.02}]},
    )
    assert cw.status_code == 200, cw.text


class SlowLive:
    """A synchronous options source that blocks (as a network call would)."""

    def options_underlying(self, symbol: str) -> Any:
        import time

        time.sleep(1.5)
        return None


def test_a_blocking_options_source_does_not_hold_the_overview(tmp_path: Path) -> None:
    import time

    p = svc(tmp_path)
    p.create(MANUAL)
    c = CoordinationService(Clock(NOW), p, FakeCta(), live=SlowLive(), wait_seconds=0.3)
    async def timed() -> tuple[Any, float]:
        # timed inside the loop: asyncio.run's shutdown later waits for the worker thread,
        # which a running server never does
        t0 = time.perf_counter()
        r = await c.overview("my-book", detail="MU,XLU")
        return r, time.perf_counter() - t0

    out, took = run(timed())
    assert took < 1.2  # the 0.3 s wait holds; the blocking call does not stall the loop
    mu = next(r for r in out.value["instruments"] if r["symbol"] == "MU")
    opt = next(s for s in mu["signals"] if s["strategy"] == "OPTIONS")
    assert opt["direction"] == "UNKNOWN"  # still loading: never assumed


def test_past_the_request_budget_the_answer_is_collecting_not_a_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pqp.services.portfolio_risk as prs

    monkeypatch.setattr(prs, "DEADLINE_SECONDS", 0.2)
    p = svc(tmp_path, Loader(delay=0.6), wait=5.0)  # loads alone outlast the budget
    out = run(p.report("model-semi"))
    assert out.status is ContractStatus.INSUFFICIENT_DATA
    assert "PORTFOLIO_RISK_COLLECTING" in out.flags and "NO_EXECUTION" in out.flags
    c = CoordinationService(Clock(NOW), p, FakeCta())
    co = run(c.overview("model-semi"))
    assert "COORDINATION_COLLECTING" in co.flags
    with pytest.raises(NotFoundError):  # errors still surface, they are not swallowed
        run(p.report("nope"))
