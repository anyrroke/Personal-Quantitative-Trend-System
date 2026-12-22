"""Step 4: Momentum Score (momentum-v1; spec v1.1 sections A-I with the v1.2 decisions).

Missing factors / families / periods enter as the neutral value 0 with unchanged denominators;
only NOT_APPLICABLE items leave a denominator. Weights and thresholds are UNVALIDATED priors.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from math import sqrt

from pqp.calendar import ExchangeCalendar, get_calendar
from pqp.core.asset_profiles import profile_for
from pqp.core.enums import AssetType, Interval
from pqp.factors import indicators as ind
from pqp.factors.params import MOMENTUM_V1, MomentumSpec, PeriodParams
from pqp.factors.quality import Prepared, aggregate_weekly, prepare, with_flag, with_outlier_factor
from pqp.factors.scoring import confidence_level, round2
from pqp.factors.types import (
    PERIODS,
    ConfidenceLevel,
    FactorInput,
    FactorStatus,
    FactorValue,
    MomentumResult,
    PeriodScore,
    PriceSeries,
)
from pqp.factors.validation import validate_input

NOISE = 1e-9  # relative price tolerance for direction tests

FAMILY_FACTORS: Mapping[str, tuple[str, ...]] = {
    "T": ("PM", "EMA"),
    "R": ("RS_mkt", "RS_sec"),
    "V": ("DV", "VWAP"),
    "B": ("BO",),
    "O": ("RSI", "MACD"),
}
FAMILY_LABEL = {"T": "趋势", "R": "相对强弱", "V": "量能", "B": "突破", "O": "振荡确认"}
FACTOR_LABEL = {
    "PM": "波动率标准化收益",
    "EMA": "均线排列",
    "RS_mkt": "相对市场强弱",
    "RS_sec": "相对行业强弱",
    "DV": "方向性量能",
    "VWAP": "VWAP 偏离",
    "BO": "突破确认",
    "RSI": "RSI",
    "MACD": "MACD 柱",
}


@dataclass(frozen=True, slots=True)
class _Factor:
    name: str
    s: float | None  # None unless status OK
    raw: float | None
    status: FactorStatus
    note: str | None = None


def _ok(name: str, s: float, raw: float | None, note: str | None = None) -> _Factor:
    return _Factor(name, s, raw, FactorStatus.OK, note)


def _no(name: str, status: FactorStatus, note: str | None = None) -> _Factor:
    return _Factor(name, None, None, status, note)


# ---- preparation --------------------------------------------------------------------------------


def prepare_periods(
    series: Mapping[Interval, PriceSeries] | None,
    inp: FactorInput,
    spec: MomentumSpec,
    cal: ExchangeCalendar,
) -> dict[Interval, Prepared]:
    series = series or {}
    out: dict[Interval, Prepared] = {}
    for interval in PERIODS:
        pp = spec.periods[interval]
        if interval is Interval.W1:
            daily_pp = spec.periods[Interval.D1]
            daily = prepare(
                series.get(Interval.D1), Interval.D1, inp.as_of, cal, daily_pp.max_lag,
                daily_pp.min_history, spec.quality,
            )  # fmt: skip
            out[interval] = aggregate_weekly(
                daily, inp.as_of, cal, pp.max_lag, pp.min_history, spec.quality
            )
        else:
            out[interval] = prepare(
                series.get(interval), interval, inp.as_of, cal, pp.max_lag, pp.min_history,
                spec.quality,
            )  # fmt: skip
    return out


# ---- per-period factor computation -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Columns:
    o: list[float]
    h: list[float]
    lo: list[float]
    c: list[float]
    v: list[float | None]


def _columns(p: Prepared) -> _Columns:
    return _Columns(
        [b.open for b in p.bars],
        [b.high for b in p.bars],
        [b.low for b in p.bars],
        [b.close for b in p.bars],
        [b.volume for b in p.bars],
    )


def eligible_returns(p: Prepared, closes: Sequence[float]) -> list[tuple[int, float]]:
    """(index, log return) for bars whose previous kept bar is in the same session."""
    return [
        (i, ind.log_return(closes[i - 1], closes[i]))
        for i in range(1, len(closes))
        if not p.session_first[i]
    ]


def volume_baseline(p: Prepared, vols: Sequence[float | None], j: int, k: int) -> float | None:
    """Mean volume of the same time slot over the previous k sessions (needs >= k/2 samples)."""
    day = p.session_date[j]
    prior = [d for d in p.sessions if d < day][-k:]
    want = set(prior)
    samples = [
        vols[i]
        for i in range(len(p.bars))
        if p.session_date[i] in want and p.slot_minutes[i] == p.slot_minutes[j]
    ]
    values = [x for x in samples if x is not None]
    if len(values) * 2 < k:
        return None
    return sum(values) / len(values)


def relative_volume_bar(
    p: Prepared, vols: Sequence[float | None], j: int, pp: PeriodParams
) -> float | None:
    vj = vols[j]
    if vj is None:
        return None
    if p.interval.is_intraday:
        base = volume_baseline(p, vols, j, pp.volume_base_sessions)
    else:
        prev = vols[max(0, j - pp.volume_base_bars) : j]
        if len(prev) < pp.volume_base_bars or any(x is None for x in prev):
            return None
        base = sum(x or 0.0 for x in prev) / len(prev)
    if base is None or base <= 0:
        return None
    return vj / base


def _relative_volume_window(
    p: Prepared, vols: Sequence[float | None], window: range, pp: PeriodParams
) -> float | None:
    if p.interval.is_intraday:
        bases = [volume_baseline(p, vols, j, pp.volume_base_sessions) for j in window]
        if any(b is None for b in bases):
            return None
        denom = sum(b or 0.0 for b in bases)
        num = sum(vols[j] or 0.0 for j in window)
    else:
        start = window.start
        prev = vols[max(0, start - pp.volume_base_bars) : start]
        if len(prev) < pp.volume_base_bars or any(x is None for x in prev):
            return None
        denom = sum(x or 0.0 for x in prev) / len(prev)
        num = sum(vols[j] or 0.0 for j in window) / len(window)
    if denom <= 0:
        return None
    return num / denom


def _period_factors(
    p: Prepared,
    market: Prepared | None,
    sector: Prepared | None,
    asset_type: AssetType,
    pp: PeriodParams,
    spec: MomentumSpec,
) -> tuple[list[_Factor], Prepared]:
    cols = _columns(p)
    c, h, lo, v = cols.c, cols.h, cols.lo, cols.v
    t = len(c) - 1
    has_volume = profile_for(asset_type).expects_volume
    abs_floor = spec.vol_floor.for_interval(p.interval)
    qp = spec.quality
    factors: list[_Factor] = []

    # volatility (B)
    rets = eligible_returns(p, c)
    sigma: ind.Sigma | None = None
    if len(rets) >= qp.min_returns:
        values = [r for _, r in rets]
        sigma = ind.floored_sigma(
            values[-pp.sigma_window :], values[-pp.sigma_long_window :], abs_floor,
            qp.sigma_long_share, qp.winsor_sigma,
        )  # fmt: skip
        if sigma.low_vol:
            p = with_flag(p, "LOW_VOL")
        span = max(L + skip for L, skip in pp.pm)
        scoring = [r for i, r in rets if i > t - span]
        outlier = any(abs(r - sigma.median) > qp.outlier_sigma * sigma.value for r in scoring)
        p = with_outlier_factor(p, outlier, qp.outlier_factor)
    # ATR floor tied to the C6 volatility floor (price units), so float noise is never amplified
    atr = [
        None if a is None else max(a, abs_floor * c[i])
        for i, a in enumerate(ind.atr_wilder(h, lo, c, 14, p.session_first))
    ]
    atr_t = atr[t]
    tol = NOISE * c[t]  # price differences below this are float64 noise, not a direction

    # T: PM
    if sigma is None:
        factors.append(_no("PM", FactorStatus.INSUFFICIENT_HISTORY))
    elif sigma.degenerate:
        factors.append(_no("PM", FactorStatus.DEGENERATE, "constant prices"))
    else:
        parts: list[tuple[float, float]] = []
        for L, skip in pp.pm:
            end, start = p.back(skip), p.back(skip + L)
            if end is None or start is None or start >= end:
                parts = []
                break
            z = ind.log_return(c[start], c[end]) / (sigma.value * sqrt(L))
            parts.append((z, ind.normalize(z, spec.k_pm)))
        if parts:
            factors.append(
                _ok("PM", ind.mean([s for _, s in parts]), ind.mean([z for z, _ in parts]))
            )
        else:
            factors.append(_no("PM", FactorStatus.INSUFFICIENT_HISTORY))

    # T: EMA alignment
    nf, nm, ns = pp.ema
    if len(c) < 3 * ns or atr_t is None or t - spec.ema_slope_lag < 0:
        factors.append(_no("EMA", FactorStatus.INSUFFICIENT_HISTORY))
    else:
        ef, em, es = ind.ema(c, nf)[t], ind.ema(c, nm), ind.ema(c, ns)[t]
        em_t, em_lag = em[t], em[t - spec.ema_slope_lag]
        assert ef is not None and em_t is not None and es is not None and em_lag is not None
        a = (ind.sgn(c[t] - ef, tol) + ind.sgn(ef - em_t, tol) + ind.sgn(em_t - es, tol)) / 3
        slope = (em_t - em_lag) / atr_t
        s = 0.6 * a + 0.4 * ind.normalize(slope, spec.k_ema_slope)
        factors.append(_ok("EMA", s, slope))

    # R: relative strength
    for name, bench in (("RS_mkt", market), ("RS_sec", sector)):
        factors.append(_relative_strength(name, p, bench, pp, spec, abs_floor))

    # V: directional volume and VWAP
    if not has_volume:
        factors.append(_no("DV", FactorStatus.NOT_APPLICABLE, "instrument has no volume"))
        factors.append(_no("VWAP", FactorStatus.NOT_APPLICABLE, "instrument has no volume"))
    else:
        factors.append(_directional_volume(p, c, v, pp))
        factors.append(_vwap(p, cols, atr_t, pp, spec))

    # B: breakout
    factors.append(_breakout(p, cols, atr, has_volume, pp, spec))

    # O: RSI and MACD
    rsi = ind.rsi_wilder(c, 14)[t]
    if rsi is None:
        factors.append(_no("RSI", FactorStatus.INSUFFICIENT_HISTORY))
    else:
        factors.append(_ok("RSI", ind.clip((rsi - 50) / 20, -1.0, 1.0), rsi))
    hist = ind.macd_histogram(c)
    lag = t - spec.macd_slope_lag
    if atr_t is None or hist[t] is None or lag < 0 or hist[lag] is None:
        factors.append(_no("MACD", FactorStatus.INSUFFICIENT_HISTORY))
    else:
        h_t, h_lag = hist[t], hist[lag]
        assert h_t is not None and h_lag is not None
        s = 0.7 * ind.normalize(h_t / atr_t, spec.k_macd) + 0.3 * ind.sgn(h_t - h_lag, tol)
        factors.append(_ok("MACD", s, h_t / atr_t))
    return factors, p


def _relative_strength(
    name: str,
    p: Prepared,
    bench: Prepared | None,
    pp: PeriodParams,
    spec: MomentumSpec,
    abs_floor: float,
) -> _Factor:
    if bench is None or not bench.bars:
        return _no(name, FactorStatus.MISSING, "no benchmark supplied")
    if not bench.usable:
        return _no(name, FactorStatus.MISSING, f"benchmark {bench.quality.status.value}")
    if bench.bars[-1].ts != p.bars[-1].ts:
        return _no(name, FactorStatus.MISSING, "benchmark not aligned with the last bar")
    b_close = {b.ts: b.close for b in bench.bars}
    common = [
        (i, b_close[bar.ts]) for i, bar in enumerate(p.bars) if bar.ts in b_close
    ]  # (instrument index, benchmark close)
    L = pp.rs_lookback
    if len(common) < max(L, 20) + 1:
        return _no(name, FactorStatus.INSUFFICIENT_HISTORY)
    c = [bar.close for bar in p.bars]
    diffs = [
        ind.log_return(c[common[k - 1][0]], c[common[k][0]])
        - ind.log_return(common[k - 1][1], common[k][1])
        for k in range(1, len(common))
        if not p.session_first[common[k][0]]
    ]
    if len(diffs) < spec.quality.min_returns:
        return _no(name, FactorStatus.INSUFFICIENT_HISTORY)
    sd = ind.floored_sigma(
        diffs[-pp.sigma_window :], diffs[-pp.sigma_long_window :], abs_floor,
        spec.quality.sigma_long_share, spec.quality.winsor_sigma,
    )  # fmt: skip
    if sd.degenerate:
        return _no(name, FactorStatus.DEGENERATE, "instrument and benchmark move identically")
    (i_t, b_t), (i_l, b_l) = common[-1], common[-1 - L]
    z = (ind.log_return(c[i_l], c[i_t]) - ind.log_return(b_l, b_t)) / (sd.value * sqrt(L))
    return _ok(name, ind.normalize(z, spec.k_rs), z)


def _directional_volume(
    p: Prepared, c: Sequence[float], v: Sequence[float | None], pp: PeriodParams
) -> _Factor:
    t = len(c) - 1
    window = range(t - pp.dv_window + 1, t + 1)
    if window.start < 1:
        return _no("DV", FactorStatus.INSUFFICIENT_HISTORY)
    vols = [v[j] for j in window]
    if any(x is None for x in vols):
        return _no("DV", FactorStatus.MISSING, "volume missing in the window")
    up, _down, total = ind.volume_direction(
        [c[j - 1] for j in window], [c[j] for j in window], [x or 0.0 for x in vols]
    )
    if total <= 0:
        return _no("DV", FactorStatus.MISSING, "no volume in the window")
    rv = _relative_volume_window(p, v, window, pp)
    if rv is None:
        return _no("DV", FactorStatus.INSUFFICIENT_HISTORY, "no volume baseline")
    dvr = up / total
    return _ok("DV", (2 * dvr - 1) * ind.volume_gain(rv), dvr)


def _vwap(
    p: Prepared, cols: _Columns, atr_t: float | None, pp: PeriodParams, spec: MomentumSpec
) -> _Factor:
    if pp.vwap == "none":
        return _no("VWAP", FactorStatus.NOT_APPLICABLE, "no VWAP for this period")
    if atr_t is None:
        return _no("VWAP", FactorStatus.INSUFFICIENT_HISTORY)
    t = len(cols.c) - 1
    if pp.vwap == "session":
        idx = [i for i in range(t + 1) if p.session_date[i] == p.session_date[t]]
    else:
        if t + 1 < 20:
            return _no("VWAP", FactorStatus.INSUFFICIENT_HISTORY)
        idx = list(range(t - 19, t + 1))
    vols = [cols.v[i] for i in idx]
    if any(x is None for x in vols):
        return _no("VWAP", FactorStatus.MISSING, "volume missing")
    total = sum(x or 0.0 for x in vols)
    if total <= 0:
        return _no("VWAP", FactorStatus.MISSING, "no volume")
    vwap = sum((cols.h[i] + cols.lo[i] + cols.c[i]) / 3 * (cols.v[i] or 0.0) for i in idx) / total
    d = (cols.c[t] - vwap) / atr_t
    return _ok("VWAP", ind.normalize(d, spec.k_vwap), d)


def _breakout(
    p: Prepared,
    cols: _Columns,
    atr: Sequence[float | None],
    has_volume: bool,
    pp: PeriodParams,
    spec: MomentumSpec,
) -> _Factor:
    c, h, lo = cols.c, cols.h, cols.lo
    t = len(c) - 1
    n, hold, decay = pp.bo_n, pp.bo_hold, pp.bo_decay
    if t - n < 0 or atr[t] is None:
        return _no("BO", FactorStatus.INSUFFICIENT_HISTORY)
    note = None if has_volume else "BO_NO_VOLUME"
    for j in range(t, max(n, t - (decay + hold)) - 1, -1):
        atr_j = atr[j]
        if atr_j is None or h[j] <= lo[j]:
            continue
        if has_volume:
            rv1 = relative_volume_bar(p, cols.v, j, pp)
            volume_ok = rv1 is not None and rv1 >= spec.bo_rv_min
        else:
            volume_ok = True
        rng = h[j] - lo[j]
        up_level, down_level = max(h[j - n : j]), min(lo[j - n : j])
        up = (
            c[j] > up_level + spec.bo_atr_buffer * atr_j
            and volume_ok
            and (c[j] - lo[j]) >= spec.bo_close_location * rng
        )
        down = (
            c[j] < down_level - spec.bo_atr_buffer * atr_j
            and volume_ok
            and (h[j] - c[j]) >= spec.bo_close_location * rng
        )
        if not (up or down):
            continue
        sign = 1 if up else -1
        level = up_level if up else down_level
        after = range(j + 1, min(j + hold, t) + 1)
        failed = [i for i in after if (c[i] < level if up else c[i] > level)]
        if failed:
            s = -sign * spec.bo_failed_value * max(0.0, 1 - (t - failed[0]) / decay)
            return _ok("BO", s, float(-sign), "failed breakout" if up else "failed breakdown")
        if j + hold > t:
            return _ok("BO", 0.0, 0.0, "BO_PENDING")
        age = t - (j + hold)
        return _ok("BO", sign * max(0.0, 1 - age / decay), float(sign), note)
    return _ok("BO", 0.0, 0.0, note)


# ---- aggregation --------------------------------------------------------------------------------


def _family_scores(
    factors: Sequence[_Factor], spec: MomentumSpec
) -> tuple[dict[str, float], dict[str, float], dict[str, FactorStatus], dict[str, float]]:
    """s_F, cov_F, family status, and each factor's in-family weight share."""
    by_name = {f.name: f for f in factors}
    s_f: dict[str, float] = {}
    cov: dict[str, float] = {}
    status: dict[str, FactorStatus] = {}
    share: dict[str, float] = {}
    for fam, names in FAMILY_FACTORS.items():
        w = {n: (spec.rs_weights[n] if fam == "R" else 1.0) for n in names}
        app = [n for n in names if by_name[n].status is not FactorStatus.NOT_APPLICABLE]
        if not app:
            status[fam] = FactorStatus.NOT_APPLICABLE
            continue
        denom = sum(w[n] for n in app)
        ok = [n for n in app if by_name[n].status is FactorStatus.OK]
        s_f[fam] = sum(w[n] * (by_name[n].s or 0.0) for n in ok) / denom
        cov[fam] = sum(w[n] for n in ok) / denom
        status[fam] = FactorStatus.OK if ok else FactorStatus.MISSING
        for n in app:
            share[n] = w[n] / denom
    return s_f, cov, status, share


