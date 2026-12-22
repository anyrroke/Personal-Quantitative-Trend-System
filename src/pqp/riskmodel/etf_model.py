"""ETF factor risk model `factor-risk-etf-v1` (docs/project/factor-risk-model-design.md).

Input: adjusted closes (split + dividend) per symbol, as {date: price}. Every return is computed
from price levels on dates that ALL series involved have, so no return is interpolated, filled
or spans different gaps for different series. Nothing here fetches data."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from itertools import pairwise
from math import isfinite, sqrt
from typing import Any

from pqp.riskmodel.linalg import SingularMatrixError, covariance, dot, mat_vec, mean, solve

RULE_VERSION = "factor-risk-etf-v1"
STATUS_NOTE = "UNVERIFIED: research only, parameters UNVALIDATED, not investment advice"
TRADING_DAYS = 252
WINDOW = 252  # return observations used for estimation
MIN_OBS = 126  # fewer -> the asset is INSUFFICIENT_DATA
KAPPA = 0.10  # ridge strength on the standardized spread factors
REALIZED_GAP = 0.30  # |predicted / realized - 1| above this -> MODEL_VS_REALIZED_GAP
EDGE_DAYS = 7  # a scenario endpoint may be at most this many calendar days from the boundary

MARKET = "SPY"
SECTORS: dict[str, str] = {
    "XLK": "科技", "XLF": "金融", "XLE": "能源", "XLV": "医疗", "XLI": "工业",
    "XLY": "可选消费", "XLP": "必选消费", "XLU": "公用事业", "XLB": "材料", "XLRE": "地产",
    "XLC": "通信",
}  # fmt: skip
STYLES: dict[str, str] = {
    "MTUM": "动量", "VLUE": "价值", "QUAL": "质量", "USMV": "低波动", "IWM": "小盘",
}  # fmt: skip
FACTOR_ETFS: tuple[str, ...] = (MARKET, *SECTORS, *STYLES)


@dataclass(frozen=True)
class Scenario:
    key: str
    label: str
    start: date
    end: date


SCENARIOS: tuple[Scenario, ...] = (
    Scenario("GFC_2008", "2008 金融危机", date(2008, 9, 1), date(2009, 3, 9)),
    Scenario("Q4_2018", "2018 四季度加息下跌", date(2018, 10, 1), date(2018, 12, 24)),
    Scenario("COVID_2020", "2020 新冠暴跌", date(2020, 2, 19), date(2020, 3, 23)),
    Scenario("RATES_2022", "2022 加息熊市", date(2022, 1, 3), date(2022, 10, 12)),
)

Prices = Mapping[str, Mapping[date, float]]


@dataclass(frozen=True)
class Factor:
    key: str  # "MKT" or the ETF ticker of a spread factor
    label: str
    group: str  # MARKET / SECTOR / STYLE
    etf: str


FACTORS: tuple[Factor, ...] = (
    Factor("MKT", "大盘", "MARKET", MARKET),
    *(Factor(t, lab, "SECTOR", t) for t, lab in SECTORS.items()),
    *(Factor(t, lab, "STYLE", t) for t, lab in STYLES.items()),
)


def _valid(p: Mapping[date, float]) -> dict[date, float]:
    return {d: float(v) for d, v in p.items() if v is not None and isfinite(v) and v > 0}


def _ret(p: Mapping[date, float], d0: date, d1: date) -> float:
    return p[d1] / p[d0] - 1.0


def factor_row(prices: Prices, factors: Sequence[Factor], d0: date, d1: date) -> list[float]:
    """Factor returns between two dates: MKT = SPY, spread = ETF - SPY."""
    m = _ret(prices[MARKET], d0, d1)
    return [m if f.key == "MKT" else _ret(prices[f.etf], d0, d1) - m for f in factors]


@dataclass(frozen=True)
class AssetFit:
    symbol: str
    status: str  # OK / INSUFFICIENT_DATA / NO_DATA / SINGULAR
    observations: int
    alpha_annual: float | None = None
    betas: tuple[float, ...] = ()
    r_squared: float | None = None
    specific_var: float | None = None  # annualized
    first: date | None = None
    last: date | None = None

    def as_dict(self, factors: Sequence[Factor]) -> dict[str, Any]:
        return {
            "symbol": self.symbol, "status": self.status, "observations": self.observations,
            "alpha_annual": self.alpha_annual, "r_squared": self.r_squared,
            "specific_vol": sqrt(self.specific_var) if self.specific_var is not None else None,
            "betas": {f.key: b for f, b in zip(factors, self.betas, strict=False)},
            "window": [self.first.isoformat() if self.first else None,
                       self.last.isoformat() if self.last else None],
        }  # fmt: skip


def fit_asset(symbol: str, prices: Prices, factors: Sequence[Factor], window_dates: Sequence[date],
              kappa: float = KAPPA, min_obs: int = MIN_OBS) -> AssetFit:  # fmt: skip
    p = _valid(prices.get(symbol, {}))
    dates = [d for d in window_dates if d in p]
    n = len(dates) - 1
    if n <= 0:
        return AssetFit(symbol, "NO_DATA", 0)
    if n < min_obs:
        return AssetFit(symbol, "INSUFFICIENT_DATA", n, first=dates[0], last=dates[-1])
    y = [_ret(p, a, b) for a, b in pairwise(dates)]
    fx = [factor_row(prices, factors, a, b) for a, b in pairwise(dates)]
    k = len(factors)
    rows = [[1.0, *r] for r in fx]
    p_dim = k + 1
    xtx = [[sum(r[i] * r[j] for r in rows) for j in range(p_dim)] for i in range(p_dim)]
    xty = [sum(r[i] * v for r, v in zip(rows, y, strict=True)) for i in range(p_dim)]
    for j, f in enumerate(factors, start=1):
        if f.key != "MKT":  # intercept and market are not penalized
            col = [r[j] for r in rows]
            mu = mean(col)
            var = sum((v - mu) ** 2 for v in col) / max(n - 1, 1)
            xtx[j][j] += kappa * n * var
    try:
        coef = solve(xtx, xty)
    except SingularMatrixError:
        return AssetFit(symbol, "SINGULAR", n, first=dates[0], last=dates[-1])
    fitted = [dot(coef, r) for r in rows]
    resid = [v - f for v, f in zip(y, fitted, strict=True)]
    sse = sum(e * e for e in resid)
    my = mean(y)
    sst = sum((v - my) ** 2 for v in y)
    dof = max(n - p_dim, 1)
    return AssetFit(symbol, "OK", n, coef[0] * TRADING_DAYS, tuple(coef[1:]),
                    1.0 - sse / sst if sst > 0 else None, sse / dof * TRADING_DAYS,
                    dates[0], dates[-1])  # fmt: skip


def estimation_dates(prices: Prices, as_of: date, window: int = WINDOW) -> list[date]:
    """The last `window + 1` dates <= as_of on which every factor ETF has a price."""
    sets = [set(_valid(prices.get(t, {}))) for t in FACTOR_ETFS]
    if not sets or any(not s for s in sets):
        return []
    common = sorted(d for d in set.intersection(*sets) if d <= as_of)
    return common[-(window + 1) :]


@dataclass
class FactorModel:
    factors: tuple[Factor, ...]
    dates: tuple[date, ...]
    factor_cov: list[list[float]]  # annualized
    fits: dict[str, AssetFit]
    missing_etfs: tuple[str, ...] = ()
    flags: list[str] = field(default_factory=list)


def estimate(prices: Prices, symbols: Sequence[str], as_of: date,
             window: int = WINDOW) -> FactorModel:  # fmt: skip
    missing = tuple(t for t in FACTOR_ETFS if not _valid(prices.get(t, {})))
    if missing:
        return FactorModel(FACTORS, (), [], {}, missing, ["FACTOR_ETF_DATA_MISSING"])
    dates = estimation_dates(prices, as_of, window)
    if len(dates) - 1 < MIN_OBS:
        return FactorModel(FACTORS, tuple(dates), [], {}, (), ["FACTOR_HISTORY_TOO_SHORT"])
    rows = [factor_row(prices, FACTORS, a, b) for a, b in pairwise(dates)]
    cols = [[r[j] for r in rows] for j in range(len(FACTORS))]
    cov = [[v * TRADING_DAYS for v in row] for row in covariance(cols)]
    fits = {s: fit_asset(s, prices, FACTORS, dates) for s in symbols}
    return FactorModel(FACTORS, tuple(dates), cov, fits)


# ---- risk decomposition ----------------------------------------------------------------------


def _asset_cov(model: FactorModel, syms: Sequence[str]) -> list[list[float]]:
    """Sigma = B F B' + D for the given (fitted) assets."""
    out: list[list[float]] = []
    fb = {s: mat_vec(model.factor_cov, model.fits[s].betas) for s in syms}
    for i in syms:
        row = []
        for j in syms:
            v = dot(model.fits[i].betas, fb[j])
            if i == j:
                v += model.fits[i].specific_var or 0.0
            row.append(v)
        out.append(row)
    return out


