"""factor-risk-pca-v1 and the Jacobi eigen solver. Seeded synthetic TEST DATA; no network."""

from __future__ import annotations

import random
from itertools import pairwise

import pytest

from pqp.riskmodel import pca_model
from pqp.riskmodel.linalg import eigh, mat_vec
from tests.unit.riskmodel.test_etf_model import AS_OF, DATES, build

STOCKS = {"AAA": {"MKT": 1.2, "XLK": 0.8}, "BBB": {"MKT": 0.7, "XLU": 0.6},
          "CCC": {"MKT": 1.0, "IWM": 0.5}, "DDD": {"MKT": 0.9}, "EEE": {"MKT": 1.1}}  # fmt: skip


# ---- eigen solver -------------------------------------------------------------------------


def test_eigh_by_hand() -> None:
    vals, vecs = eigh([[2.0, 1.0], [1.0, 2.0]])
    assert vals == pytest.approx([3.0, 1.0])
    v0 = [vecs[0][0], vecs[1][0]]
    assert abs(v0[0]) == pytest.approx(abs(v0[1])) and v0[0] * v0[1] > 0


def test_eigh_random_symmetric_is_exact() -> None:
    rng = random.Random(1)
    n = 8
    b = [[rng.gauss(0, 1) for _ in range(n)] for _ in range(n)]
    a = [[sum(b[i][k] * b[j][k] for k in range(n)) for j in range(n)] for i in range(n)]
    vals, vecs = eigh(a)
    assert vals == sorted(vals, reverse=True)
    for k in range(n):
        v = [vecs[i][k] for i in range(n)]
        av = mat_vec(a, v)
        assert av == pytest.approx([vals[k] * x for x in v], abs=1e-8)
        for m in range(k + 1, n):
            w = [vecs[i][m] for i in range(n)]
            assert sum(x * y for x, y in zip(v, w, strict=True)) == pytest.approx(0, abs=1e-9)
    assert sum(vals) == pytest.approx(sum(a[i][i] for i in range(n)))


def test_eigh_rejects_bad_input() -> None:
    with pytest.raises(ValueError):
        eigh([[1.0, 2.0], [0.0, 1.0]])
    with pytest.raises(ValueError):
        eigh([[1.0, 2.0]])


# ---- PCA model ----------------------------------------------------------------------------


def test_pc1_is_the_market_and_risk_sums() -> None:
    prices = build(STOCKS)
    out = pca_model.analyse(prices, dict.fromkeys(STOCKS, 1.0), AS_OF)
    assert out["rule_version"] == "factor-risk-pca-v1" and out["status"] == "OK"
    info = out["pca"]
    assert info["series"] == 17 + 5 and info["universe_stocks"] == list(STOCKS)
    pc1 = info["components"][0]
    assert pc1["spy_corr"] > 0.9 and pc1["best_etf"] == "SPY"
    assert 1 <= info["k"] <= pca_model.MAX_K
    assert all(v > info["lambda_plus"] for v in info["eigenvalues"][: info["k"]])
    r = out["risk"]
    assert r["share"]["factor"] + r["share"]["specific"] == pytest.approx(1.0)
    assert r["share"]["statistical"] == pytest.approx(r["share"]["factor"])
    assert "PC1_NOT_MARKET" not in out["flags"]
    assert out["stress"] == [] and out["stress_note"] == "NOT_APPLICABLE_STATISTICAL_FACTORS"


def with_hidden_factor(prices: dict, names: list[str], scale: float = 0.02, seed: int = 11) -> dict:
    """Multiply the stocks' daily returns by a common factor no ETF carries."""
    rng = random.Random(seed)
    shock = {d: rng.gauss(0, scale) for d in DATES}
    out = dict(prices)
    for s in names:
        p = prices[s]
        ds = sorted(p)
        new = {ds[0]: p[ds[0]]}
        for a, b in pairwise(ds):
            new[b] = new[a] * (p[b] / p[a] + shock[b])
        out[s] = new
    return out


def test_finds_a_common_risk_the_etfs_miss() -> None:
    stocks = {f"S{i}": {"MKT": 1.0} for i in range(8)}
    prices = with_hidden_factor(build(stocks), list(stocks))
    out = pca_model.analyse(prices, dict.fromkeys(stocks, 1.0), AS_OF)
    comps = out["pca"]["components"]
    hidden = [c for c in comps if not c["spanned_by_etfs"]]
    assert hidden, comps
    assert {x["series"] for x in hidden[0]["top_loadings"]} <= set(stocks)
    assert "PCA_FACTOR_NOT_SPANNED_BY_ETFS" in out["flags"]


def test_stock_with_gaps_is_fitted_but_not_in_the_sample() -> None:
    prices = build(STOCKS)
    days = sorted(prices["AAA"])
    prices["AAA"] = {d: v for d, v in prices["AAA"].items() if d not in set(days[-20:-15])}
    out = pca_model.analyse(prices, dict.fromkeys(STOCKS, 1.0), AS_OF)
    assert "AAA" not in out["pca"]["universe_stocks"]
    fit = next(f for f in out["fits"] if f["symbol"] == "AAA")
    assert fit["status"] == "OK" and fit["observations"] < 252


def test_without_spy_or_history() -> None:
    prices = build(STOCKS)
    no_spy = {k: v for k, v in prices.items() if k != "SPY"}
    out = pca_model.analyse(no_spy, {"AAA": 1.0}, AS_OF)
    assert out["status"] == "INSUFFICIENT_DATA" and "MARKET_ETF_MISSING" in out["flags"]
    early = pca_model.analyse(prices, {"AAA": 1.0}, DATES[60])
    assert early["status"] == "INSUFFICIENT_DATA" and "PCA_HISTORY_TOO_SHORT" in early["flags"]


def test_compare_three_models() -> None:
    def rep(vol: float) -> dict:
        return {"rule_version": "x", "status": "OK", "estimation_window": ["a", "b"],
                "risk": {"predicted_vol": vol, "realized_vol": 0.3,
                         "share": {"factor": 0.7, "specific": 0.3}}}  # fmt: skip

    out = pca_model.compare({"etf": rep(0.30), "ff": rep(0.32), "pca": rep(0.45)})
    assert [m["model"] for m in out["models"]] == ["etf", "ff", "pca"]
    assert out["pca_vs_etf_vol_gap"] == pytest.approx(0.5)
    assert out["flags"] == ["CROSS_CHECK_VOL_GAP"]
    assert pca_model.compare({"etf": rep(0.3), "pca": rep(0.31)})["flags"] == []