def combine_periods(
    scores: Mapping[Interval, float], spec: MomentumSpec
) -> tuple[float, float, float, float]:
    """(S, A, lambda, score) from per-period S_p (unavailable periods enter as 0).

    S uses the fixed weight total (100), so missing periods never inflate the others.
    A = |sum w d| / sum w |d| over directional periods (dead zone inclusive at the edge);
    A = 1 when no period has a direction. lambda = floor + (1 - floor) * A.
    """
    total = sum(spec.period_weights[i] for i in PERIODS)
    s = sum(spec.period_weights[i] * scores.get(i, 0.0) for i in PERIODS) / total
    d = {}
    for i in PERIODS:
        v = scores.get(i, 0.0)
        d[i] = ind.sgn(v) if abs(v) >= spec.direction_dead_zone else 0
    d_plus = sum(spec.period_weights[i] * abs(d[i]) for i in PERIODS)
    agreement = abs(sum(spec.period_weights[i] * d[i] for i in PERIODS)) / d_plus if d_plus else 1.0
    lam = spec.shrink_floor + (1 - spec.shrink_floor) * agreement
    return s, agreement, lam, 50 + 50 * lam * s


def narrow_support(fam_pts: Mapping[str, float], score: float, spec: MomentumSpec) -> bool:
    """C9: |M - 50| >= 10 and the largest supporting family holds >= 75% of the support."""
    direction = ind.sgn(score - 50)
    support = [
        direction * p for p in fam_pts.values() if direction * p >= spec.narrow_family_points
    ]
    return (
        abs(score - 50) >= spec.narrow_min_deviation
        and bool(support)
        and max(support) >= spec.narrow_share * sum(support)
    )