def realized_vol(prices: Prices, weights: Mapping[str, float],
                 dates: Sequence[date]) -> tuple[float | None, int]:  # fmt: skip
    """Annualized volatility of the constant-weight portfolio on the estimation dates."""
    ps = {s: _valid(prices.get(s, {})) for s in weights}
    ds = [d for d in dates if all(d in p for p in ps.values())]
    if len(ds) - 1 < MIN_OBS:
        return None, max(len(ds) - 1, 0)
    rets = [sum(w * _ret(ps[s], a, b) for s, w in weights.items())
            for a, b in pairwise(ds)]  # fmt: skip
    mu = mean(rets)
    var = sum((r - mu) ** 2 for r in rets) / (len(rets) - 1)
    return sqrt(var * TRADING_DAYS), len(rets)


def normalize_weights(weights: Mapping[str, float]) -> dict[str, float]:
    total = sum(weights.values())
    if total <= 0 or any(w <= 0 or not isfinite(w) for w in weights.values()):
        raise ValueError("weights must be positive and finite")
    return {s: w / total for s, w in weights.items()}


def decompose(model: FactorModel, weights: Mapping[str, float],
              prices: Prices) -> dict[str, Any]:  # fmt: skip
    """Factor / specific variance, contributions by factor, group and asset. Assets without an
    OK fit are excluded and named; the remaining weights are re-normalized (flagged)."""
    flags: list[str] = []
    used = {s: w for s, w in weights.items() if s in model.fits and model.fits[s].status == "OK"}
    excluded = sorted(set(weights) - set(used))
    if not used:
        return {"status": "INSUFFICIENT_DATA", "excluded": excluded, "flags": ["NO_ASSET_FITTED"]}
    if excluded:
        flags.append("ASSETS_EXCLUDED_WEIGHTS_RENORMALIZED")
    w = normalize_weights(used)
    syms = list(w)
    k = len(model.factors)
    x = [sum(w[s] * model.fits[s].betas[j] for s in syms) for j in range(k)]
    fx = mat_vec(model.factor_cov, x)
    factor_var = dot(x, fx)
    specific_var = sum(w[s] ** 2 * (model.fits[s].specific_var or 0.0) for s in syms)
    total = factor_var + specific_var
    contrib = [x[j] * fx[j] for j in range(k)]
    groups: dict[str, float] = {"MARKET": 0.0, "SECTOR": 0.0, "STYLE": 0.0}
    for f, c in zip(model.factors, contrib, strict=True):
        groups[f.group] = groups.get(f.group, 0.0) + c  # e.g. STATISTICAL for PCA
    sigma = _asset_cov(model, syms)
    wv = [w[s] for s in syms]
    sw = mat_vec(sigma, wv)
    vol = sqrt(total) if total > 0 else 0.0
    real, real_n = realized_vol(prices, w, model.dates)
    if real is not None and real > 0 and abs(vol / real - 1.0) > REALIZED_GAP:
        flags.append("MODEL_VS_REALIZED_GAP")

    def share(v: float) -> float | None:
        return v / total if total > 0 else None

    return {
        "status": "PARTIAL" if excluded else "OK",
        "weights": w,
        "excluded": excluded,
        "predicted_vol": vol,
        "factor_vol": sqrt(factor_var) if factor_var > 0 else 0.0,
        "specific_vol": sqrt(specific_var),
        "realized_vol": real,
        "realized_observations": real_n,
        "share": {"factor": share(factor_var), "specific": share(specific_var),
                  **{g.lower(): share(v) for g, v in groups.items()}},
        "factors": [
            {"key": f.key, "label": f.label, "group": f.group, "exposure": x[j],
             "factor_vol": sqrt(model.factor_cov[j][j]), "contribution": contrib[j],
             "share": share(contrib[j])}
            for j, f in enumerate(model.factors)
        ],
        "assets": [
            {"symbol": s, "weight": w[s], "beta_market": model.fits[s].betas[0],
             "contribution": w[s] * sw[i], "share": share(w[s] * sw[i]),
             "r_squared": model.fits[s].r_squared}
            for i, s in enumerate(syms)
        ],
        "flags": flags,
    }  # fmt: skip


