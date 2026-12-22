"""Fama-French five factors + momentum risk model `factor-risk-ff-v1`
(docs/project/factor-risk-model-design.md section 9), and its cross-check against the ETF model.

Inputs: adjusted closes per stock as {date: price}, and the French Data Library daily factor
returns as {date: {"MKT_RF", "SMB", "HML", "RMW", "CMA", "MOM", "RF"}} in DECIMALS (the caller
converts the library's percentages). A stock return is taken only between two consecutive
French trading days on which the stock has a price - nothing is filled or interpolated."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from itertools import pairwise
from math import sqrt
from typing import Any

from pqp.riskmodel import etf_model
from pqp.riskmodel.etf_model import (
    MIN_OBS,
    SCENARIOS,
    TRADING_DAYS,
    WINDOW,
    AssetFit,
    Factor,
    FactorModel,
    Prices,
    Scenario,
    decompose,
    normalize_weights,
)
from pqp.riskmodel.linalg import SingularMatrixError, covariance, dot, mean, solve

RULE_VERSION = "factor-risk-ff-v1"
STATUS_NOTE = "UNVERIFIED: research only, parameters UNVALIDATED, not investment advice"
LAG_FLAG_DAYS = 10
VOL_GAP = 0.25
BETA_GAP = 0.25
SIGN_MIN = 0.10

FACTORS: tuple[Factor, ...] = (
    Factor("MKT_RF", "市场超额", "MARKET", "Mkt-RF"),
    Factor("SMB", "规模(小减大)", "STYLE", "SMB"),
    Factor("HML", "价值(高减低)", "STYLE", "HML"),
    Factor("RMW", "盈利(强减弱)", "STYLE", "RMW"),
    Factor("CMA", "投资(保守减激进)", "STYLE", "CMA"),
    Factor("MOM", "动量", "STYLE", "MOM"),
)
KEYS = tuple(f.key for f in FACTORS)
STYLE_PAIRS: tuple[tuple[str, str], ...] = (
    ("SMB", "IWM"), ("HML", "VLUE"), ("RMW", "QUAL"), ("MOM", "MTUM"),
)  # fmt: skip

FFData = Mapping[date, Mapping[str, float]]


def complete_dates(ff: FFData, as_of: date) -> list[date]:
    """French trading days <= as_of on which every factor and RF are present."""
    need = (*KEYS, "RF")
    return sorted(d for d, row in ff.items()
                  if d <= as_of and all(row.get(k) is not None for k in need))  # fmt: skip


def _inverse(a: list[list[float]]) -> list[list[float]]:
    n = len(a)
    cols = [solve(a, [1.0 if i == j else 0.0 for i in range(n)]) for j in range(n)]
    return [[cols[j][i] for j in range(n)] for i in range(n)]


def fit_asset(symbol: str, prices: Prices, ff: FFData, window: Sequence[date],
              min_obs: int = MIN_OBS) -> tuple[AssetFit, dict[str, Any]]:  # fmt: skip
    """OLS of daily excess returns on the six factors. Returns the fit and t-statistics."""
    p = {d: v for d, v in prices.get(symbol, {}).items() if v is not None and v > 0}
    y: list[float] = []
    rows: list[list[float]] = []
    used: list[date] = []
    for prev, d in pairwise(window):
        if prev in p and d in p:
            row = ff[d]
            y.append(p[d] / p[prev] - 1.0 - row["RF"])
            rows.append([1.0, *(row[k] for k in KEYS)])
            used.append(d)
    n = len(y)
    if n == 0:
        return AssetFit(symbol, "NO_DATA", 0), {}
    if n < min_obs:
        return AssetFit(symbol, "INSUFFICIENT_DATA", n, first=used[0], last=used[-1]), {}
    k = len(rows[0])
    xtx = [[sum(r[i] * r[j] for r in rows) for j in range(k)] for i in range(k)]
    xty = [sum(r[i] * v for r, v in zip(rows, y, strict=True)) for i in range(k)]
    try:
        coef = solve(xtx, xty)
        inv = _inverse(xtx)
    except SingularMatrixError:
        return AssetFit(symbol, "SINGULAR", n, first=used[0], last=used[-1]), {}
    resid = [v - dot(coef, r) for v, r in zip(y, rows, strict=True)]
    sse = sum(e * e for e in resid)
    my = mean(y)
    sst = sum((v - my) ** 2 for v in y)
    dof = max(n - k, 1)
    s2 = sse / dof
    se = [sqrt(max(s2 * inv[i][i], 0.0)) for i in range(k)]
    t = [c / e if e > 0 else None for c, e in zip(coef, se, strict=True)]
    fit = AssetFit(symbol, "OK", n, coef[0] * TRADING_DAYS, tuple(coef[1:]),
                   1.0 - sse / sst if sst > 0 else None, s2 * TRADING_DAYS,
                   used[0], used[-1])  # fmt: skip
    return fit, {"alpha_t": t[0], "beta_t": dict(zip(KEYS, t[1:], strict=True))}


def estimate(prices: Prices, ff: FFData, symbols: Sequence[str], as_of: date,
             window: int = WINDOW) -> tuple[FactorModel, dict[str, dict[str, Any]]]:  # fmt: skip
    dates = complete_dates(ff, as_of)[-(window + 1) :]
    if len(dates) - 1 < MIN_OBS:
        return FactorModel(FACTORS, tuple(dates), [], {}, (), ["FF_HISTORY_TOO_SHORT"]), {}
    cols = [[ff[d][k] for d in dates[1:]] for k in KEYS]
    cov = [[v * TRADING_DAYS for v in row] for row in covariance(cols)]
    fits: dict[str, AssetFit] = {}
    stats: dict[str, dict[str, Any]] = {}
    for s in symbols:
        fits[s], stats[s] = fit_asset(s, prices, ff, dates)
    return FactorModel(FACTORS, tuple(dates), cov, fits), stats


def stress(exposure: Mapping[str, float], weights: Mapping[str, float], prices: Prices,
           ff: FFData,
           scenarios: Sequence[Scenario] = SCENARIOS) -> list[dict[str, Any]]:  # fmt: skip
    """Linear replay: sum_k exposure_k * (sum of the factor's daily returns in the scenario)
    plus the compounded risk-free return. No alpha, no specific risk."""
    out: list[dict[str, Any]] = []
    for sc in scenarios:
        days = [d for d in complete_dates(ff, sc.end) if d > sc.start]
        if not days:
            out.append({"key": sc.key, "label": sc.label, "start": sc.start.isoformat(),
                        "end": sc.end.isoformat(), "status": "NO_DATA", "model_return": None,
                        "market_return": None, "actual_return": None, "actual_missing": [],
                        "missing_factors": list(KEYS), "missing_exposure_share": 1.0})  # fmt: skip
            continue
        shocks = {k: sum(ff[d][k] for d in days) for k in KEYS}
        rf = 1.0
        mkt = 1.0
        for d in days:
            rf *= 1.0 + ff[d]["RF"]
            mkt *= 1.0 + ff[d]["MKT_RF"] + ff[d]["RF"]
        pnl = sum(exposure.get(k, 0.0) * v for k, v in shocks.items()) + (rf - 1.0)
        actual_parts = {
            s: etf_model._period_return(etf_model._valid(prices.get(s, {})), sc) for s in weights
        }
        actual = (sum(weights[s] * r for s, r in actual_parts.items() if r is not None)
                  if all(r is not None for r in actual_parts.values()) else None)  # fmt: skip
        out.append({
            "key": sc.key, "label": sc.label, "start": sc.start.isoformat(),
            "end": sc.end.isoformat(), "status": "OK", "model_return": pnl,
            "market_return": mkt - 1.0, "missing_factors": [], "missing_exposure_share": 0.0,
            "actual_return": actual,
            "actual_missing": sorted(s for s, r in actual_parts.items() if r is None),
            "shocks": shocks, "trading_days": len(days),
        })  # fmt: skip
    return out


def analyse(prices: Prices, ff: FFData, weights: Mapping[str, float],
            as_of: date) -> dict[str, Any]:  # fmt: skip
    """The full Fama-French risk report for a long-only portfolio."""
    w = normalize_weights(weights)
    base: dict[str, Any] = {
        "rule_version": RULE_VERSION, "status_note": STATUS_NOTE, "model": "fama_french",
        "parameters": {"window": WINDOW, "min_obs": MIN_OBS, "estimator": "OLS",
                       "state": "UNVALIDATED"},
    }  # fmt: skip
    all_days = complete_dates(ff, as_of)
    if not all_days:
        return base | {"status": "INSUFFICIENT_DATA", "flags": ["FF_DATA_MISSING"]}
    data_end = all_days[-1]
    lag = (as_of - data_end).days
    base |= {"data_end": data_end.isoformat(), "lag_days": lag}
    lag_flags = ["FF_DATA_LAG"] if lag > LAG_FLAG_DAYS else []
    model, stats = estimate(prices, ff, list(w), as_of)
    if not model.fits:
        return base | {"status": "INSUFFICIENT_DATA", "flags": [*model.flags, *lag_flags]}
    risk = decompose(model, w, prices)
    fits = []
    for s in w:
        f = model.fits[s].as_dict(model.factors) | stats.get(s, {})
        fits.append(f)
    if risk.get("status") == "INSUFFICIENT_DATA":
        return base | {"status": "INSUFFICIENT_DATA", "flags": [*risk["flags"], *lag_flags],
                       "fits": fits}  # fmt: skip
    used = risk["weights"]
    exposure = etf_model.portfolio_exposure(model, used)
    return base | {
        "status": risk["status"],
        "estimation_window": [model.dates[0].isoformat(), model.dates[-1].isoformat()],
        "observations": len(model.dates) - 1,
        "risk": risk,
        "stress": stress(exposure, used, prices, ff),
        "fits": fits,
        "flags": [*model.flags, *risk["flags"], *lag_flags],
    }


def _exposures(report: Mapping[str, Any]) -> dict[str, float]:
    risk = report.get("risk") or {}
    return {f["key"]: f["exposure"] for f in risk.get("factors", [])}


def cross_check(etf: Mapping[str, Any], ff: Mapping[str, Any]) -> dict[str, Any]:
    """Do the two models tell the same story? Volatility, market beta and four style signs."""
    er, fr = etf.get("risk"), ff.get("risk")
    if not er or not fr:
        return {"status": "NOT_AVAILABLE", "flags": [], "items": []}
    ee, fe = _exposures(etf), _exposures(ff)
    flags: list[str] = []
    ev, fv = er["predicted_vol"], fr["predicted_vol"]
    vol_gap = (fv / ev - 1.0) if ev else None
    if vol_gap is not None and abs(vol_gap) > VOL_GAP:
        flags.append("CROSS_CHECK_VOL_GAP")
    eb, fb = ee.get("MKT"), fe.get("MKT_RF")
    beta_gap = (fb - eb) if eb is not None and fb is not None else None
    if beta_gap is not None and abs(beta_gap) > BETA_GAP:
        flags.append("CROSS_CHECK_BETA_GAP")
    styles = []
    for fk, ek in STYLE_PAIRS:
        a, b = fe.get(fk), ee.get(ek)
        if a is None or b is None:
            verdict = "NOT_AVAILABLE"
        elif abs(a) < SIGN_MIN or abs(b) < SIGN_MIN:
            verdict = "NOT_SIGNIFICANT"
        else:
            verdict = "AGREE" if (a > 0) == (b > 0) else "DISAGREE"
        styles.append({"ff": fk, "etf": ek, "ff_exposure": a, "etf_exposure": b,
                       "verdict": verdict})  # fmt: skip
    if any(s["verdict"] == "DISAGREE" for s in styles):
        flags.append("CROSS_CHECK_STYLE_DISAGREE")
    return {
        "status": "OK",
        "windows": {"etf": etf.get("estimation_window"), "ff": ff.get("estimation_window")},
        "predicted_vol": {"etf": ev, "ff": fv, "relative_gap": vol_gap},
        "market_beta": {"etf": eb, "ff": fb, "gap": beta_gap},
        "styles": styles,
        "thresholds": {"vol_gap": VOL_GAP, "beta_gap": BETA_GAP, "sign_min": SIGN_MIN},
        "flags": flags,
    }


__all__ = ["FACTORS", "RULE_VERSION", "analyse", "complete_dates", "cross_check", "estimate",
           "fit_asset", "stress"]  # fmt: skip
