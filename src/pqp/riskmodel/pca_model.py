"""Statistical (PCA) factor risk model `factor-risk-pca-v1`
(docs/project/factor-risk-model-design.md section 10), and the three-model comparison.

Sample: the factor ETFs plus the portfolio stocks priced on every date of the window. Returns are
standardized and the correlation matrix is decomposed; the factors kept are the eigenvalues
above the Marchenko-Pastur noise edge. No historical stress replay: components estimated on the
last year are not the same factors in another period."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from itertools import pairwise
from math import sqrt
from typing import Any

from pqp.riskmodel.etf_model import (
    FACTOR_ETFS,
    MARKET,
    MIN_OBS,
    TRADING_DAYS,
    WINDOW,
    AssetFit,
    Factor,
    FactorModel,
    Prices,
    _valid,
    decompose,
    normalize_weights,
)
from pqp.riskmodel.linalg import SingularMatrixError, covariance, dot, eigh, mean, solve

RULE_VERSION = "factor-risk-pca-v1"
STATUS_NOTE = "UNVERIFIED: research only, parameters UNVALIDATED, not investment advice"
MAX_K = 6
TOP_LOADINGS = 5
PC1_MIN_CORR = 0.80
SPAN_MIN = 0.50
VOL_GAP = 0.25


def _corr(a: Sequence[float], b: Sequence[float]) -> float | None:
    ma, mb = mean(a), mean(b)
    da = [x - ma for x in a]
    db = [x - mb for x in b]
    sa = sqrt(sum(x * x for x in da))
    sb = sqrt(sum(x * x for x in db))
    return dot(da, db) / (sa * sb) if sa > 0 and sb > 0 else None


def window_dates(prices: Prices, series: Sequence[str], as_of: date,
                 window: int = WINDOW) -> list[date]:  # fmt: skip
    """The last `window + 1` dates <= as_of on which every series in `series` has a price."""
    sets = [set(_valid(prices.get(s, {}))) for s in series]
    if not sets or any(not x for x in sets):
        return []
    common = sorted(d for d in set.intersection(*sets) if d <= as_of)
    return common[-(window + 1) :]


def _ols(y: Sequence[float], rows: Sequence[Sequence[float]]) -> tuple[list[float], float, float]:
    """Coefficients (intercept first), residual variance (per observation), R squared."""
    k = len(rows[0])
    xtx = [[sum(r[i] * r[j] for r in rows) for j in range(k)] for i in range(k)]
    xty = [sum(r[i] * v for r, v in zip(rows, y, strict=True)) for i in range(k)]
    coef = solve(xtx, xty)
    resid = [v - dot(coef, r) for v, r in zip(y, rows, strict=True)]
    sse = sum(e * e for e in resid)
    my = mean(y)
    sst = sum((v - my) ** 2 for v in y)
    return coef, sse / max(len(y) - k, 1), (1.0 - sse / sst) if sst > 0 else 0.0


def fit_asset(symbol: str, prices: Prices, dates: Sequence[date],
              factor_returns: Mapping[date, Sequence[float]]) -> AssetFit:  # fmt: skip
    """OLS of the stock's daily return on the PCA factor returns, on the window's day pairs where
    the stock has both prices (never filled)."""
    p = _valid(prices.get(symbol, {}))
    y: list[float] = []
    rows: list[list[float]] = []
    used: list[date] = []
    for a, b in pairwise(dates):
        if a in p and b in p:
            y.append(p[b] / p[a] - 1.0)
            rows.append([1.0, *factor_returns[b]])
            used.append(b)
    n = len(y)
    if n == 0:
        return AssetFit(symbol, "NO_DATA", 0)
    if n < MIN_OBS:
        return AssetFit(symbol, "INSUFFICIENT_DATA", n, first=used[0], last=used[-1])
    try:
        coef, s2, r2 = _ols(y, rows)
    except SingularMatrixError:
        return AssetFit(symbol, "SINGULAR", n, first=used[0], last=used[-1])
    return AssetFit(symbol, "OK", n, coef[0] * TRADING_DAYS, tuple(coef[1:]), r2,
                    s2 * TRADING_DAYS, used[0], used[-1])  # fmt: skip


def estimate(prices: Prices, symbols: Sequence[str],
             as_of: date) -> tuple[FactorModel, dict[str, Any]]:  # fmt: skip
    etfs = [t for t in FACTOR_ETFS if _valid(prices.get(t, {}))]
    if MARKET not in etfs:
        return FactorModel((), (), [], {}, (MARKET,), ["MARKET_ETF_MISSING"]), {}
    dates = window_dates(prices, etfs, as_of)
    if len(dates) - 1 < MIN_OBS:
        return FactorModel((), tuple(dates), [], {}, (), ["PCA_HISTORY_TOO_SHORT"]), {}
    have = {s: _valid(prices.get(s, {})) for s in symbols}
    stocks = [s for s in symbols if s not in etfs and all(d in have[s] for d in dates)]
    universe = [*etfs, *stocks]
    raw: dict[str, list[float]] = {}
    for s in universe:
        p = _valid(prices[s])
        raw[s] = [p[b] / p[a] - 1.0 for a, b in pairwise(dates)]
    z: dict[str, list[float]] = {}
    for s, r in raw.items():
        mu = mean(r)
        sd = sqrt(sum((v - mu) ** 2 for v in r) / (len(r) - 1))
        if sd > 0:
            z[s] = [(v - mu) / sd for v in r]
    names = list(z)
    n_obs, n_ser = len(dates) - 1, len(names)
    corr = covariance([z[s] for s in names])
    values, vectors = eigh(corr)
    lam_plus = (1.0 + sqrt(n_ser / n_obs)) ** 2
    k = max(1, min(MAX_K, sum(1 for v in values if v > lam_plus)))
    spy = raw[MARKET]
    f_cols: list[list[float]] = []
    loadings: list[list[float]] = []
    for j in range(k):
        vec = [vectors[i][j] for i in range(n_ser)]
        f = [sum(z[names[i]][t] * vec[i] for i in range(n_ser)) for t in range(n_obs)]
        if j == 0:
            flip = (_corr(f, spy) or 0.0) < 0
        else:
            big = max(range(n_ser), key=lambda i, v=vec: abs(v[i]))  # type: ignore[misc]
            flip = vec[big] < 0
        if flip:
            vec = [-x for x in vec]
            f = [-x for x in f]
        f_cols.append(f)
        loadings.append(vec)
    factors = tuple(Factor(f"PC{j + 1}", f"主成分 {j + 1}", "STATISTICAL", "") for j in range(k))
    cov = [[v * TRADING_DAYS for v in row] for row in covariance(f_cols)]
    by_date = {dates[t + 1]: [f_cols[j][t] for j in range(k)] for t in range(n_obs)}
    fits = {s: fit_asset(s, prices, dates, by_date) for s in symbols}
    components = []
    flags: list[str] = []
    for j in range(k):
        etf_corr = {t: _corr(f_cols[j], raw[t]) for t in etfs}
        best = max(etf_corr, key=lambda t: abs(etf_corr[t] or 0.0))
        best_abs = abs(etf_corr[best] or 0.0)
        order = sorted(range(n_ser), key=lambda i: -abs(loadings[j][i]))[:TOP_LOADINGS]
        spy_corr = _corr(f_cols[j], spy)
        components.append({
            "key": f"PC{j + 1}", "eigenvalue": values[j], "explained": values[j] / n_ser,
            "spy_corr": spy_corr, "best_etf": best, "best_etf_corr": etf_corr[best],
            "spanned_by_etfs": best_abs >= SPAN_MIN,
            "top_loadings": [{"series": names[i], "loading": loadings[j][i]} for i in order],
        })  # fmt: skip
        if j == 0 and (spy_corr or 0.0) < PC1_MIN_CORR:
            flags.append("PC1_NOT_MARKET")
        if best_abs < SPAN_MIN:
            flags.append("PCA_FACTOR_NOT_SPANNED_BY_ETFS")
    info = {
        "universe": names, "universe_etfs": etfs, "universe_stocks": stocks,
        "observations": n_obs, "series": n_ser, "lambda_plus": lam_plus, "k": k,
        "eigenvalues": values[:10], "explained_by_k": sum(values[:k]) / n_ser,
        "components": components,
    }  # fmt: skip
    return FactorModel(factors, tuple(dates), cov, fits, (), list(dict.fromkeys(flags))), info


def analyse(prices: Prices, weights: Mapping[str, float], as_of: date) -> dict[str, Any]:
    """The full PCA risk report for a long-only portfolio (no stress replay, see module doc)."""
    w = normalize_weights(weights)
    base: dict[str, Any] = {
        "rule_version": RULE_VERSION, "status_note": STATUS_NOTE, "model": "pca",
        "parameters": {"window": WINDOW, "min_obs": MIN_OBS, "max_k": MAX_K,
                       "k_rule": "eigenvalues above the Marchenko-Pastur edge",
                       "state": "UNVALIDATED"},
        "stress": [], "stress_note": "NOT_APPLICABLE_STATISTICAL_FACTORS",
    }  # fmt: skip
    model, info = estimate(prices, list(w), as_of)
    if not model.fits:
        return base | {"status": "INSUFFICIENT_DATA", "flags": model.flags,
                       "missing_etfs": list(model.missing_etfs)}  # fmt: skip
    risk = decompose(model, w, prices)
    fits = [model.fits[s].as_dict(model.factors) for s in w]
    if risk.get("status") == "INSUFFICIENT_DATA":
        return base | {"status": "INSUFFICIENT_DATA", "flags": [*model.flags, *risk["flags"]],
                       "fits": fits, "pca": info}  # fmt: skip
    return base | {
        "status": risk["status"],
        "estimation_window": [model.dates[0].isoformat(), model.dates[-1].isoformat()],
        "observations": len(model.dates) - 1,
        "risk": risk,
        "fits": fits,
        "pca": info,
        "flags": [*model.flags, *risk["flags"]],
    }


def compare(reports: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Side-by-side of the models run on the same portfolio and prices."""
    rows: list[dict[str, Any]] = []
    for name, rep in reports.items():
        r = rep.get("risk") or {}
        share = r.get("share") or {}
        rows.append({
            "model": name, "rule_version": rep.get("rule_version"), "status": rep.get("status"),
            "window": rep.get("estimation_window"), "predicted_vol": r.get("predicted_vol"),
            "realized_vol": r.get("realized_vol"), "factor_share": share.get("factor"),
            "specific_share": share.get("specific"),
        })  # fmt: skip
    flags: list[str] = []
    by = {row["model"]: row for row in rows}
    e, p = by.get("etf", {}).get("predicted_vol"), by.get("pca", {}).get("predicted_vol")
    gap = (p / e - 1.0) if e and p is not None else None
    if gap is not None and abs(gap) > VOL_GAP:
        flags.append("CROSS_CHECK_VOL_GAP")
    return {"models": rows, "pca_vs_etf_vol_gap": gap, "thresholds": {"vol_gap": VOL_GAP},
            "flags": flags}  # fmt: skip


__all__ = ["RULE_VERSION", "analyse", "compare", "estimate", "fit_asset", "window_dates"]
