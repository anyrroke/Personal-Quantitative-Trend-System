"""ETF factor risk model (factor-risk-etf-v1). TEST DATA only: prices generated from known
betas with a seeded generator, so the regression, the decomposition and the stress replay can
be checked against exact answers."""

from __future__ import annotations

import random
from datetime import date, timedelta
from math import sqrt

import pytest

from pqp.riskmodel import etf_model as em
from pqp.riskmodel.linalg import SingularMatrixError, covariance, solve

AS_OF = date(2026, 12, 18)
LISTED = {
    "XLRE": date(2015, 10, 8), "XLC": date(2018, 6, 19), "MTUM": date(2013, 4, 18),
    "VLUE": date(2013, 4, 18), "QUAL": date(2013, 7, 18), "USMV": date(2011, 10, 20),
}  # fmt: skip


def weekdays(start: date, end: date) -> list[date]:
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


DATES = weekdays(date(2007, 1, 2), AS_OF)


def build(stocks: dict[str, dict[str, float]], noise: float = 0.002, seed: int = 7,
          gap: dict[str, set[date]] | None = None) -> dict[str, dict[date, float]]:  # fmt: skip
    """Factor ETFs from independent random returns; stocks = sum beta * factor + noise."""
    rng = random.Random(seed)
    fac: dict[str, list[float]] = {"MKT": [rng.gauss(0.0003, 0.012) for _ in DATES]}
    for t in (*em.SECTORS, *em.STYLES):
        fac[t] = [rng.gauss(0.0, 0.006) for _ in DATES]
    prices: dict[str, dict[date, float]] = {}

    def path(rets: list[float], start: date | None = None) -> dict[date, float]:
        level, out = 100.0, {}
        for d, r in zip(DATES, rets, strict=True):
            level *= 1 + r
            if start is None or d >= start:
                out[d] = level
        return out

    prices["SPY"] = path(fac["MKT"])
    for t in (*em.SECTORS, *em.STYLES):
        prices[t] = path([m + s for m, s in zip(fac["MKT"], fac[t], strict=True)], LISTED.get(t))
    for sym, betas in stocks.items():
        rets = []
        for i in range(len(DATES)):
            r = betas.get("alpha", 0.0) + betas.get("MKT", 0.0) * fac["MKT"][i]
            r += sum(b * fac[k][i] for k, b in betas.items() if k not in ("alpha", "MKT"))
            rets.append(r + rng.gauss(0.0, noise))
        prices[sym] = path(rets)
    for sym, drop in (gap or {}).items():
        for d in drop:
            prices[sym].pop(d, None)
    return prices


# ---- linear algebra -------------------------------------------------------------------------


def test_solve_matches_a_known_system_and_rejects_singular() -> None:
    x = solve([[2.0, 1.0, -1.0], [-3.0, -1.0, 2.0], [-2.0, 1.0, 2.0]], [8.0, -11.0, -3.0])
    assert x == pytest.approx([2.0, 3.0, -1.0])
    with pytest.raises(SingularMatrixError):
        solve([[1.0, 2.0], [2.0, 4.0]], [1.0, 2.0])


def test_covariance_is_the_sample_covariance() -> None:
    c = covariance([[1.0, 2.0, 3.0, 4.0], [2.0, 4.0, 6.0, 8.0]])
    assert c[0][0] == pytest.approx(5 / 3) and c[0][1] == pytest.approx(10 / 3)


# ---- estimation -----------------------------------------------------------------------------


def test_regression_recovers_known_betas() -> None:
    p = build({"AAA": {"MKT": 1.3, "XLK": 0.8, "MTUM": 0.5}, "BBB": {"MKT": 0.6, "XLU": 0.9}},
              noise=0.001)  # fmt: skip
    m = em.estimate(p, ["AAA", "BBB"], AS_OF)
    keys = [f.key for f in m.factors]
    a, b = m.fits["AAA"], m.fits["BBB"]
    assert a.status == "OK" and a.observations == em.WINDOW
    assert a.betas[keys.index("MKT")] == pytest.approx(1.3, abs=0.05)
    assert a.betas[keys.index("XLK")] == pytest.approx(0.8, abs=0.1)  # ridge shrinks a little
    assert a.betas[keys.index("MTUM")] == pytest.approx(0.5, abs=0.1)
    assert abs(a.betas[keys.index("XLE")]) < 0.1
    assert b.betas[keys.index("XLU")] == pytest.approx(0.9, abs=0.1)
    assert a.r_squared is not None and a.r_squared > 0.9
    assert a.specific_var == pytest.approx(0.001**2 * 252, rel=0.35)


def test_ridge_shrinks_toward_zero_but_not_the_market() -> None:
    p = build({"AAA": {"MKT": 1.0, "XLK": 1.0}}, noise=0.01)
    keys = [f.key for f in em.FACTORS]
    weak = em.fit_asset("AAA", p, em.FACTORS, em.estimation_dates(p, AS_OF), kappa=0.0)
    strong = em.fit_asset("AAA", p, em.FACTORS, em.estimation_dates(p, AS_OF), kappa=5.0)
    assert abs(strong.betas[keys.index("XLK")]) < abs(weak.betas[keys.index("XLK")])
    assert strong.betas[0] == pytest.approx(weak.betas[0], abs=0.25)


def test_short_or_missing_history_is_reported_not_estimated() -> None:
    p = build({"NEW": {"MKT": 1.0}})
    p["NEW"] = dict(list(p["NEW"].items())[-60:])
    m = em.estimate(p, ["NEW", "GHOST"], AS_OF)
    assert m.fits["NEW"].status == "INSUFFICIENT_DATA" and m.fits["NEW"].observations == 59
    assert m.fits["GHOST"].status == "NO_DATA"


