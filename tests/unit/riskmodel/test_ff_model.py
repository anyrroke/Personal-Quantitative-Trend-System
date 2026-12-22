"""factor-risk-ff-v1 and the French Data Library parser. Seeded synthetic TEST DATA with known
betas; no network."""

from __future__ import annotations

import random
from datetime import date, timedelta

import pytest

from pqp.market_data.providers.errors import DataFormatError
from pqp.market_data.providers.french import merge, parse_csv
from pqp.riskmodel import ff_model
from pqp.riskmodel.etf_model import Scenario

KEYS = ff_model.KEYS
END = date(2026, 10, 30)


def trading_days(n: int, end: date = END) -> list[date]:
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def build(betas: dict[str, dict[str, float]], n: int = 400, alpha: float = 0.0,
          noise: float = 0.004, seed: int = 7):  # fmt: skip
    rng = random.Random(seed)
    days = trading_days(n)
    ff = {}
    for d in days:
        row = {"MKT_RF": rng.gauss(0.0004, 0.011)}
        for k in KEYS[1:]:
            row[k] = rng.gauss(0.0, 0.005)
        row["RF"] = 0.00018
        ff[d] = row
    prices: dict[str, dict[date, float]] = {}
    for sym, b in betas.items():
        p = 100.0
        series = {days[0]: p}
        for d in days[1:]:
            row = ff[d]
            r = row["RF"] + alpha + sum(b.get(k, 0.0) * row[k] for k in KEYS) + rng.gauss(0, noise)
            p *= 1.0 + r
            series[d] = p
        prices[sym] = series
    return prices, ff


def test_recovers_known_betas_and_t_stats() -> None:
    prices, ff = build({"AAA": {"MKT_RF": 1.3, "SMB": 0.6, "HML": -0.4, "MOM": 0.3}})
    days = ff_model.complete_dates(ff, END)[-253:]
    fit, stats = ff_model.fit_asset("AAA", prices, ff, days)
    assert fit.status == "OK" and fit.observations == 252
    b = dict(zip(KEYS, fit.betas, strict=True))
    assert b["MKT_RF"] == pytest.approx(1.3, abs=0.05)
    assert b["SMB"] == pytest.approx(0.6, abs=0.08)
    assert b["HML"] == pytest.approx(-0.4, abs=0.08)
    assert b["RMW"] == pytest.approx(0.0, abs=0.08)
    assert stats["beta_t"]["MKT_RF"] > 20 and abs(stats["beta_t"]["CMA"]) < 3
    assert fit.r_squared is not None and fit.r_squared > 0.8


def test_alpha_is_annualized() -> None:
    prices, ff = build({"AAA": {"MKT_RF": 1.0}}, alpha=0.0004, noise=0.0005)
    days = ff_model.complete_dates(ff, END)[-253:]
    fit, stats = ff_model.fit_asset("AAA", prices, ff, days)
    assert fit.alpha_annual == pytest.approx(0.0004 * 252, rel=0.1)
    assert stats["alpha_t"] > 5


def test_gaps_in_prices_skip_returns_never_fill() -> None:
    prices, ff = build({"AAA": {"MKT_RF": 1.0}})
    days = ff_model.complete_dates(ff, END)[-253:]
    for d in days[100:110]:
        del prices["AAA"][d]
    fit, _ = ff_model.fit_asset("AAA", prices, ff, days)
    assert fit.observations == 252 - 11  # 10 missing prices remove 11 day-pairs


def test_short_history_is_insufficient() -> None:
    prices, ff = build({"AAA": {"MKT_RF": 1.0}})
    days = ff_model.complete_dates(ff, END)[-253:]
    prices["AAA"] = {d: v for d, v in prices["AAA"].items() if d >= days[-50]}
    fit, _ = ff_model.fit_asset("AAA", prices, ff, days)
    assert fit.status == "INSUFFICIENT_DATA"


def test_analyse_reports_lag_and_decomposes() -> None:
    prices, ff = build({"AAA": {"MKT_RF": 1.2}, "BBB": {"MKT_RF": 0.8, "HML": 0.5}}, noise=0.001)
    out = ff_model.analyse(prices, ff, {"AAA": 1, "BBB": 1}, date(2026, 12, 20))
    assert out["rule_version"] == "factor-risk-ff-v1" and out["status"] == "OK"
    assert out["data_end"] == "2026-10-30" and out["lag_days"] == 51
    assert "FF_DATA_LAG" in out["flags"]
    r = out["risk"]
    assert r["share"]["factor"] + r["share"]["specific"] == pytest.approx(1.0)
    assert r["share"]["sector"] == 0.0
    ex = {f["key"]: f["exposure"] for f in r["factors"]}
    assert ex["MKT_RF"] == pytest.approx(1.0, abs=0.05)
    assert ex["HML"] == pytest.approx(0.25, abs=0.06)
    assert "beta_t" in out["fits"][0]


def test_no_lag_flag_when_current() -> None:
    prices, ff = build({"AAA": {"MKT_RF": 1.0}})
    out = ff_model.analyse(prices, ff, {"AAA": 1}, END + timedelta(days=3))
    assert "FF_DATA_LAG" not in out["flags"]


