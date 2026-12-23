"""Module 5 - factor risk (`factor-risk-v2`). Statistical association only: a factor beta says
how returns moved TOGETHER on the window, not that the factor causes them.

Factors (daily, from ETF prices; spreads remove the market so styles are not the market twice):
    MKT  SPY                    MOM  MTUM - SPY     VAL  VLUE - SPY     GRO  IWF - SPY
    QUAL QUAL - SPY             LVOL USMV - SPY     SIZE IWM - SPY      SEMI SOXX - SPY
    TECH XLK - SPY              RATE IEF (price return: up when yields fall)
Per asset, ridge-stabilised multiple regression on standardised factors:
    r_i = a_i + sum_k b_ik f_k + e_i ;  (Z'Z + kappa n I) g = Z'y,  b_k = g_k / sd(f_k)
    R^2, residual vol, VIF_k = [corr(F)^-1]_kk (collinearity; VIF > 5 flagged).
Portfolio (exposure weights w):
    b_p = sum_i w_i b_i ;  F = factor covariance
    systematic variance = b_p' F b_p ;  residual variance = sum_i w_i^2 var(e_i)
    factor risk contribution_k = b_pk (F b_p)_k / total variance
    factor return contribution_k = b_pk mean(f_k) x 252   (annualised, over the window)
Rolling exposure: the same regression on trailing `rolling_window` returns every `step` sessions.
Stability: betas re-estimated on each half of the window; a material beta (|b| >= 0.2) that
changes sign is MODEL_INSTABILITY. Too few observations (< 3 x factors + 20) ->
INSUFFICIENT_SAMPLE. PCA comes from pqp.riskmodel.pca_model (reused, not re-implemented).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pqp.portfolio_risk.common import (
    INSUFFICIENT_DATA,
    INSUFFICIENT_SAMPLE,
    MODEL_INSTABILITY,
    OK,
    PARTIAL,
)
from pqp.portfolio_risk.data import Aligned
from pqp.riskmodel.linalg import SingularMatrixError, covariance, solve

VERSION = "factor-risk-v2"
KAPPA = 0.05
VIF_WARN = 5.0


@dataclass(frozen=True)
class FactorSpec:
    key: str
    label: str
    long: str
    short: str | None = None  # spread against this symbol


DEFAULT_FACTORS: tuple[FactorSpec, ...] = (
    FactorSpec("MKT", "Market", "SPY"),
    FactorSpec("MOM", "Momentum", "MTUM", "SPY"),
    FactorSpec("VAL", "Value", "VLUE", "SPY"),
    FactorSpec("GRO", "Growth", "IWF", "SPY"),
    FactorSpec("QUAL", "Quality", "QUAL", "SPY"),
    FactorSpec("LVOL", "Low Volatility", "USMV", "SPY"),
    FactorSpec("SIZE", "Size (small cap)", "IWM", "SPY"),
    FactorSpec("SEMI", "Semiconductor", "SOXX", "SPY"),
    FactorSpec("TECH", "Technology", "XLK", "SPY"),
    FactorSpec("RATE", "Interest rate (IEF)", "IEF"),
)


def factor_symbols(specs: Sequence[FactorSpec] = DEFAULT_FACTORS) -> list[str]:
    return sorted({s for f in specs for s in (f.long, f.short) if s})


def factor_series(al: Aligned, specs: Sequence[FactorSpec]) -> dict[str, list[float]]:
    out = {}
    for f in specs:
        if f.long not in al.returns or (f.short and f.short not in al.returns):
            continue
        lg = al.returns[f.long]
        out[f.key] = ([a - b for a, b in zip(lg, al.returns[f.short], strict=True)]
                      if f.short else list(lg))  # fmt: skip
    return out


def _sd(x: Sequence[float]) -> float:
    m = sum(x) / len(x)
    return math.sqrt(sum((v - m) ** 2 for v in x) / (len(x) - 1))


def regress(y: Sequence[float], fac: Mapping[str, Sequence[float]], kappa: float = KAPPA
            ) -> dict[str, Any]:  # fmt: skip
    keys = list(fac)
    n, k = len(y), len(keys)
    if n < 3 * k + 20:
        return {"status": INSUFFICIENT_DATA,
                "reason": f"{INSUFFICIENT_SAMPLE}: {n} obs for {k} factors"}  # fmt: skip
    means = {f: sum(fac[f]) / n for f in keys}
    sds = {f: _sd(fac[f]) for f in keys}
    if any(s <= 0 for s in sds.values()):
        return {"status": INSUFFICIENT_DATA, "reason": "a factor has zero variance"}
    z = [[(fac[f][t] - means[f]) / sds[f] for f in keys] for t in range(n)]
    ym = sum(y) / n
    yc = [v - ym for v in y]
    ztz = [[sum(z[t][a] * z[t][b] for t in range(n)) + (kappa * n if a == b else 0.0)
            for b in range(k)] for a in range(k)]  # fmt: skip
    zty = [sum(z[t][a] * yc[t] for t in range(n)) for a in range(k)]
    try:
        g = solve(ztz, zty)
    except SingularMatrixError:
        return {"status": INSUFFICIENT_DATA, "reason": "singular factor matrix"}
    beta = {f: g[i] / sds[f] for i, f in enumerate(keys)}
    alpha = ym - sum(beta[f] * means[f] for f in keys)
    fitted = [alpha + sum(beta[f] * fac[f][t] for f in keys) for t in range(n)]
    resid = [y[t] - fitted[t] for t in range(n)]
    ss_res = sum(e * e for e in resid)
    ss_tot = sum(v * v for v in yc)
    return {"status": OK, "beta": beta, "alpha_daily": alpha,
            "r2": 1 - ss_res / ss_tot if ss_tot > 0 else None,
            "residual_var_daily": ss_res / max(1, n - k - 1), "n": n}  # fmt: skip


def vif(fac: Mapping[str, Sequence[float]]) -> dict[str, float | None]:
    keys = list(fac)
    cov = covariance([fac[k] for k in keys])
    sd = [math.sqrt(cov[i][i]) for i in range(len(keys))]
    corr = [[cov[i][j] / (sd[i] * sd[j]) for j in range(len(keys))] for i in range(len(keys))]
    out: dict[str, float | None] = {}
    for i, k in enumerate(keys):
        e = [1.0 if j == i else 0.0 for j in range(len(keys))]
        try:
            out[k] = solve(corr, e)[i]
        except SingularMatrixError:
            out[k] = None
    return out


def analyse(al: Aligned, weights: Mapping[str, float],
            specs: Sequence[FactorSpec] = DEFAULT_FACTORS, rolling_window: int = 126,
            step: int = 21, periods: int = 252) -> dict[str, Any]:  # fmt: skip
    fac = factor_series(al, specs)
    missing = [f.key for f in specs if f.key not in fac]
    if not fac:
        return {"version": VERSION, "status": INSUFFICIENT_DATA, "missing_factors": missing,
                "reason": "no factor ETF history aligned"}  # fmt: skip
    keys = list(fac)
    fsyms = set(factor_symbols(specs))
    assets = [s for s in weights if s in al.returns and weights[s]]
    unmodelled = [s for s in weights if s not in al.returns and weights[s]]
    per: dict[str, Any] = {}
    flags: list[str] = []
    half = al.n // 2
    for s in assets:
        r = regress(al.returns[s], fac)
        if r["status"] != OK:
            per[s] = r
            continue
        a = regress(al.returns[s][:half], {k: v[:half] for k, v in fac.items()})
        b = regress(al.returns[s][half:], {k: v[half:] for k, v in fac.items()})
        unstable = []
        if a["status"] == OK and b["status"] == OK:
            unstable = [k for k in keys
                        if max(abs(a["beta"][k]), abs(b["beta"][k])) >= 0.2
                        and a["beta"][k] * b["beta"][k] < 0]  # fmt: skip
        if unstable:
            flags.append(f"{MODEL_INSTABILITY}:{s}:{','.join(unstable)}")
        per[s] = r | {"unstable_factors": unstable, "is_factor_etf": s in fsyms}
    ok = [s for s in assets if per[s].get("status") == OK]
    if not ok:
        return {"version": VERSION, "status": INSUFFICIENT_DATA, "assets": per,
                "missing_factors": missing}  # fmt: skip
    bp = {k: sum(weights[s] * per[s]["beta"][k] for s in ok) for k in keys}
    fcov = covariance([fac[k] for k in keys])
    fb = [sum(fcov[i][j] * bp[keys[j]] for j in range(len(keys))) for i in range(len(keys))]
    sys_var = sum(bp[keys[i]] * fb[i] for i in range(len(keys)))
    res_var = sum(weights[s] ** 2 * per[s]["residual_var_daily"] for s in ok)
    tot = sys_var + res_var
    contrib = {keys[i]: bp[keys[i]] * fb[i] / tot if tot > 0 else None for i in range(len(keys))}
    ret_contrib = {k: bp[k] * (sum(fac[k]) / len(fac[k])) * periods for k in keys}
    rolling = []
    n = al.n
    for end in range(rolling_window, n + 1, step):
        sub = {k: v[end - rolling_window : end] for k, v in fac.items()}
        rb: dict[str, float] = {k: 0.0 for k in keys}
        good = True
        for s in ok:
            rr = regress(al.returns[s][end - rolling_window : end], sub)
            if rr["status"] != OK:
                good = False
                break
            for k in keys:
                rb[k] += weights[s] * rr["beta"][k]
        if good:
            rolling.append({"date": al.dates[end], "exposure": rb})
    v = vif(fac)
    coll = [k for k, x in v.items() if x is None or x > VIF_WARN]
    if coll:
        flags.append(f"COLLINEAR_FACTORS:{','.join(coll)}")
    return {
        "version": VERSION,
        "status": PARTIAL if (missing or unmodelled or len(ok) < len(assets)) else OK,
        "factors": [{"key": f.key, "label": f.label,
                     "definition": f"{f.long} - {f.short}" if f.short else f.long}
                    for f in specs if f.key in fac],
        "missing_factors": missing, "unmodelled": unmodelled,
        "exposure": bp,
        "risk_contribution": contrib,
        "return_contribution_annual": ret_contrib,
        "systematic_volatility": math.sqrt(max(sys_var, 0.0) * periods),
        "residual_volatility": math.sqrt(max(res_var, 0.0) * periods),
        "residual_share_of_variance": res_var / tot if tot > 0 else None,
        "factor_correlation": {keys[i]: {keys[j]: fcov[i][j] / math.sqrt(fcov[i][i] * fcov[j][j])
                                         for j in range(len(keys))} for i in range(len(keys))},
        "vif": v, "assets": per, "rolling": rolling,
        "rolling_window": rolling_window, "rolling_step": step,
        "flags": flags, "kappa": KAPPA,
        "interpretation": "statistical association on the window, not causation",
    }  # fmt: skip
