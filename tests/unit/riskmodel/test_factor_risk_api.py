"""GET /api/v1/risk/factor-model (factor-risk-etf-v1). TEST DATA prices from the seeded
generator of test_etf_model; the loader is a fake; no network."""

from __future__ import annotations

import socket
from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime
from typing import Any

import pytest

from pqp.api.config import ApiConfig
from pqp.api.container import build_container
from pqp.auth.models import Permission
from pqp.auth.service import create_user
from tests.unit.phase9.conftest import PASSWORD, Clock, login, make_auth, make_client
from tests.unit.phase9.synthetic import repositories
from tests.unit.riskmodel.test_etf_model import build

NOW = datetime(2026, 12, 18, 22, 0, tzinfo=UTC)
PRICES = build({"AAA": {"MKT": 1.2, "XLK": 0.8}, "BBB": {"MKT": 0.7, "XLU": 0.6},
                "CCC": {"MKT": 1.0, "IWM": 0.5}})  # fmt: skip
URL = "/api/v1/risk/factor-model"


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"factor risk API test attempted a network connection: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    yield


class FakeLoader:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def __call__(self, symbol: str) -> tuple[Mapping[date, float], str]:
        self.calls.append(symbol)
        if symbol not in PRICES:
            raise LookupError(symbol)
        return PRICES[symbol], "fake (TEST DATA)"


def client(loader: Any = None, default: tuple[str, ...] = ("AAA", "BBB", "CCC")) -> Any:
    clk = Clock(NOW)
    auth = make_auth(clk)
    create_user(auth, "alice", PASSWORD, frozenset(Permission))
    c = make_client(build_container(ApiConfig(app_env="test"), repositories(), auth, clk,
                                    risk_closes=loader, risk_symbols=default))  # fmt: skip
    login(c)
    return c


def test_needs_login() -> None:
    clk = Clock(NOW)
    c = make_client(build_container(ApiConfig(app_env="test"), repositories(), make_auth(clk),
                                    clk))  # fmt: skip
    assert c.get(URL).status_code == 401


def test_without_a_data_source_it_says_not_configured() -> None:
    body = client().get(URL).json()
    assert body["data"] is None
    assert "FACTOR_RISK_DATA_NOT_CONFIGURED" in body["meta"]["flags"]


def test_default_portfolio_is_hypothetical_equal_weight() -> None:
    body = client(FakeLoader()).get(URL).json()
    data, meta = body["data"], body["meta"]
    assert meta["trust"] == "UNVERIFIED" and meta["status"] == "PARTIAL"
    assert "HYPOTHETICAL_PORTFOLIO" in meta["flags"] and data["portfolio"]["hypothetical"]
    assert data["risk"]["weights"] == pytest.approx({"AAA": 1 / 3, "BBB": 1 / 3, "CCC": 1 / 3})
    assert data["rule_version"] == "factor-risk-etf-v1"
    assert {s["key"] for s in data["stress"]} == {"GFC_2008", "Q4_2018", "COVID_2020",
                                                   "RATES_2022"}  # fmt: skip
    assert len(data["risk"]["factors"]) == 17


def test_custom_portfolio_and_cache() -> None:
    loader = FakeLoader()
    c = client(loader)
    r = c.get(URL, params={"symbols": "aaa, bbb", "weights": "3,1"})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["risk"]["weights"] == pytest.approx({"AAA": 0.75, "BBB": 0.25})
    assert "HYPOTHETICAL_PORTFOLIO" not in r.json()["meta"]["flags"]
    n = len(loader.calls)
    c.get(URL, params={"symbols": "AAA,BBB", "weights": "3,1"})
    assert len(loader.calls) == n  # 24 h memory cache


def test_a_symbol_without_data_is_named_not_invented() -> None:
    body = client(FakeLoader()).get(URL, params={"symbols": "AAA,ZZZZ"}).json()
    data = body["data"]
    assert data["portfolio"]["unavailable"] == ["ZZZZ"]
    assert data["risk"]["excluded"] == ["ZZZZ"]
    assert data["risk"]["weights"] == {"AAA": 1.0}


@pytest.mark.parametrize("params", [
    {"symbols": "AAA,BBB", "weights": "1"},
    {"symbols": "AAA", "weights": "-1"},
    {"symbols": "AAA", "weights": "0"},
    {"symbols": "AAA,AAA"},
    {"weights": "1"},
    {"symbols": ",".join(f"S{i}" for i in range(31))},
])  # fmt: skip
def test_bad_portfolios_are_refused(params: dict[str, str]) -> None:
    assert client(FakeLoader()).get(URL, params=params).status_code in (400, 422)