def momentum_grade(score: float) -> str:
    if score >= 80:
        return "STRONG_UP"
    if score >= 60:
        return "UP"
    if score > 40:
        return "NEUTRAL"
    if score > 20:
        return "DOWN"
    return "STRONG_DOWN"


def compute_momentum(inp: FactorInput, spec: MomentumSpec = MOMENTUM_V1) -> MomentumResult:
    validate_input(inp)
    cal = get_calendar(inp.calendar_code)
    inst = prepare_periods(inp.series, inp, spec, cal)
    market = prepare_periods(inp.market_benchmark, inp, spec, cal) if inp.market_benchmark else {}
    sector = prepare_periods(inp.sector_benchmark, inp, spec, cal) if inp.sector_benchmark else {}
    asset_type = next(
        (s.asset_type for s in inp.series.values()), AssetType.STOCK
    )  # all series describe one instrument

    periods: dict[Interval, PeriodScore] = {}
    period_factors: dict[Interval, list[_Factor]] = {}
    shares: dict[Interval, tuple[dict[str, float], dict[str, float]]] = {}
    flags: list[str] = []
    for interval in PERIODS:
        p = inst[interval]
        pp = spec.periods[interval]
        if not p.usable:
            periods[interval] = PeriodScore(interval, False, 0.0, 0.0, p.quality, {}, {})
            flags.append(f"{interval.value}:{p.quality.status.value}")
            continue
        factors, p = _period_factors(
            p, market.get(interval), sector.get(interval), asset_type, pp, spec
        )
        s_f, cov_f, fam_status, share = _family_scores(factors, spec)
        app = [f for f in FAMILY_FACTORS if fam_status[f] is not FactorStatus.NOT_APPLICABLE]
        w_app = sum(spec.family_weights[f] for f in app)
        cov_p = sum(spec.family_weights[f] * cov_f[f] for f in app) / w_app
        available = cov_p > 0
        s_p = sum(spec.family_weights[f] * s_f[f] for f in app) / w_app if available else 0.0
        fam_weight = {f: spec.family_weights[f] / w_app for f in app}
        periods[interval] = PeriodScore(
            interval, available, s_p, cov_p if available else 0.0, p.quality,
            {f: s_f[f] for f in app}, fam_status,
        )  # fmt: skip
        period_factors[interval] = factors
        shares[interval] = (fam_weight, share)
        flags.extend(f"{interval.value}:{fl}" for fl in p.quality.flags)
        flags.extend(f"{interval.value}:{f.note}" for f in factors if f.note in ("BO_PENDING",))
        if not available:
            flags.append(f"{interval.value}:NO_FAMILY_AVAILABLE")

    total_w = sum(spec.period_weights[i] for i in PERIODS)
    s, agreement, lam, exact = combine_periods({i: periods[i].score for i in PERIODS}, spec)
    conf = sum(
        spec.period_weights[i] * periods[i].coverage * periods[i].quality.q for i in PERIODS
    ) / total_w  # fmt: skip

    # factor contributions (identity: 50 + sum == exact)
    values: list[FactorValue] = []
    fam_pts: dict[str, float] = dict.fromkeys(FAMILY_FACTORS, 0.0)
    for interval in PERIODS:
        w_p = spec.period_weights[interval] / total_w
        factors = period_factors.get(interval, [])
        fam_weight, share = shares.get(interval, ({}, {}))
        family_of = {n: fam for fam, names in FAMILY_FACTORS.items() for n in names}
        for f in factors:
            fam = family_of[f.name]
            weight = w_p * fam_weight.get(fam, 0.0) * share.get(f.name, 0.0)
            pts = 50 * lam * weight * (f.s or 0.0) if periods[interval].available else 0.0
            fam_pts[fam] += pts
            values.append(
                FactorValue(f.name, fam, interval, f.raw, f.s, weight, pts, f.status, f.note)
            )

    refusal: list[str] = []
    if not (periods[Interval.D1].available or periods[Interval.W1].available):
        refusal.append("1d and 1w both unavailable")
    level = confidence_level(conf, spec.confidence)
    if level is ConfidenceLevel.INSUFFICIENT:
        refusal.append(f"confidence {conf:.6f} below {spec.confidence.low}")
    if refusal:
        level = ConfidenceLevel.INSUFFICIENT

    direction = ind.sgn(exact - 50)
    if narrow_support(fam_pts, exact, spec):
        flags.append("NARROW_SUPPORT")
    conflicts = tuple(
        f
        for f, pts in sorted(fam_pts.items(), key=lambda kv: (-abs(kv[1]), kv[0]))
        if direction != 0 and direction * pts <= -spec.conflict_points
    )
    ranked = sorted(
        (fv for fv in values if direction != 0 and direction * fv.contribution > 0),
        key=lambda fv: (-abs(fv.contribution), _key(fv)),
    )
    top = tuple(_key(fv) for fv in ranked[:3])
    score = None if refusal else round2(exact)
    explanation = _explain(values, top, conflicts, fam_pts, flags, refusal)
    return MomentumResult(
        spec=spec.version,
        calibration=spec.calibration,
        score=score,
        score_exact=None if refusal else exact,
        grade=None if score is None else momentum_grade(score),
        confidence=conf,
        confidence_level=level,
        agreement=agreement,
        conflict=1 - agreement,
        shrink_factor=lam,
        raw_composite=s,
        periods=periods,
        factors=tuple(values),
        family_contributions=fam_pts,
        top_contributors=top,
        conflicts=conflicts,
        flags=tuple(flags),
        explanation=explanation,
        refusal_reasons=tuple(refusal),
    )