def test_missing_factor_etf_stops_the_model() -> None:
    p = build({"AAA": {"MKT": 1.0}})
    del p["XLC"]
    m = em.estimate(p, ["AAA"], AS_OF)
    assert m.missing_etfs == ("XLC",) and "FACTOR_ETF_DATA_MISSING" in m.flags and not m.fits
    out = em.analyse(p, {"AAA": 1.0}, AS_OF)
    assert out["status"] == "INSUFFICIENT_DATA" and out["missing_etfs"] == ["XLC"]


def test_a_gap_in_one_stock_does_not_misalign_returns() -> None:
    gapped = set(DATES[-100:-90])
    p = build({"AAA": {"MKT": 1.2}}, noise=0.0005, gap={"AAA": gapped})
    m = em.estimate(p, ["AAA"], AS_OF)
    assert m.fits["AAA"].observations == em.WINDOW - 10
    assert m.fits["AAA"].betas[0] == pytest.approx(1.2, abs=0.03)


# ---- decomposition --------------------------------------------------------------------------


def test_decomposition_adds_up() -> None:
    p = build({"AAA": {"MKT": 1.2, "XLK": 0.7}, "BBB": {"MKT": 0.8, "XLV": 0.6},
               "CCC": {"MKT": 1.0, "IWM": 0.9}})  # fmt: skip
    out = em.analyse(p, {"AAA": 2, "BBB": 1, "CCC": 1}, AS_OF)
    risk = out["risk"]
    assert out["status"] == "OK" and risk["weights"] == pytest.approx(
        {"AAA": 0.5, "BBB": 0.25, "CCC": 0.25}
    )
    s = risk["share"]
    assert s["factor"] + s["specific"] == pytest.approx(1.0)
    assert s["market"] + s["sector"] + s["style"] == pytest.approx(s["factor"])
    assert sum(f["share"] for f in risk["factors"]) == pytest.approx(s["factor"])
    assert sum(a["share"] for a in risk["assets"]) == pytest.approx(1.0)
    assert risk["predicted_vol"] == pytest.approx(
        sqrt(risk["factor_vol"] ** 2 + risk["specific_vol"] ** 2)
    )
    assert risk["realized_vol"] == pytest.approx(risk["predicted_vol"], rel=0.2)
    assert "MODEL_VS_REALIZED_GAP" not in out["flags"]
    top = max(risk["factors"], key=lambda f: f["share"])
    assert top["key"] == "MKT" and s["market"] > 0.5


def test_unfitted_assets_are_excluded_and_named() -> None:
    p = build({"AAA": {"MKT": 1.0}})
    out = em.analyse(p, {"AAA": 1.0, "GHOST": 1.0}, AS_OF)
    assert out["status"] == "PARTIAL"
    assert out["risk"]["excluded"] == ["GHOST"]
    assert "ASSETS_EXCLUDED_WEIGHTS_RENORMALIZED" in out["flags"]
    assert out["risk"]["weights"] == {"AAA": 1.0}


@pytest.mark.parametrize("weights", [{"A": 0.0}, {"A": -1.0}, {"A": float("nan")}, {}])
def test_bad_weights_are_refused(weights: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        em.normalize_weights(weights)


# ---- stress ---------------------------------------------------------------------------------


def test_stress_replay_matches_hand_calculation_and_names_missing_factors() -> None:
    p = build({"AAA": {"MKT": 1.0, "XLK": 1.0}}, noise=0.0)
    out = em.analyse(p, {"AAA": 1.0}, AS_OF)
    by = {s["key"]: s for s in out["stress"]}
    gfc, covid = by["GFC_2008"], by["COVID_2020"]
    assert gfc["status"] == "PARTIAL"
    assert set(gfc["missing_factors"]) == {"XLRE", "XLC", "MTUM", "VLUE", "QUAL", "USMV"}
    assert covid["status"] == "OK" and covid["missing_factors"] == []
    exp = {f["key"]: f["exposure"] for f in out["risk"]["factors"]}
    hand = sum(exp[k] * v for k, v in covid["shocks"].items())
    assert covid["model_return"] == pytest.approx(hand)
    # a noiseless one-to-one stock: model replay ~ what the stock actually did
    assert covid["model_return"] == pytest.approx(covid["actual_return"], abs=0.02)
    assert gfc["actual_return"] is not None


def test_stress_actual_return_is_none_when_a_stock_did_not_trade_then() -> None:
    p = build({"AAA": {"MKT": 1.0}, "YOUNG": {"MKT": 1.0}})
    p["YOUNG"] = {d: v for d, v in p["YOUNG"].items() if d >= date(2019, 1, 2)}
    by = {s["key"]: s for s in em.analyse(p, {"AAA": 1, "YOUNG": 1}, AS_OF)["stress"]}
    assert by["GFC_2008"]["actual_return"] is None
    assert by["GFC_2008"]["actual_missing"] == ["YOUNG"]
    assert by["COVID_2020"]["actual_return"] is not None


def test_output_is_labelled_unverified_with_its_rule_version() -> None:
    out = em.analyse(build({"AAA": {"MKT": 1.0}}), {"AAA": 1.0}, AS_OF)
    assert out["rule_version"] == "factor-risk-etf-v1"
    assert "UNVERIFIED" in out["status_note"] and out["parameters"]["state"] == "UNVALIDATED"