# ---- stress tests ------------------------------------------------------------------------------


def _edge(p: Mapping[date, float], start: date, end: date) -> tuple[date, date] | None:
    """First price on/after start and last on/before end, each within EDGE_DAYS."""
    after = [d for d in p if start <= d <= start + timedelta(days=EDGE_DAYS)]
    before = [d for d in p if end - timedelta(days=EDGE_DAYS) <= d <= end]
    if not after or not before:
        return None
    a, b = min(after), max(before)
    return (a, b) if a < b else None


def _period_return(p: Mapping[date, float], sc: Scenario) -> float | None:
    e = _edge(p, sc.start, sc.end)
    return None if e is None else _ret(p, *e)


def stress(model: FactorModel, exposure: Mapping[str, float], weights: Mapping[str, float],
           prices: Prices, scenarios: Sequence[Scenario] = SCENARIOS
           ) -> list[dict[str, Any]]:  # fmt: skip
    """Historical factor replay: model P&L = sum_k exposure_k * shock_k (no alpha, no specific).
    A factor whose ETF did not trade over the whole scenario is missing, never substituted."""
    out = []
    for sc in scenarios:
        mkt = _period_return(_valid(prices.get(MARKET, {})), sc)
        shocks: dict[str, float] = {}
        missing: list[str] = []
        for f in model.factors:
            if f.key == "MKT":
                if mkt is not None:
                    shocks["MKT"] = mkt
                else:
                    missing.append("MKT")
                continue
            r = _period_return(_valid(prices.get(f.etf, {})), sc)
            if r is None or mkt is None:
                missing.append(f.key)
            else:
                shocks[f.key] = r - mkt
        pnl = sum(exposure.get(k, 0.0) * v for k, v in shocks.items())
        missing_abs = sum(abs(exposure.get(k, 0.0)) for k in missing if k != "MKT")
        all_abs = sum(abs(exposure.get(f.key, 0.0)) for f in model.factors if f.key != "MKT")
        actual_parts = {s: _period_return(_valid(prices.get(s, {})), sc) for s in weights}
        actual = (sum(weights[s] * r for s, r in actual_parts.items() if r is not None)
                  if all(r is not None for r in actual_parts.values()) else None)  # fmt: skip
        status = "NO_DATA" if "MKT" in missing else "PARTIAL" if missing else "OK"
        out.append({
            "key": sc.key, "label": sc.label, "start": sc.start.isoformat(),
            "end": sc.end.isoformat(), "status": status,
            "model_return": pnl if status != "NO_DATA" else None,
            "market_return": mkt, "missing_factors": missing,
            "missing_exposure_share": (missing_abs / all_abs) if all_abs > 0 else 0.0,
            "actual_return": actual,
            "actual_missing": sorted(s for s, r in actual_parts.items() if r is None),
            "shocks": shocks,
        })  # fmt: skip
    return out


