"""Risk engine (WP8-3, `risk-engine-v1`): volatility, drawdown, correlation, concentration and
liquidity - the five risk dimensions of roadmap Phase 8. Every metric carries its own status; a
metric that cannot be computed honestly is None with a reason, never 0.

Formulas (r = daily simple returns, N = 252 periods per year):
    volatility       = sample stdev(r) * sqrt(N)
    level path       L_0 = 1, L_t = L_{t-1} (1 + r_t)
    max drawdown     = min_t (L_t / max_{s<=t} L_s - 1)      (<= 0)
    current drawdown = L_T / max_s L_s - 1
    correlation      = Pearson on the aligned (common) sessions; zero variance -> None
    covariance       = sample covariance (n - 1); portfolio vol = sqrt(w' S w * N)
    concentration    = max position weight, top-5 weight, HHI = sum w_i^2 over the risky
                       positions' NORMALISED weights, effective N = 1 / HHI, sector weights and
                       sector HHI (of total value)
    liquidity        ADV_i = mean(close * volume) over the last ADV_WINDOW known sessions (every
                       one must have a volume); days to liquidate = value_i / (participation ADV_i)
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from math import sqrt
from statistics import mean, stdev
from types import MappingProxyType

from pqp.portfolio.contract import (
    MAX_PRICE_AGE_DAYS,
    PortfolioInput,
    PortfolioSnapshot,
    known_points,
    snapshot,
    utc_date,
)
from pqp.portfolio.returns import (
    DEFAULT_WINDOW,
    MIN_OBS,
    AlignedReturns,
    align,
    portfolio_returns,
    returns_of,
)
from pqp.portfolio.types import (
    CALIBRATION,
    PERIODS_PER_YEAR,
    NonFinite,
    Status,
    chk,
    finite,
    worst,
)

VERSION = "risk-engine-v1"
ADV_WINDOW = 20  # UNVALIDATED
DEFAULT_PARTICIPATION = 0.10  # share of ADV that could be traded per day (UNVALIDATED)


# ---- elementary, reusable on any series (also Phase 7 equity curves) --------------------------


def volatility(returns: Sequence[float]) -> float | None:
    if len(returns) < 2:
        return None
    return chk("volatility", stdev(returns) * sqrt(PERIODS_PER_YEAR))


def levels(returns: Sequence[float], start: float = 1.0) -> list[float]:
    out, lv = [start], start
    for r in returns:
        lv = chk("level", lv * (1 + r))
        out.append(lv)
    return out


def drawdowns(path: Sequence[float]) -> tuple[float, float] | None:
    """(max drawdown, current drawdown) of a positive level path; None if < 2 points or any level
    is not a positive finite number (a path through 0 has no defined drawdown afterwards)."""
    if len(path) < 2 or not all(finite(x) and x > 0 for x in path):
        return None
    peak, mdd = path[0], 0.0
    for x in path:
        peak = max(peak, x)
        mdd = min(mdd, x / peak - 1)
    return mdd, path[-1] / peak - 1


def correlation(x: Sequence[float], y: Sequence[float]) -> float | None:
    n = len(x)
    if n != len(y) or n < 3:
        return None
    mx, my = mean(x), mean(y)
    sxy = sum((a - mx) * (b - my) for a, b in zip(x, y, strict=True))
    sxx = sum((a - mx) ** 2 for a in x)
    syy = sum((b - my) ** 2 for b in y)
    if sxx <= 0 or syy <= 0:
        return None
    c = chk("correlation", sxy / sqrt(sxx * syy))
    if abs(c) > 1 + 1e-9:  # mathematically impossible: a numerical failure, never clipped
        raise NonFinite(f"correlation {c!r} outside [-1, 1]")
    return max(-1.0, min(1.0, c))  # only removes rounding of the last bits


def covariance_matrix(aligned: AlignedReturns) -> tuple[tuple[float, ...], ...]:
    cols = list(zip(*aligned.matrix, strict=True)) if aligned.matrix else []
    n = len(aligned.matrix)
    if n < 2:
        raise ValueError("covariance needs at least 2 aligned observations")
    means = [mean(c) for c in cols]
    return tuple(tuple(chk("covariance", sum((ci[t] - means[i]) * (cj[t] - means[j])
                                              for t in range(n)) / (n - 1))
                       for j, cj in enumerate(cols)) for i, ci in enumerate(cols))  # fmt: skip


def quad_form(w: Sequence[float], cov: Sequence[Sequence[float]]) -> float:
    return chk("w'Sw", sum(w[i] * cov[i][j] * w[j] for i in range(len(w)) for j in range(len(w))))


# ---- report ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Metric:
    name: str
    value: float | None
    status: Status
    reason: str = ""


@dataclass(frozen=True, slots=True)
class InstrumentRisk:
    instrument_id: int
    symbol: str
    volatility: Metric
    max_drawdown: Metric
    adv: Metric  # average daily dollar volume
    days_to_liquidate: Metric


@dataclass(frozen=True, slots=True)
class RiskReport:
    as_of: str
    status: Status
    snapshot: PortfolioSnapshot
    portfolio_volatility: Metric  # from the constant-weight historical return series
    portfolio_volatility_cov: Metric  # sqrt(w' S w N): consistency check of the above
    portfolio_max_drawdown: Metric
    portfolio_current_drawdown: Metric
    average_correlation: Metric
    max_position_weight: Metric
    top5_weight: Metric
    hhi: Metric
    effective_n: Metric
    max_sector_weight: Metric
    sector_hhi: Metric
    max_days_to_liquidate: Metric
    instruments: tuple[InstrumentRisk, ...]
    correlations: tuple[tuple[int, int, float | None], ...]
    covariance_ids: tuple[int, ...]
    covariance: tuple[tuple[float, ...], ...]
    observations: int
    flags: tuple[str, ...]
    calibration: str = CALIBRATION
    version: str = VERSION
    weights: Mapping[int, float] = field(default_factory=dict)  # risky position weights


def _m(name: str, value: float | None, reason: str = "") -> Metric:
    if value is None:
        return Metric(name, None, Status.INSUFFICIENT_DATA, reason or "not computable")
    return Metric(name, chk(name, value), Status.OK)


def _adv(inp: PortfolioInput, iid: int) -> tuple[float | None, str]:
    pts = known_points(inp.market[iid], inp.as_of)[-ADV_WINDOW:]
    if len(pts) < ADV_WINDOW:
        return None, f"{len(pts)} sessions < {ADV_WINDOW}"
    if any(p.volume is None for p in pts):
        return None, "volume missing in the ADV window"
    return chk("ADV", mean(p.close * (p.volume or 0.0) for p in pts)), ""


def risk_report(inp: PortfolioInput, window: int = DEFAULT_WINDOW, min_obs: int = MIN_OBS,
                participation: float = DEFAULT_PARTICIPATION) -> RiskReport:  # fmt: skip
    if not finite(participation) or not 0 < participation <= 1:
        raise ValueError("participation must be in (0, 1]")
    snap = snapshot(inp)
    na = Metric("n/a", None, snap.status, "portfolio snapshot not valued")

    def empty(status: Status, flags: Sequence[str]) -> RiskReport:
        return RiskReport(snap.as_of, status, snap, na, na, na, na, na, na, na, na, na, na, na,
                          na, (), (), (), (), 0, tuple(flags))  # fmt: skip

    if snap.status is Status.INVALID_INPUT:
        return empty(Status.INVALID_INPUT, ["INVALID_INPUT: see snapshot.errors"])
    if snap.total_value is None or snap.total_value <= 0:
        return empty(worst([snap.status, Status.INSUFFICIENT_DATA]),
                     [*snap.flags, "NO_TOTAL_VALUE: risk not computed"])  # fmt: skip
    flags = list(snap.flags)
    try:
        weights = {p.instrument_id: p.weight or 0.0 for p in snap.positions}
        series = [returns_of(inp.market[p.instrument_id], inp.as_of, window, min_obs)
                  for p in snap.positions]  # fmt: skip
        inst_rows: list[InstrumentRisk] = []
        max_days: float | None = 0.0
        days_reason = ""
        for p, rs in zip(snap.positions, series, strict=True):
            vol = volatility(rs.returns) if rs.status is Status.OK else None
            dd = drawdowns(levels(rs.returns)) if rs.status is Status.OK else None
            adv, why = _adv(inp, p.instrument_id)
            days = None
            if adv is not None and adv > 0 and p.market_value is not None:
                days = chk("days to liquidate", p.market_value / (participation * adv))
            elif adv is not None and adv <= 0:
                why = "zero traded value in the ADV window"
            if days is None:
                max_days, days_reason = None, f"{p.symbol}: {why or 'not computable'}"
            elif max_days is not None:
                max_days = max(max_days, days)
            inst_rows.append(InstrumentRisk(
                p.instrument_id, p.symbol, _m("volatility", vol, rs.reason),
                _m("max_drawdown", None if dd is None else dd[0], rs.reason),
                _m("adv", adv, why), _m("days_to_liquidate", days, why)))  # fmt: skip
        missing = [p.symbol for p, s in zip(snap.positions, series, strict=True)
                   if s.status is not Status.OK]  # fmt: skip
        if missing:
            flags.append(f"SHORT_HISTORY: {', '.join(missing)} - portfolio-level history metrics "
                         "not computed")  # fmt: skip
        datas = [inp.market[p.instrument_id] for p in snap.positions]
        al = align(datas, inp.as_of, window, min_obs) if datas and not missing else None
        gappy = [p.symbol for p, s in zip(snap.positions, series, strict=True) if s.gaps]
        if gappy:
            flags.append(f"PRICE_GAPS (> 4 calendar days between known points): {', '.join(gappy)}")
        pvol = pvol_cov = pmdd = pcdd = avg_corr = None
        reason = "history missing for some positions" if missing else ""
        corr_rows: list[tuple[int, int, float | None]] = []
        cov: tuple[tuple[float, ...], ...] = ()
        if al is not None and al.status is Status.OK:
            pr = portfolio_returns(al, weights)
            pvol = volatility(pr)
            dd = drawdowns(levels(pr))
            pmdd, pcdd = (dd[0], dd[1]) if dd is not None else (None, None)
            cov = covariance_matrix(al)
            w = [weights[i] for i in al.ids]
            q = quad_form(w, cov)
            if q < -1e-12:
                raise NonFinite(f"w'Sw negative ({q!r}): covariance not positive semi-definite")
            pvol_cov = sqrt(max(q, 0.0) * PERIODS_PER_YEAR)
            cols = list(zip(*al.matrix, strict=True))
            vals = []
            for i in range(len(al.ids)):
                for j in range(i + 1, len(al.ids)):
                    c = correlation(cols[i], cols[j])
                    corr_rows.append((al.ids[i], al.ids[j], c))
                    if c is not None:
                        vals.append(c)
            avg_corr = mean(vals) if vals else None
        elif al is not None:
            reason = al.reason
        pos_w = [p.weight or 0.0 for p in snap.positions]
        risky = sum(pos_w)
        norm = [x / risky for x in pos_w] if risky > 0 else []
        hhi = sum(x * x for x in norm) if norm else None
        sec_w = list(snap.sectors.values())
        status = Status.OK
        if missing or (al is not None and al.status is not Status.OK) or max_days is None:
            status = Status.PARTIAL
        if al is not None and al.sessions and (
                utc_date(inp.as_of) - al.sessions[-1]).days > MAX_PRICE_AGE_DAYS:  # fmt: skip
            # R8-01: the common history ends long before as_of (one stale series)
            flags.append(f"RISK_WINDOW_ENDS:{al.sessions[-1].isoformat()} (stale common history)")
            status = Status.PARTIAL
        if pvol is None or hhi is None:  # R8-13: core metrics missing -> never plain OK
            flags.append("CORE_METRICS_MISSING: portfolio volatility / concentration unknown")
            status = worst([status, Status.PARTIAL])
        status = worst([status, snap.status])
        if max_days is None:
            flags.append(f"LIQUIDITY_UNKNOWN: {days_reason}")
        return RiskReport(
            snap.as_of, status, snap, _m("portfolio_volatility", pvol, reason),
            _m("portfolio_volatility_cov", pvol_cov, reason),
            _m("portfolio_max_drawdown", pmdd, reason),
            _m("portfolio_current_drawdown", pcdd, reason),
            _m("average_correlation", avg_corr, reason or "fewer than two positions"),
            _m("max_position_weight", max(pos_w) if pos_w else None, "no positions"),
            _m("top5_weight", sum(sorted(pos_w, reverse=True)[:5]) if pos_w else None),
            _m("hhi", hhi, "no positions"), _m("effective_n", 1 / hhi if hhi else None),
            _m("max_sector_weight", max(sec_w) if sec_w else None, "no positions"),
            _m("sector_hhi", sum(x * x for x in sec_w) if sec_w else None),
            _m("max_days_to_liquidate", max_days, days_reason), tuple(inst_rows),
            tuple(corr_rows), al.ids if al is not None and cov else (), cov,
            len(al.sessions) if al is not None else 0, tuple(dict.fromkeys(flags)),
            weights=MappingProxyType(weights),
        )  # fmt: skip
    except NonFinite as exc:
        return empty(Status.INVALID_INPUT, [*flags, f"INVALID_INPUT: {exc}"])


@dataclass(frozen=True, slots=True)
class CurveRisk:
    status: Status
    volatility: float | None
    max_drawdown: float | None
    current_drawdown: float | None
    observations: int
    reason: str = ""


def equity_curve_risk(equity: Sequence[float], min_obs: int = MIN_OBS) -> CurveRisk:
    """Volatility / drawdown of any positive equity curve (e.g. a Phase 7 back-test)."""
    if not all(finite(x) and x > 0 for x in equity):
        return CurveRisk(Status.INVALID_INPUT, None, None, None, len(equity),
                         "equity must be positive finite numbers")  # fmt: skip
    if len(equity) - 1 < min_obs:
        return CurveRisk(Status.INSUFFICIENT_DATA, None, None, None, len(equity),
                         f"{len(equity) - 1} returns < {min_obs}")  # fmt: skip
    try:  # RR-05: extreme but finite curves give a controlled error, never an exception
        rets = [chk("curve return", equity[i] / equity[i - 1] - 1) for i in range(1, len(equity))]
        dd = drawdowns([float(x) for x in equity])
        assert dd is not None
        return CurveRisk(Status.OK, volatility(rets), dd[0], dd[1], len(equity))
    except (NonFinite, ArithmeticError, AttributeError) as exc:
        return CurveRisk(Status.INVALID_INPUT, None, None, None, len(equity), str(exc))
