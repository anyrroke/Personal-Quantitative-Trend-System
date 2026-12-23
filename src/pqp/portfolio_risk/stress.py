"""Module 4 - stress testing (`stress-v1`).

Four methods, never a plain sum of independent asset drops:

FACTOR      The shocked risk factors S (e.g. Nasdaq -10%) move by s. Every other variable x -
            each asset and each unshocked factor - moves by its CONDITIONAL EXPECTATION under
            the joint daily distribution estimated on the aligned window:
                E[x | F_S = s] = S_xS S_SS^-1 s
            so correlations and common factors carry the shock to every asset (an asset
            uncorrelated with the shocked factors gets ~0, a hedge gets the opposite sign).
            The part not explained by the factors is reported as a residual band:
                sd_res = sqrt(w' (S_xx - S_xS S_SS^-1 S_Sx) w) x sqrt(horizon)
            Theme / sector overlays (e.g. AI valuation compression) add a stated extra return to
            the tagged assets on top of the conditional move.
LINEAR      User-given return per asset (what-if style); unlisted assets 0.
HISTORICAL  Replay of a past window: each asset's actual return between the window ends; an
            asset without history in that window gets the conditional expectation given the
            replayed factor moves (labelled PROXY).
CORRELATION Correlation breakdown: C' = (1 - theta) C + theta 11' (PSD by convexity), same
            volatilities; reports parametric VaR / risk contributions before vs after.
Options are always FULLY REPRICED (Black-Scholes) on the scenario's underlying move and
implied-volatility shift (`iv_shift`, relative; if not given and VIX is shocked or implied,
iv_shift = iv_beta x VIX change - an UNCALIBRATED assumption, flagged).

Outputs: portfolio P&L, asset / sector P&L, worst contributors, best offsets, scenario drawdown
(1 + current DD)(1 + P&L) - 1, and risk-concentration change (risk contributions recomputed with
the post-shock weights w_i (1 + r_i) / (1 + P&L)).
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import NormalDist
from typing import Any, Protocol

from pqp.portfolio_risk import covariance as cv
from pqp.portfolio_risk.common import INSUFFICIENT_DATA, OK, PARTIAL, RiskError
from pqp.portfolio_risk.data import Aligned
from pqp.riskmodel.linalg import SingularMatrixError, solve

VERSION = "stress-v1"
EDGE_DAYS = 7


@dataclass(frozen=True)
class FactorDef:
    key: str  # NDX, SPX, SOX, VIX, US10Y, USD
    label: str
    symbol: str  # price / level series
    kind: str = "RETURN"  # RETURN (simple return) | BPS (level change x 100, yields in %)


DEFAULT_FACTORS: tuple[FactorDef, ...] = (
    FactorDef("NDX", "Nasdaq 100", "^NDX"),
    FactorDef("SPX", "S&P 500", "^GSPC"),
    FactorDef("SOX", "PHLX Semiconductor", "^SOX"),
    FactorDef("VIX", "VIX", "^VIX"),
    FactorDef("US10Y", "US 10Y yield", "^TNX", "BPS"),
    FactorDef("USD", "US Dollar Index", "DX-Y.NYB"),
)


@dataclass(frozen=True)
class Scenario:
    key: str
    label: str
    method: str  # FACTOR | LINEAR | HISTORICAL | CORRELATION
    shocks: Mapping[str, float] = field(default_factory=dict)  # factor -> move (BPS in bp)
    overlays: Mapping[str, float] = field(default_factory=dict)  # theme / sector -> extra ret
    asset_shocks: Mapping[str, float] = field(default_factory=dict)  # LINEAR
    start: date | None = None  # HISTORICAL
    end: date | None = None
    theta: float = 0.5  # CORRELATION
    iv_shift: float | None = None  # relative IV change for options
    liquidity_cost_bps: float = 0.0  # cost of exiting the gross book in a liquidity shock
    horizon_days: int = 10
    group: str = "custom"


def _grid(prefix: str, factor: str, label: str, moves: Sequence[float], unit: str = "%"
          ) -> list[Scenario]:  # fmt: skip
    out = []
    for m in moves:
        txt = f"{m:+g}{unit}"
        out.append(
            Scenario(
                f"{prefix}_{txt}",
                f"{label} {txt}",
                "FACTOR",
                {factor: m / (100 if unit == "%" else 1)},
                group=prefix,
            )
        )
    return out


DEFAULT_SCENARIOS: tuple[Scenario, ...] = (
    *_grid("NDX", "NDX", "Nasdaq", (-5, -10, -15, -20)),
    *_grid("SPX", "SPX", "S&P 500", (-5, -10, -15, -20)),
    *_grid("SOX", "SOX", "SOX", (-10, -15, -20, -30)),
    *_grid("VIX", "VIX", "VIX", (25, 50, 100)),
    *_grid("US10Y", "US10Y", "US 10Y", (25, 50, 100), "bp"),
    *_grid("USD", "USD", "USD Index", (1, 3, 5)),
    Scenario("SEMI_CRASH", "半导体板块暴跌", "FACTOR", {"SOX": -0.30, "VIX": 0.60},
             group="named"),
    Scenario("AI_VALUATION", "AI 估值压缩", "FACTOR", {"NDX": -0.10},
             {"AI Infrastructure": -0.15, "AI Application": -0.10}, group="named"),
    Scenario("TECH_GROWTH_SELLOFF", "科技成长股抛售", "FACTOR",
             {"NDX": -0.15, "SPX": -0.08}, group="named"),
    Scenario("LIQUIDITY_SHOCK", "流动性冲击", "FACTOR", {"SPX": -0.10, "VIX": 1.0},
             liquidity_cost_bps=50.0, group="named"),
    Scenario("CORRELATION_BREAKDOWN", "相关性失效 (全部趋同)", "CORRELATION", theta=0.5,
             group="named"),
    Scenario("GFC_2008", "回放 2008 金融危机", "HISTORICAL", start=date(2008, 9, 1),
             end=date(2009, 3, 9), group="historical"),
    Scenario("Q4_2018", "回放 2018 四季度", "HISTORICAL", start=date(2018, 10, 1),
             end=date(2018, 12, 24), group="historical"),
    Scenario("COVID_2020", "回放 2020 新冠暴跌", "HISTORICAL", start=date(2020, 2, 19),
             end=date(2020, 3, 23), group="historical"),
    Scenario("RATES_2022", "回放 2022 加息熊市", "HISTORICAL", start=date(2022, 1, 3),
             end=date(2022, 10, 12), group="historical"),
)  # fmt: skip


class Repriceable(Protocol):
    @property
    def code(self) -> str: ...

    @property
    def underlying(self) -> str: ...

    def reprice(self, spot_return: float, iv_shift: float) -> float: ...  # P&L / NAV


@dataclass
class StressInput:
    aligned: Aligned  # assets AND factor symbols, same dates
    closes: Mapping[str, Mapping[date, float]]
    weights: Mapping[str, float]  # linear exposure per symbol (fraction of NAV)
    sectors: Mapping[str, str]
    themes: Mapping[str, Sequence[str]]
    nav: float | None = None
    options: Sequence[Repriceable] = ()
    current_drawdown: float | None = None
    factors: Sequence[FactorDef] = DEFAULT_FACTORS
    iv_beta: float = 0.6  # relative IV change per relative VIX change (UNCALIBRATED)


def factor_moves(inp: StressInput) -> dict[str, list[float]]:
    """Aligned daily moves of each available factor (RETURN: simple return; BPS: yield change
    x 100 between the same common sessions)."""
    al = inp.aligned
    out: dict[str, list[float]] = {}
    for f in inp.factors:
        if f.kind == "RETURN":
            if f.symbol in al.returns:
                out[f.key] = list(al.returns[f.symbol])
            continue
        lv = inp.closes.get(f.symbol, {})
        if all(d in lv for d in al.dates):
            out[f.key] = [(lv[b] - lv[a]) * 100 for a, b in zip(al.dates, al.dates[1:],
                                                                strict=False)]  # fmt: skip
    return out


class _Model:
    """Joint covariance of assets + factors on the aligned window."""

    def __init__(self, inp: StressInput) -> None:
        self.inp = inp
        al = inp.aligned
        self.fm = factor_moves(inp)
        fsyms = {f.symbol for f in inp.factors}
        self.assets = [s for s in al.symbols if s not in fsyms or s in inp.weights]
        self.names = [*self.assets, *(f"F:{k}" for k in self.fm)]
        cols = [list(al.returns[s]) for s in self.assets] + [self.fm[k] for k in self.fm]
        self.cov = cv.sample(cols) if cols and len(cols[0]) > 2 else []
        self.idx = {n: i for i, n in enumerate(self.names)}

    def conditional(
        self, shocks: Mapping[str, float]
    ) -> tuple[dict[str, float], dict[str, float], float]:
        keys = [k for k in shocks if f"F:{k}" in self.idx]
        if not keys:
            raise RiskError(f"none of the shocked factors {list(shocks)} has aligned history")
        si = [self.idx[f"F:{k}"] for k in keys]
        s = [shocks[k] for k in keys]
        sss = [[self.cov[a][b] for b in si] for a in si]
        try:
            alpha = solve(sss, s)  # S_SS^-1 s
        except SingularMatrixError as e:
            raise RiskError("shocked factors are collinear on this window") from e
        moves = {n: sum(self.cov[self.idx[n]][si[j]] * alpha[j] for j in range(len(si)))
                 for n in self.names}  # fmt: skip
        w = [self.inp.weights.get(a, 0.0) for a in self.assets]
        # residual variance of the linear book given the shocked factors
        res = 0.0
        ai = [self.idx[a] for a in self.assets]
        for x in range(len(ai)):
            for y in range(len(ai)):
                cxy = self.cov[ai[x]][ai[y]]
                bx = [self.cov[ai[x]][k] for k in si]
                by = [self.cov[k][ai[y]] for k in si]
                with contextlib.suppress(SingularMatrixError):
                    cxy -= sum(bx[j] * v for j, v in enumerate(solve(sss, by)))
                res += w[x] * w[y] * cxy
        asset_moves = {a: moves[a] for a in self.assets}
        factor_moves_ = {n[2:]: moves[n] for n in self.names if n.startswith("F:")}
        return asset_moves, factor_moves_, math.sqrt(max(res, 0.0))


def _period_return(series: Mapping[date, float], start: date, end: date) -> float | None:
    def near(d: date, forward: bool) -> float | None:
        for k in range(EDGE_DAYS + 1):
            dd = d + timedelta(days=k if forward else -k)
            if dd in series:
                return series[dd]
        return None

    a, b = near(start, True), near(end, False)
    return b / a - 1 if a and b else None


def _apply(inp: StressInput, sc: Scenario, rets: Mapping[str, float],
           factor_impl: Mapping[str, float], method_notes: list[str],
           residual: float | None) -> dict[str, Any]:  # fmt: skip
    flags: list[str] = []
    rows: list[dict[str, Any]] = []
    total = 0.0
    for s, w in inp.weights.items():
        r = rets.get(s)
        extra = 0.0
        for tag, v in sc.overlays.items():
            if tag in inp.themes.get(s, ()) or inp.sectors.get(s) == tag:
                extra += v
        if r is None:
            flags.append(f"NO_SCENARIO_MOVE:{s}")
            rows.append({"symbol": s, "weight": w, "return": None, "pnl": None})
            continue
        r_tot = r + extra
        pnl = w * r_tot
        total += pnl
        rows.append({"symbol": s, "weight": w, "return": r_tot, "pnl": pnl,
                     "overlay": extra or None})  # fmt: skip
    iv = sc.iv_shift
    if iv is None and "VIX" in factor_impl:
        iv = inp.iv_beta * factor_impl["VIX"]
        if inp.options:
            flags.append("IV_SHIFT_FROM_VIX_ASSUMPTION")
    for o in inp.options:
        r = rets.get(o.underlying)
        if r is None:
            flags.append(f"NO_SCENARIO_MOVE:{o.code}")
            rows.append({"symbol": o.code, "weight": None, "return": None, "pnl": None,
                         "option": True})  # fmt: skip
            continue
        p = o.reprice(r, iv or 0.0)
        total += p
        rows.append({"symbol": o.code, "underlying": o.underlying, "return": r, "pnl": p,
                     "iv_shift": iv or 0.0, "option": True,
                     "method": "Black-Scholes full repricing"})  # fmt: skip
    gross = sum(abs(v) for v in inp.weights.values())
    liq = -gross * sc.liquidity_cost_bps / 1e4 if sc.liquidity_cost_bps else 0.0
    total += liq
    known = [r for r in rows if r["pnl"] is not None]
    sectors: dict[str, float] = {}
    for row in known:
        sec = inp.sectors.get(row.get("underlying") or row["symbol"], "UNCLASSIFIED")
        sectors[sec] = sectors.get(sec, 0.0) + row["pnl"]
    worst = sorted(known, key=lambda x: x["pnl"])[:5]
    best = [x for x in sorted(known, key=lambda x: -x["pnl"]) if x["pnl"] > 0][:5]
    dd = None
    if inp.current_drawdown is not None:
        dd = (1 + inp.current_drawdown) * (1 + total) - 1
    return {
        "key": sc.key, "label": sc.label, "method": sc.method, "group": sc.group,
        "shocks": dict(sc.shocks), "overlays": dict(sc.overlays),
        "pnl": total, "pnl_value": total * inp.nav if inp.nav else None,
        "liquidity_cost": liq or None,
        "residual_sd": residual,
        "residual_band_95": [total - 1.96 * residual, total + 1.96 * residual]
        if residual is not None else None,
        "implied_factor_moves": dict(factor_impl),
        "assets": sorted(rows, key=lambda r: (r["pnl"] is None, r["pnl"] or 0.0)),
        "sectors": dict(sorted(sectors.items(), key=lambda kv: kv[1])),
        "worst_contributors": worst, "best_offsets": best,
        "scenario_drawdown": dd,
        "flags": sorted(set(flags)), "notes": method_notes,
        "status": OK if not flags else PARTIAL,
    }  # fmt: skip


def _post_shock_rc(model: _Model, inp: StressInput, rets: Mapping[str, float], pnl: float
                   ) -> dict[str, Any]:  # fmt: skip
    if not model.cov:
        return {}
    a = model.assets
    cov = [[model.cov[model.idx[x]][model.idx[y]] for y in a] for x in a]

    def rc(w: list[float]) -> dict[str, float]:
        sw = cv.mat_vec(cov, w)
        v = cv.quad(w, cov)
        return {a[i]: w[i] * sw[i] / v for i in range(len(a))} if v > 0 else {}

    w0 = [inp.weights.get(s, 0.0) for s in a]
    w1 = [w0[i] * (1 + rets.get(s, 0.0)) / (1 + pnl) if pnl > -1 else 0.0
          for i, s in enumerate(a)]  # fmt: skip
    before, after = rc(w0), rc(w1)

    def by_sector(r: Mapping[str, float]) -> dict[str, float]:
        out: dict[str, float] = {}
        for s, v in r.items():
            k = inp.sectors.get(s, "UNCLASSIFIED")
            out[k] = out.get(k, 0.0) + v
        return out

    return {"asset_before": before, "asset_after": after,
            "sector_before": by_sector(before), "sector_after": by_sector(after)}  # fmt: skip


def run(inp: StressInput, scenarios: Sequence[Scenario] = DEFAULT_SCENARIOS
        ) -> dict[str, Any]:  # fmt: skip
    model = _Model(inp)
    out: list[dict[str, Any]] = []
    for sc in scenarios:
        try:
            out.append(_one(model, inp, sc))
        except RiskError as e:
            out.append({"key": sc.key, "label": sc.label, "method": sc.method,
                        "group": sc.group, "status": INSUFFICIENT_DATA, "reason": str(e),
                        "pnl": None})  # fmt: skip
    return {
        "version": VERSION,
        "factors_available": sorted(model.fm),
        "factors_missing": [f.key for f in inp.factors if f.key not in model.fm],
        "window": [inp.aligned.dates[0], inp.aligned.dates[-1]] if inp.aligned.dates else None,
        "observations": inp.aligned.n,
        "scenarios": out,
        "method_note": "FACTOR shocks propagate through the joint covariance (conditional "
                       "expectation), not by adding independent asset drops",
    }  # fmt: skip


def _one(model: _Model, inp: StressInput, sc: Scenario) -> dict[str, Any]:
    if sc.method == "FACTOR":
        rets, impl, res = model.conditional(sc.shocks)
        impl = {**impl, **sc.shocks}
        r = _apply(inp, sc, rets, impl, ["E[x | F_S = s] = S_xS S_SS^-1 s"],
                   res * math.sqrt(sc.horizon_days))  # fmt: skip
        r["risk_concentration"] = _post_shock_rc(model, inp, rets, r["pnl"])
        return r
    if sc.method == "LINEAR":
        return _apply(inp, sc, sc.asset_shocks, {}, ["user-given asset returns"], None)
    if sc.method == "HISTORICAL":
        assert sc.start and sc.end
        hist: dict[str, float] = {}
        notes = [f"actual returns {sc.start} -> {sc.end}"]
        actual_f: dict[str, float] = {}
        for f in inp.factors:
            v = _period_return(inp.closes.get(f.symbol, {}), sc.start, sc.end)
            if v is not None and f.kind == "RETURN" and f"F:{f.key}" in model.idx:
                actual_f[f.key] = v
        proxy_moves: dict[str, float] = {}
        if actual_f:
            proxy_moves, _, _ = model.conditional(actual_f)
        proxied = []
        for s in [*inp.weights, *(o.underlying for o in inp.options)]:
            v = _period_return(inp.closes.get(s, {}), sc.start, sc.end)
            if v is None and s in proxy_moves:
                v = proxy_moves[s]
                proxied.append(s)
            if v is not None:
                hist[s] = v
        if proxied:
            notes.append(f"PROXY (no history in the window, conditional on replayed factors): "
                         f"{', '.join(sorted(set(proxied)))}")  # fmt: skip
        r = _apply(inp, sc, hist, actual_f, notes, None)
        r["proxied"] = sorted(set(proxied))
        return r
    if sc.method == "CORRELATION":
        return _correlation(model, inp, sc)
    raise RiskError(f"unknown stress method {sc.method}")


def _correlation(model: _Model, inp: StressInput, sc: Scenario) -> dict[str, Any]:
    a = model.assets
    if not a or not model.cov:
        raise RiskError("no aligned assets")
    cov = [[model.cov[model.idx[x]][model.idx[y]] for y in a] for x in a]
    vols = [math.sqrt(max(cov[i][i], 0.0)) for i in range(len(a))]
    corr = cv.correlation(cov)
    th = sc.theta
    stressed = cv.from_correlation(
        [[(1 - th) * corr[i][j] + th for j in range(len(a))] for i in range(len(a))], vols
    )
    w = [inp.weights.get(s, 0.0) for s in a]
    z = NormalDist().inv_cdf(0.95)

    def summary(m: list[list[float]]) -> dict[str, Any]:
        v = cv.quad(w, m)
        sw = cv.mat_vec(m, w)
        sd = math.sqrt(max(v, 0.0))
        rc = {a[i]: w[i] * sw[i] / v for i in range(len(a))} if v > 0 else {}
        sec: dict[str, float] = {}
        for s, x in rc.items():
            k = inp.sectors.get(s, "UNCLASSIFIED")
            sec[k] = sec.get(k, 0.0) + x
        return {"var_95_1d": z * sd, "volatility_annual": sd * math.sqrt(252),
                "risk_contribution": rc, "sector_risk_contribution": sec}  # fmt: skip

    before, after = summary(cov), summary(stressed)
    return {
        "key": sc.key, "label": sc.label, "method": sc.method, "group": sc.group,
        "theta": th, "formula": "C' = (1 - theta) C + theta 11'",
        "before": before, "after": after,
        "var_change": after["var_95_1d"] - before["var_95_1d"],
        "pnl": None, "status": OK,
    }  # fmt: skip