def test_stress_by_hand() -> None:
    prices, ff = build({"AAA": {"MKT_RF": 1.0}})
    days = sorted(ff)
    sc = Scenario("X", "x", days[10], days[14])
    out = ff_model.stress({"MKT_RF": 2.0, "SMB": 1.0}, {"AAA": 1.0}, prices, ff, [sc])[0]
    span = days[11:15]
    rf = 1.0
    mkt = 1.0
    for d in span:
        rf *= 1 + ff[d]["RF"]
        mkt *= 1 + ff[d]["MKT_RF"] + ff[d]["RF"]
    want = 2 * sum(ff[d]["MKT_RF"] for d in span) + sum(ff[d]["SMB"] for d in span) + rf - 1
    assert out["model_return"] == pytest.approx(want)
    assert out["market_return"] == pytest.approx(mkt - 1)
    assert out["actual_return"] == pytest.approx(
        prices["AAA"][days[14]] / prices["AAA"][days[10]] - 1
    )
    assert out["trading_days"] == 4 and out["missing_factors"] == []


def test_stress_without_factor_data() -> None:
    prices, ff = build({"AAA": {"MKT_RF": 1.0}})
    sc = Scenario("OLD", "old", date(1900, 1, 1), date(1900, 2, 1))
    assert ff_model.stress({}, {"AAA": 1.0}, prices, ff, [sc])[0]["status"] == "NO_DATA"


def report(vol: float, exposures: dict[str, float]) -> dict:
    return {"estimation_window": ["a", "b"], "risk": {"predicted_vol": vol, "factors": [
        {"key": k, "exposure": v} for k, v in exposures.items()]}}  # fmt: skip


def test_cross_check_agrees_and_disagrees() -> None:
    etf = report(0.30, {"MKT": 1.1, "IWM": 0.3, "VLUE": -0.2, "QUAL": 0.05, "MTUM": 0.4})
    ff = report(0.32, {"MKT_RF": 1.15, "SMB": 0.5, "HML": 0.3, "RMW": 0.4, "MOM": 0.2})
    out = ff_model.cross_check(etf, ff)
    v = {s["ff"]: s["verdict"] for s in out["styles"]}
    assert v == {"SMB": "AGREE", "HML": "DISAGREE", "RMW": "NOT_SIGNIFICANT", "MOM": "AGREE"}
    assert out["flags"] == ["CROSS_CHECK_STYLE_DISAGREE"]
    out2 = ff_model.cross_check(report(0.2, {"MKT": 0.8}), report(0.3, {"MKT_RF": 1.2}))
    assert {"CROSS_CHECK_VOL_GAP", "CROSS_CHECK_BETA_GAP"} <= set(out2["flags"])
    assert ff_model.cross_check({}, ff)["status"] == "NOT_AVAILABLE"


# ---- French Data Library parser ------------------------------------------------------------

FIVE = """This file was created by using the 202610 CRSP database.
The Tbill return is the simple daily rate.

,Mkt-RF,SMB,HML,RMW,CMA,RF
20261029,   0.50,    0.10,   -0.20,    0.00,    0.05,    0.02
20261030,  -1.93,    0.38,    1.35,    2.26,    0.98,    0.02

Copyright 2026 Eugene F. Fama and Kenneth R. French
"""
MOM = """Momentum preamble
,Mom
20261029,   0.30
20261030,  -1.09

Copyright 2026
"""


def test_parse_and_merge() -> None:
    five = parse_csv(FIVE, "five")
    mom = parse_csv(MOM, "mom")
    assert five[date(2026, 10, 30)] == pytest.approx(
        {"MKT_RF": -0.0193, "SMB": 0.0038, "HML": 0.0135, "RMW": 0.0226, "CMA": 0.0098,
         "RF": 0.0002})  # fmt: skip
    m = merge(five, {date(2026, 10, 30): mom[date(2026, 10, 30)]})
    assert list(m) == [date(2026, 10, 30)] and m[date(2026, 10, 30)]["MOM"] == pytest.approx(
        -0.0109
    )


def test_malformed_rows_raise() -> None:
    with pytest.raises(DataFormatError):
        parse_csv(FIVE.replace("0.05,    0.02\n", "0.05\n", 1), "five")
    with pytest.raises(DataFormatError):
        parse_csv(FIVE.replace("-1.93", "n/a"), "five")
    with pytest.raises(DataFormatError):
        parse_csv("no table here\n", "five")


def test_provider_downloads_through_the_http_helper() -> None:
    import asyncio
    import io
    import zipfile

    import httpx

    from pqp.market_data.providers.french import FIVE as FIVE_ZIP
    from pqp.market_data.providers.french import MOM as MOM_ZIP
    from pqp.market_data.providers.french import FrenchLibraryProvider

    def zipped(name: str, text: str) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(name, text)
        return buf.getvalue()

    files = {FIVE_ZIP: zipped("five.csv", FIVE), MOM_ZIP: zipped("mom.csv", MOM)}

    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, content=files[name]) if name in files else httpx.Response(404)

    p = FrenchLibraryProvider(transport=httpx.MockTransport(handler))
    data, meta = asyncio.run(p.daily_factors())
    assert sorted(data) == [date(2026, 10, 29), date(2026, 10, 30)]
    assert meta["last"] == "2026-10-30" and data[date(2026, 10, 29)]["MOM"] == pytest.approx(0.003)
    files[FIVE_ZIP] = b"not a zip"
    with pytest.raises(DataFormatError):
        asyncio.run(p.daily_factors())