def portfolio_exposure(model: FactorModel, weights: Mapping[str, float]) -> dict[str, float]:
    return {f.key: sum(w * model.fits[s].betas[j] for s, w in weights.items())
            for j, f in enumerate(model.factors)}  # fmt: skip


def analyse(prices: Prices, weights: Mapping[str, float], as_of: date) -> dict[str, Any]:
    """The full ETF factor risk report for a long-only portfolio."""
    w = normalize_weights(weights)
    model = estimate(prices, list(w), as_of)
    base = {"rule_version": RULE_VERSION, "status_note": STATUS_NOTE,
            "parameters": {"window": WINDOW, "min_obs": MIN_OBS, "kappa": KAPPA,
                           "realized_gap": REALIZED_GAP, "state": "UNVALIDATED"},
            "factor_etfs": list(FACTOR_ETFS)}  # fmt: skip
    if not model.fits:
        return base | {"status": "INSUFFICIENT_DATA", "flags": model.flags,
                       "missing_etfs": list(model.missing_etfs)}  # fmt: skip
    risk = decompose(model, w, prices)
    fits = [model.fits[s].as_dict(model.factors) for s in w]
    if risk.get("status") == "INSUFFICIENT_DATA":
        return base | {"status": "INSUFFICIENT_DATA", "flags": risk["flags"], "fits": fits}
    used = risk["weights"]
    exposure = portfolio_exposure(model, used)
    return base | {
        "status": risk["status"],
        "estimation_window": [model.dates[0].isoformat(), model.dates[-1].isoformat()],
        "observations": len(model.dates) - 1,
        "risk": risk,
        "stress": stress(model, exposure, used, prices),
        "fits": fits,
        "flags": [*model.flags, *risk["flags"]],
    }


__all__ = ["FACTORS", "FACTOR_ETFS", "RULE_VERSION", "SCENARIOS", "analyse", "decompose",
           "estimate", "fit_asset", "normalize_weights", "stress"]  # fmt: skip
