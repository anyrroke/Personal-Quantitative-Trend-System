"""Module 3 - portfolio risk engine (`risk-engine-v2`). Daily simple returns, N = 252 per year.

Weights w are signed fractions of NAV (cash has weight but no risk). Options enter in two ways:
`weights` holds only the LINEAR exposure; each option position is a `NonLinear` with its delta
weight (for the parametric measures) and a full-repricing P&L function (for historical and
Monte Carlo measures) - so an option is never counted twice and never by its market value only.

    volatility       sigma_d = sqrt(w' S w),  annual = sigma_d sqrt(N)
    beta_i           cov(r_i, r_b) / var(r_b) (sample, aligned);  beta_p = sum_i w_i beta_i
    historical VaR   h-day portfolio returns R over overlapping windows (each asset compounded
                     over the same h sessions, options fully repriced on the underlying's
                     h-day return); sort ascending, k = ceil(n (1 - a)):
                     VaR = -R_(k),  ES = -mean(R_(1..k))
    parametric VaR   VaR = z_a sigma_d sqrt(h),  ES = sigma_d sqrt(h) phi(z_a) / (1 - a)
                     (normal, zero mean, delta approximation for options)
    Monte Carlo VaR  R = L z (L L' = h S, z ~ N(0, I), seeded); linear part w'R, options fully
                     repriced; VaR / ES as in the historical case; 95% order-statistic band
    marginal VaR     MVaR_i = z_a (S w)_i / sigma_d       (1-day, parametric)
    component VaR    CVaR_i = w_i MVaR_i  (sum_i CVaR_i = VaR: Euler allocation)
    risk contribution RC_i = w_i (S w)_i / sigma_d^2      (sums to 1)
    drawdown         L_t = prod (1 + r_p), DD_t = L_t / max_{s<=t} L_s - 1; rolling = worst DD
                     inside each trailing window
    concentration    HHI = sum (|w_i| / sum |w|)^2, effective N = 1 / HHI, top-5, largest;
                     risk HHI over the positive RC_i
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from statistics import NormalDist
from typing import Any

from pqp.portfolio_risk import covariance as cv
from pqp.portfolio_risk.common import (
    INSUFFICIENT_DATA,
    INSUFFICIENT_SAMPLE,
    OK,
    PARTIAL,
    metric,
)
from pqp.portfolio_risk.config import RiskConfig
from pqp.portfolio_risk.data import Aligned

VERSION = "risk-engine-v2"
_N = NormalDist()


@dataclass(frozen=True)
class NonLinear:
    """An option position: `pnl(r)` = P&L as a fraction of NAV for an underlying simple return r
    over the horizon (implied volatility unchanged); `delta_weight` = delta x multiplier x
    contracts x spot / NAV."""

    code: str
    underlying: str
    delta_weight: float
    pnl: Callable[[float], float]


def _quantile_tail(xs: Sequence[float], conf: float) -> tuple[float, float, int]:
    s = sorted(xs)
    k = max(1, math.ceil(len(s) * (1 - conf)))
    return -s[k - 1], -sum(s[:k]) / k, k


def _compound(col: Sequence[float], start: int, h: int) -> float:
    lvl = 1.0
    for t in range(start, start + h):
        lvl *= 1 + col[t]
    return lvl - 1


def path_drawdowns(rets: Sequence[float]) -> list[float]:
    lvl, peak, out = 1.0, 1.0, []
    for r in rets:
        lvl *= 1 + r
        peak = max(peak, lvl)
        out.append(lvl / peak - 1)
    return out


def max_drawdown(rets: Sequence[float]) -> float | None:
    dd = path_drawdowns(rets)
    return min(dd) if dd else None


def rolling_drawdown(rets: Sequence[float], window: int) -> list[float | None]:
    out: list[float | None] = []
    for t in range(len(rets)):
        if t + 1 < window:
            out.append(None)
            continue
        out.append(max_drawdown(rets[t + 1 - window : t + 1]))
    return out


def concentration(weights: Mapping[str, float], rc: Mapping[str, float] | None = None
                  ) -> dict[str, Any]:  # fmt: skip
    gross = sum(abs(v) for v in weights.values())
    if gross <= 0:
        return {"hhi": None, "effective_n": None, "top5": None, "largest": None}
    norm = sorted(((abs(v) / gross, k) for k, v in weights.items()), reverse=True)
    hhi = sum(x * x for x, _ in norm)
    out: dict[str, Any] = {
        "hhi": hhi, "effective_n": 1 / hhi, "top5": sum(x for x, _ in norm[:5]),
        "largest": {"symbol": norm[0][1], "share_of_gross": norm[0][0]},
        "formula": "HHI = sum (|w_i| / sum |w|)^2 ; effective N = 1 / HHI",
    }  # fmt: skip
    if rc:
        pos = {k: v for k, v in rc.items() if v > 0}
        tot = sum(pos.values())
        if tot > 0:
            out["risk_hhi"] = sum((v / tot) ** 2 for v in pos.values())
            top = max(rc.items(), key=lambda kv: kv[1])
            out["largest_risk"] = {"symbol": top[0], "risk_contribution": top[1]}
    return out


def analyse(al: Aligned, weights: Mapping[str, float], cfg: RiskConfig,
            nonlinear: Sequence[NonLinear] = (), benchmark: str | None = None,
            cov_method: str | None = None) -> dict[str, Any]:  # fmt: skip
    """Full single-window risk report of the given exposure."""
    method = cov_method or cfg.estimator
    unmodelled = {s: w for s, w in weights.items() if s not in al.returns and w}
    nl_missing = [n.code for n in nonlinear if n.underlying not in al.returns]
    syms = [s for s in al.symbols if (weights.get(s)) or
            any(n.underlying == s for n in nonlinear if n.underlying in al.returns)]  # fmt: skip
    base: dict[str, Any] = {
        "version": VERSION, "covariance_method": method, "window": al.window,
        "observations": al.n, "dates": [al.dates[0], al.dates[-1]] if al.dates else None,
        "unmodelled_weights": unmodelled, "options_without_history": nl_missing,
        "return_basis": "daily simple returns of adjusted closes; annualised x sqrt(252)",
    }  # fmt: skip
    if al.n < cfg.min_obs or not syms:
        return base | {"status": INSUFFICIENT_DATA,
                       "reason": f"{INSUFFICIENT_SAMPLE}: {al.n} aligned returns, "
                                 f"{len(syms)} modelled assets"}  # fmt: skip
    nls = [n for n in nonlinear if n.underlying in al.returns]
    idx = {s: i for i, s in enumerate(syms)}
    w = [weights.get(s, 0.0) for s in syms]
    wd = list(w)  # delta-equivalent (parametric)
    for n in nls:
        wd[idx[n.underlying]] += n.delta_weight
    cols = [al.col(s) for s in syms]
    est = cv.estimate(cols, method, cfg.ewma_lambda, cfg.condition_warn)
    cov = est.matrix
    var_d = cv.quad(wd, cov)
    sd = math.sqrt(max(var_d, 0.0))
    sw = cv.mat_vec(cov, wd)
    ann = math.sqrt(cfg.periods_per_year)
    n_obs = al.n
    # portfolio daily path (linear + full repricing)
    rp = [sum(w[i] * cols[i][t] for i in range(len(syms))) +
          sum(n.pnl(cols[idx[n.underlying]][t]) for n in nls) for t in range(n_obs)]  # fmt: skip
    status = OK if not (unmodelled or nl_missing or al.excluded) else PARTIAL
    flags = list(est.flags)
    var_rows: list[dict[str, Any]] = []
    for h in cfg.horizons:
        hist: list[float] = []
        for st in range(0, n_obs - h + 1):
            comp = [_compound(cols[i], st, h) for i in range(len(syms))]
            hist.append(sum(w[i] * comp[i] for i in range(len(syms))) +
                        sum(n.pnl(comp[idx[n.underlying]]) for n in nls))  # fmt: skip
        mc = _monte_carlo(cov, w, syms, nls, h, cfg)
        for a in cfg.confidences:
            z = _N.inv_cdf(a)
            hv, he, k = _quantile_tail(hist, a) if hist else (None, None, 0)
            row = {
                "confidence": a, "horizon_days": h,
                "historical": metric(hv, "VaR = -R_(k), k = ceil(n(1-a)), overlapping h-day",
                                     OK if k >= 5 else INSUFFICIENT_DATA,
                                     reason=None if k >= 5 else f"only {k} tail observations",
                                     inputs={"samples": len(hist), "tail": k}),
                "historical_es": metric(he, "ES = -mean of the k worst h-day returns",
                                        OK if k >= 5 else INSUFFICIENT_DATA),
                "parametric": metric(z * sd * math.sqrt(h), "z_a sigma_d sqrt(h)",
                                     inputs={"z": z, "sigma_d": sd}),
                "parametric_es": metric(sd * math.sqrt(h) * _N.pdf(z) / (1 - a),
                                        "sigma_d sqrt(h) phi(z_a) / (1 - a)"),
                "monte_carlo": metric(mc[a]["var"], "VaR of seeded multivariate-normal draws",
                                      inputs={"sims": cfg.mc_sims, "seed": cfg.mc_seed,
                                              "band95": mc[a]["band"]}),
                "monte_carlo_es": metric(mc[a]["es"], "mean of the worst draws"),
            }  # fmt: skip
            var_rows.append(row)
    if any(h > 1 for h in cfg.horizons):
        flags.append("OVERLAPPING_WINDOWS: multi-day historical returns overlap (autocorrelated)")
    z95 = _N.inv_cdf(0.95)
    assets: dict[str, Any] = {}
    rc: dict[str, float] = {}
    bcol = al.returns.get(benchmark) if benchmark else None
    bvar = _var(bcol) if bcol else None
    beta_p = 0.0 if bcol and bvar else None
    for s in syms:
        i = idx[s]
        mvar = z95 * sw[i] / sd if sd > 0 else None
        rci = wd[i] * sw[i] / var_d if var_d > 0 else None
        if rci is not None:
            rc[s] = rci
        beta = _cov(cols[i], bcol) / bvar if bcol and bvar else None
        if beta is not None and beta_p is not None:
            beta_p += wd[i] * beta
        assets[s] = {
            "weight": w[i], "delta_equivalent_weight": wd[i],
            "volatility": math.sqrt(cov[i][i]) * ann if cov[i][i] >= 0 else None,
            "beta": beta, "marginal_var_95_1d": mvar,
            "component_var_95_1d": wd[i] * mvar if mvar is not None else None,
            "risk_contribution": rci, "max_drawdown": max_drawdown(cols[i]),
        }  # fmt: skip
    dd = path_drawdowns(rp)
    roll = rolling_drawdown(rp, cfg.rolling_drawdown_window)
    return base | {
        "status": status,
        "flags": flags,
        "covariance": {
            "symbols": syms,
            "matrix": cov,
            "correlation": cv.correlation(cov),
            "shrinkage": est.shrinkage,
            "condition_number": est.condition,
            "min_eigenvalue": est.eigenvalues[-1] if est.eigenvalues else None,
            "psd": est.psd,
            "repaired": est.repaired,
        },
        "volatility": metric(
            sd * ann, "sqrt(w' S w) x sqrt(252)", unit="annual", inputs={"daily": sd}
        ),
        "beta": metric(
            beta_p,
            f"sum_i w_i cov(r_i, r_{benchmark}) / var(r_{benchmark})",
            reason=None if beta_p is not None else "benchmark not aligned",
        ),
        "var": var_rows,
        "assets": assets,
        "risk_contribution": rc,
        "drawdown": {
            "max": metric(min(dd) if dd else None, "min_t (L_t / max_s<=t L_s - 1)"),
            "current": metric(dd[-1] if dd else None, "L_T / max L - 1"),
            "path": [{"date": al.dates[t + 1], "drawdown": dd[t]} for t in range(len(dd))],
            "rolling": [
                {"date": al.dates[t + 1], "max_drawdown": roll[t]}
                for t in range(len(roll))
                if roll[t] is not None
            ],
            "rolling_window": cfg.rolling_drawdown_window,
            "basis": "constant current weights applied to past returns (ex-ante view)",
        },
        "concentration": concentration({s: wd[idx[s]] for s in syms}, rc),
        "portfolio_returns": rp,
    }


def _var(xs: Sequence[float]) -> float:
    m = sum(xs) / len(xs)
    return sum((x - m) ** 2 for x in xs) / (len(xs) - 1)


def _cov(a: Sequence[float], b: Sequence[float]) -> float:
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    return sum((x - ma) * (y - mb) for x, y in zip(a, b, strict=True)) / (len(a) - 1)


def _monte_carlo(
    cov: list[list[float]], w: Sequence[float], syms: Sequence[str],
    nls: Sequence[NonLinear], h: int, cfg: RiskConfig,
) -> dict[float, Any]:  # fmt: skip
    p = len(syms)
    low, _jit = cv.cholesky([[cov[i][j] * h for j in range(p)] for i in range(p)])
    # linear part: w' L z = (L' w) . z
    v = [sum(low[i][k] * w[i] for i in range(p)) for k in range(p)]
    rows = {n.underlying: low[syms.index(n.underlying)] for n in nls}
    rng = random.Random(cfg.mc_seed + h)
    out: list[float] = []
    for _ in range(cfg.mc_sims):
        z = [rng.gauss(0.0, 1.0) for _ in range(p)]
        x = sum(v[k] * z[k] for k in range(p))
        for n in nls:
            row = rows[n.underlying]
            x += n.pnl(sum(row[k] * z[k] for k in range(p)))
        out.append(x)
    res: dict[float, Any] = {}
    out.sort()
    nsim = len(out)
    for a in cfg.confidences:
        var, es, k = _quantile_tail(out, a)
        half = 1.96 * math.sqrt(nsim * a * (1 - a))
        lo_k, hi_k = max(1, int(k - half)), min(nsim, int(k + half) + 1)
        res[a] = {"var": var, "es": es, "band": [-out[hi_k - 1], -out[lo_k - 1]]}
    return res