def test_pattern_rejects_odd_characters() -> None:
    assert client(FakeLoader()).get(URL, params={"symbols": "AAA;rm"}).status_code == 422


# ---- Fama-French (factor-risk-ff-v1) --------------------------------------------------------

FF_URL = "/api/v1/risk/fama-french"


def ff_data() -> dict[date, dict[str, float]]:
    """TEST DATA factors on the synthetic price calendar: MKT_RF = SPY return, others seeded."""
    import random
    from itertools import pairwise

    rng = random.Random(3)
    spy = sorted(PRICES["SPY"].items())
    out = {}
    for (_, p0), (d, p1) in pairwise(spy):
        row = {k: rng.gauss(0, 0.005) for k in ("SMB", "HML", "RMW", "CMA", "MOM")}
        out[d] = {"MKT_RF": p1 / p0 - 1 - 0.0001, "RF": 0.0001, **row}
    return out


class FakeFF:
    def __init__(self, fail: bool = False) -> None:
        self.calls, self.fail = 0, fail

    async def __call__(self) -> tuple[Mapping[date, Mapping[str, float]], str]:
        self.calls += 1
        if self.fail:
            raise ConnectionError("down")
        return ff_data(), "fake French library (TEST DATA)"


def ff_client(loader: Any, ff: Any) -> Any:
    clk = Clock(NOW)
    auth = make_auth(clk)
    create_user(auth, "alice", PASSWORD, frozenset(Permission))
    c = make_client(build_container(ApiConfig(app_env="test"), repositories(), auth, clk,
                                    risk_closes=loader, risk_symbols=("AAA", "BBB", "CCC"),
                                    ff_factors=ff))  # fmt: skip
    login(c)
    return c


def test_ff_not_configured() -> None:
    body = ff_client(FakeLoader(), None).get(FF_URL).json()
    assert body["data"] is None and "FAMA_FRENCH_DATA_NOT_CONFIGURED" in body["meta"]["flags"]


def test_ff_report_with_cross_check_and_cache() -> None:
    ff = FakeFF()
    c = ff_client(FakeLoader(), ff)
    body = c.get(FF_URL).json()
    data, meta = body["data"], body["meta"]
    assert meta["status"] == "PARTIAL" and meta["trust"] == "UNVERIFIED"
    assert data["rule_version"] == "factor-risk-ff-v1"
    assert [f["key"] for f in data["risk"]["factors"]] == ["MKT_RF", "SMB", "HML", "RMW", "CMA",
                                                          "MOM"]  # fmt: skip
    assert data["cross_check"]["status"] == "OK"
    assert data["cross_check"]["market_beta"]["etf"] is not None
    assert "fake French library (TEST DATA)" in meta["sources"]
    assert data["portfolio"]["hypothetical"] and "HYPOTHETICAL_PORTFOLIO" in meta["flags"]
    c.get(FF_URL, params={"symbols": "AAA"})
    assert ff.calls == 1


def test_ff_source_down_is_reported_not_filled() -> None:
    body = ff_client(FakeLoader(), FakeFF(fail=True)).get(FF_URL).json()
    assert body["meta"]["status"] == "INSUFFICIENT_DATA"
    assert "FF_DATA_UNAVAILABLE" in body["meta"]["flags"]


# ---- PCA (factor-risk-pca-v1) ---------------------------------------------------------------

PCA_URL = "/api/v1/risk/pca"


def test_pca_not_configured() -> None:
    body = client().get(PCA_URL).json()
    assert body["data"] is None and "FACTOR_RISK_DATA_NOT_CONFIGURED" in body["meta"]["flags"]


def test_pca_report_with_three_model_comparison() -> None:
    body = ff_client(FakeLoader(), FakeFF()).get(PCA_URL).json()
    data, meta = body["data"], body["meta"]
    assert meta["status"] == "PARTIAL" and meta["trust"] == "UNVERIFIED"
    assert data["rule_version"] == "factor-risk-pca-v1"
    assert data["pca"]["components"][0]["key"] == "PC1"
    assert [m["model"] for m in data["comparison"]["models"]] == ["etf", "ff", "pca"]
    assert data["stress"] == [] and data["stress_note"] == "NOT_APPLICABLE_STATISTICAL_FACTORS"
    assert "fake French library (TEST DATA)" in meta["sources"]


def test_pca_without_ff_compares_two_models() -> None:
    body = client(FakeLoader()).get(PCA_URL, params={"symbols": "AAA,BBB"}).json()
    assert [m["model"] for m in body["data"]["comparison"]["models"]] == ["etf", "pca"]
    assert not body["data"]["portfolio"]["hypothetical"]