def _key(fv: FactorValue) -> str:
    return f"{fv.period.value if fv.period else '-'}.{fv.family}.{fv.name}"


def _explain(
    values: Sequence[FactorValue],
    top: Sequence[str],
    conflicts: Sequence[str],
    fam_pts: Mapping[str, float],
    flags: Sequence[str],
    refusal: Sequence[str],
) -> tuple[str, ...]:
    lines: list[str] = [f"拒绝评分: {r}" for r in refusal]
    by_key = {_key(v): v for v in values}
    for k in top:
        v = by_key[k]
        label = FACTOR_LABEL[v.name]
        lines.append(f"{v.period.value if v.period else ''} {label} 贡献 {v.contribution:+.2f} 分")
    lines.extend(f"{FAMILY_LABEL[f]}族方向相反, 贡献 {fam_pts[f]:+.2f} 分" for f in conflicts)
    if "NARROW_SUPPORT" in flags:
        lines.append("分数主要依赖单一因子族(NARROW_SUPPORT)")
    lines.append("权重与阈值未经历史验证(UNVALIDATED)")
    return tuple(lines)


def sessions_used(prepared: Mapping[Interval, Prepared]) -> list[date]:
    out: list[date] = []
    for p in prepared.values():
        out.extend(p.session_date)
    return out
