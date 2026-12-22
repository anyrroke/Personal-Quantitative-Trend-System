"""Step 5: Entry Safety Score (entry-safety-v1; spec v1.1 sections J-N with the v1.2 decisions).

Independent of Momentum: this module imports only the indicator, quality, scoring, params and
types layers. Missing sub-scores / components take the neutral 0.5 (C1); the drawdown is never
an input of a sub-score, it can only lower the cap. final = 50 + sum(c_i) + cap_adjustment.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import datetime
from math import log, sqrt

from pqp.calendar import ExchangeCalendar, get_calendar
from pqp.core.asset_profiles import profile_for
from pqp.core.enums import AssetType, Interval
from pqp.factors import indicators as ind
from pqp.factors.params import ENTRY_SAFETY_V1, SafetySpec
from pqp.factors.quality import Prepared, prepare, with_flag, with_outlier_factor
from pqp.factors.scoring import confidence_level, round2
from pqp.factors.types import (
    ConfidenceLevel,
    FactorInput,
    FactorStatus,
    FactorValue,
    PriceSeries,
    SafetyResult,
    SafetyState,
)
from pqp.factors.validation import validate_input

UP, DOWN, MIXED = "UP", "DOWN", "MIXED"
# R5-06 (UNVALIDATED): this many identical daily closes ending at the last bar = a frozen price
# feed (halted, delisted or a stuck vendor); its "calm" measures must not produce a normal score
FROZEN_SESSIONS = 10
_DATA_STATUS = {FactorStatus.STALE: "STALE", FactorStatus.BASIS_INVALID: "INVALID_INPUT"}
SUB_NAMES = ("X", "P", "Vo", "H", "Dv", "En", "St")
SUB_LABEL = {
    "X": "均线延伸",
    "P": "支撑距离",
    "Vo": "波动率",
    "H": "过热程度",
    "Dv": "量价背离",
    "En": "市场与行业环境",
    "St": "趋势结构",
}
STATE_TEXT = {
    SafetyState.VALUE_TRAP: "价格偏低但趋势仍在恶化;基本面未检查(数据不可用)",
    SafetyState.BEAR_RALLY: "下跌趋势中的弱反弹:量能不足,仍在下降均线之下",
    SafetyState.CHASE: "追高风险:价格远离短期均线或支撑,止损距离过大",
    SafetyState.PULLBACK: "上升趋势中的正常回踩,止损位较明确",
    SafetyState.BASE: "没有明确的位置优势",
}


@dataclass(frozen=True, slots=True)
class Measures:
    close: float
    atr: float
    dd: float
    sma20: float
    sma50: float
    sma100: float
    sma200: float
    slope20: float
    slope50: float
    slope200: float
    dev_atr: tuple[float, float, float, float]  # 20, 50, 100, 200
    dev_pct: tuple[float, float, float, float]
    extension: float  # E, all four averages (sub-score X)
    extension_short: float  # E_s, 20 and 50 only (CHASE, C12)
    atr_pct: float
    atr_pct_rank: float
    rsi_d: float
    rsi_h: float | None
    ret5: float
    ret10_z: float
    new_high20: bool
    dvr_recent: float | None
    dvr_prior: float | None
    divergence: bool | None
    distribution_days: int | None
    pullback_atr: float
    pullback_bars: int
    pullback_volume_low: bool | None
    new_low20: bool
    up_vol10: float | None
    down_vol10: float | None
    support: float | None
    support_atr: float | None
    trend: str
    env_market: float | None
    env_sector: float | None
    volume_applicable: bool

    def as_mapping(self) -> Mapping[str, float | bool | str | None]:
        out: dict[str, float | bool | str | None] = {}
        for f in fields(self):
            value = getattr(self, f.name)
            if isinstance(value, tuple):
                for k, v in zip((20, 50, 100, 200), value, strict=True):
                    out[f"{f.name}_{k}"] = v
            else:
                out[f.name] = value
        return out


# ---- measures ------------------------------------------------------------------------------------


def _benchmark_environment(
    bench: PriceSeries | None,
    instrument_last: datetime,
    as_of: datetime,
    cal: ExchangeCalendar,
    spec: SafetySpec,
) -> float | None:
    """e_B = 0.5 * [B > SMA200] + 0.5 * [slope50 > 0]; None if unavailable or not aligned."""
    if bench is None:
        return None
    p = prepare(bench, Interval.D1, as_of, cal, 1, spec.min_history, spec.quality)
    if not p.usable or p.bars[-1].ts != instrument_last or len(p.bars) < 221:
        return None
    c = [b.close for b in p.bars]
    h = [b.high for b in p.bars]
    lo = [b.low for b in p.bars]
    t = len(c) - 1
    floor = spec.vol_floor.for_interval(Interval.D1)
    atr = max(ind.atr_wilder(h, lo, c)[t] or 0.0, floor * c[t])
    sma200 = ind.sma(c, 200)[t]
    sma50 = ind.sma(c, 50)
    assert sma200 is not None and sma50[t] is not None and sma50[t - 20] is not None
    slope50 = (sma50[t] - sma50[t - 20]) / atr  # type: ignore[operator]
    return 0.5 * (c[t] > sma200) + 0.5 * (slope50 > 0)


def compute_measures(
    d: Prepared,
    hourly: Prepared | None,
    market: float | None,
    sector: float | None,
    asset_type: AssetType,
    spec: SafetySpec,
) -> tuple[Measures, Prepared]:
    o = d.bars
    c = [b.close for b in o]
    h = [b.high for b in o]
    lo = [b.low for b in o]
    v = [b.volume for b in o]
    t = len(c) - 1
    floor = spec.vol_floor.for_interval(Interval.D1)
    atr_s = [
        None if a is None else max(a, floor * c[i])
        for i, a in enumerate(ind.atr_wilder(h, lo, c, 14, d.session_first))
    ]
    atr = atr_s[t]
    assert atr is not None
    smas = {k: ind.sma(c, k) for k in (20, 50, 100, 200)}

    def sma(k: int, i: int = t) -> float:
        value = smas[k][i]
        assert value is not None
        return value

    slope = {k: (sma(k) - sma(k, t - 20)) / atr for k in (20, 50, 200)}
    dev_atr = tuple((c[t] - sma(k)) / atr for k in (20, 50, 100, 200))
    dev_pct = tuple(c[t] / sma(k) - 1 for k in (20, 50, 100, 200))
    div = spec.extension_divisors
    extension = max(dev_atr[i] / div[i] for i in range(4))
    extension_short = max(dev_atr[0] / div[0], dev_atr[1] / div[1])
    atr_pct = atr / c[t]
    window = [(atr_s[i] or 0.0) / c[i] for i in range(t - 251, t + 1)]
    rank = sum(1 for x in window if x <= atr_pct) / 252

    rets = [ind.log_return(c[i - 1], c[i]) for i in range(1, t + 1)]
    sigma = ind.floored_sigma(
        rets[-63:], rets[-252:], floor, spec.quality.sigma_long_share, spec.quality.winsor_sigma
    )
    if sigma.low_vol:
        d = with_flag(d, "LOW_VOL")
    outlier = any(
        abs(r - sigma.median) > spec.quality.outlier_sigma * sigma.value for r in rets[-20:]
    )
    d = with_outlier_factor(d, outlier, spec.quality.outlier_factor)

    rsi_d = ind.rsi_wilder(c, 14)[t]
    assert rsi_d is not None
    rsi_h = None
    if hourly is not None and hourly.usable and len(hourly.bars) >= 15:
        rsi_h = ind.rsi_wilder([b.close for b in hourly.bars], 14)[-1]

    volume_applicable = profile_for(asset_type).expects_volume
    vol_window = v[t - 40 : t + 1]
    volume_ok = volume_applicable and all(x is not None for x in vol_window)
    vv = [x or 0.0 for x in v]

    def dvr(a: int, b: int) -> float | None:
        up, _down, total = ind.volume_direction(c[a - 1 : b], c[a : b + 1], vv[a : b + 1])
        return up / total if total > 0 else None

    new_high20 = c[t] >= max(c[t - 19 : t + 1])
    dvr_recent = dvr(t - 19, t) if volume_ok else None
    dvr_prior = dvr(t - 39, t - 20) if volume_ok else None
    divergence = (
        new_high20 and dvr_recent < dvr_prior - 0.05
        if dvr_recent is not None and dvr_prior is not None
        else None
    )
    dist_days = (
        sum(
            1
            for i in range(t - spec.distribution_window + 1, t + 1)
            if c[i] / c[i - 1] - 1 < -0.002 and vv[i] > vv[i - 1]
        )
        if volume_ok
        else None
    )
    h20 = max(h[t - 19 : t + 1])
    i_h = max(i for i in range(t - 19, t + 1) if h[i] == h20)
    pullback_bars = t - i_h
    pullback_volume_low = (
        sum(vv[i_h + 1 : t + 1]) / pullback_bars < sum(vv[t - 19 : t + 1]) / 20
        if volume_ok and pullback_bars >= 2
        else None
    )
    up10 = down10 = None
    if volume_ok:
        up10, down10, _ = ind.volume_direction(c[t - 10 : t], c[t - 9 : t + 1], vv[t - 9 : t + 1])

    candidates = [sma(50)]
    for i in range(t - 59, t - 2):
        if lo[i] < min(lo[i - 3 : i]) and lo[i] <= min(lo[i + 1 : i + 4]):
            candidates.append(lo[i])
    for j in range(t, t - 60, -1):
        level = max(h[j - 55 : j])
        if c[j] > level:
            candidates.append(level)
            break
    below = [x for x in candidates if x < c[t]]
    support = max(below) if below else None

    if c[t] > sma(50) > sma(200) and slope[50] > 0 and slope[200] >= 0:
        trend = UP
    elif c[t] < sma(50) < sma(200) and slope[50] < 0:
        trend = DOWN
    else:
        trend = MIXED
    measures = Measures(
        close=c[t], atr=atr, dd=1 - c[t] / max(h[t - 251 : t + 1]),
        sma20=sma(20), sma50=sma(50), sma100=sma(100), sma200=sma(200),
        slope20=slope[20], slope50=slope[50], slope200=slope[200],
        dev_atr=dev_atr, dev_pct=dev_pct,  # type: ignore[arg-type]
        extension=extension, extension_short=extension_short, atr_pct=atr_pct,
        atr_pct_rank=rank, rsi_d=rsi_d, rsi_h=rsi_h, ret5=c[t] / c[t - 5] - 1,
        ret10_z=log(c[t] / c[t - 10]) / (sigma.value * sqrt(10)), new_high20=new_high20,
        dvr_recent=dvr_recent, dvr_prior=dvr_prior, divergence=divergence,
        distribution_days=dist_days, pullback_atr=(h20 - c[t]) / atr,
        pullback_bars=pullback_bars, pullback_volume_low=pullback_volume_low,
        new_low20=min(lo[t - 19 : t + 1]) <= min(lo[t - 251 : t + 1]),
        up_vol10=up10, down_vol10=down10, support=support,
        support_atr=None if support is None else (c[t] - support) / atr, trend=trend,
        env_market=market, env_sector=sector, volume_applicable=volume_applicable,
    )  # fmt: skip
    return measures, d


# ---- state, sub-scores, final score ------------------------------------------------------------


def classify(m: Measures, spec: SafetySpec) -> SafetyState:
    """First true predicate in VT, BR, CH, PB order (= lowest cap first); BASE otherwise.
    Predicates needing volume are False when volume is unavailable."""
    dist = m.distribution_days
    vt = (
        m.dd > spec.vt_drawdown
        and (m.trend == DOWN or m.slope200 < 0)
        and (m.new_low20 or (dist is not None and dist >= spec.vt_distribution_days))
    )
    br = (
        m.trend == DOWN
        and m.ret5 > 0
        and m.close < m.sma50
        and m.up_vol10 is not None
        and m.down_vol10 is not None
        and m.up_vol10 < m.down_vol10
        and m.rsi_d <= spec.br_rsi_max
    )
    ch = m.trend in (UP, MIXED) and (
        m.extension_short > spec.chase_extension
        or m.rsi_d > spec.chase_rsi
        or (m.support_atr is not None and m.support_atr > spec.chase_support_atr)
        or m.ret10_z > spec.chase_ret10_z
    )
    lo_pb, hi_pb = spec.pb_range_atr
    lo_rsi, hi_rsi = spec.pb_rsi
    pb = (
        m.trend == UP
        and lo_pb <= m.pullback_atr <= hi_pb
        and m.pullback_bars >= 2
        and m.pullback_volume_low is True
        and lo_rsi <= m.rsi_d <= hi_rsi
        and (
            (abs(m.close - m.sma20) <= m.atr and m.slope20 > 0)
            or (abs(m.close - m.sma50) <= m.atr and m.slope50 > 0)
        )
        and m.close >= m.sma50 - m.atr
    )
    for state, hit in (
        (SafetyState.VALUE_TRAP, vt),
        (SafetyState.BEAR_RALLY, br),
        (SafetyState.CHASE, ch),
        (SafetyState.PULLBACK, pb),
    ):
        if hit:
            return state
    return SafetyState.BASE


@dataclass(frozen=True, slots=True)
class Sub:
    value: float  # neutral 0.5 when missing
    status: FactorStatus
    availability: float  # share of the sub-score backed by data
    raw: float | None


def subscores(m: Measures, state: SafetyState, spec: SafetySpec) -> dict[str, Sub]:
    n = spec.neutral
    out: dict[str, Sub] = {}
    a, b = spec.extension_ramp
    out["X"] = Sub(1 - ind.ramp(m.extension, a, b), FactorStatus.OK, 1.0, m.extension)
    near, good, far = spec.support_band
    s = m.support_atr
    if s is None:
        p = 0.0  # support broken: real evidence, not missing data
    elif s < near:
        p = spec.support_near_value
    elif s <= good:
        p = 1.0
    elif s < far:
        p = 1 - (s - good) / (far - good)
    else:
        p = 0.0
    out["P"] = Sub(p, FactorStatus.OK, 1.0, s)
    a, b = spec.atr_pct_ramp
    vo = 0.5 * (1 - ind.ramp(m.atr_pct, a, b)) + 0.5 * (1 - m.atr_pct_rank)
    out["Vo"] = Sub(vo, FactorStatus.OK, 1.0, m.atr_pct)
    wd, wh = spec.overheat_weights
    h_d = 1 - ind.ramp(m.rsi_d, *spec.rsi_daily_ramp)
    h_h = n if m.rsi_h is None else 1 - ind.ramp(m.rsi_h, *spec.rsi_hourly_ramp)
    out["H"] = Sub(wd * h_d + wh * h_h, FactorStatus.OK, wd + wh * (m.rsi_h is not None), m.rsi_d)
    if not m.volume_applicable:
        out["Dv"] = Sub(n, FactorStatus.NOT_APPLICABLE, 0.0, None)
    elif m.divergence is None or m.distribution_days is None:
        out["Dv"] = Sub(n, FactorStatus.MISSING, 0.0, None)
    else:
        pa, p45, p6 = spec.divergence_penalties
        dist = m.distribution_days
        dv = max(0.0, 1 - pa * m.divergence - p45 * (4 <= dist <= 5) - p6 * (dist >= 6))
        out["Dv"] = Sub(dv, FactorStatus.OK, 1.0, float(dist))
    wm, ws = spec.environment_weights
    e_m = n if m.env_market is None else m.env_market
    e_s = n if m.env_sector is None else m.env_sector
    avail = wm * (m.env_market is not None) + ws * (m.env_sector is not None)
    status = FactorStatus.OK if avail > 0 else FactorStatus.MISSING
    out["En"] = Sub(wm * e_m + ws * e_s, status, avail, None)
    out["St"] = Sub(spec.state_structure[state.value], FactorStatus.OK, 1.0, None)
    return out


@dataclass(frozen=True, slots=True)
class Final:
    base: float
    cap: float
    score: float
    cap_adjustment: float
    binding: str
    contributions: Mapping[str, float]
    weight_share: Mapping[str, float]
    coverage: float


def finalize(m: Measures, state: SafetyState, subs: Mapping[str, Sub], spec: SafetySpec) -> Final:
    app = [k for k in SUB_NAMES if subs[k].status is not FactorStatus.NOT_APPLICABLE]
    w_app = sum(spec.weights[k] for k in app)
    base = 100 * sum(spec.weights[k] * subs[k].value for k in app) / w_app
    contrib = {k: 100 * spec.weights[k] * (subs[k].value - spec.neutral) / w_app for k in app}
    share = {k: spec.weights[k] / w_app for k in app}
    cap_state = spec.state_caps[state.value]
    cap_dd = spec.dd_guard_cap if (m.dd > spec.dd_guard_threshold and m.trend != UP) else 100.0
    cap = min(cap_state, cap_dd)
    score = min(base, cap)
    binding = "NONE" if base <= cap else ("STATE" if cap_state <= cap_dd else "DD")
    coverage = sum(spec.weights[k] * subs[k].availability for k in app) / w_app
    return Final(base, cap, score, score - base, binding, contrib, share, coverage)


def safety_grade(score: float, spec: SafetySpec) -> str:
    safe, acceptable, caution = spec.grades
    if score >= safe:
        return "SAFE"
    if score >= acceptable:
        return "ACCEPTABLE"
    if score >= caution:
        return "CAUTION"
    return "UNSAFE"


def frozen_run(closes: Sequence[float]) -> int:
    """Number of identical closes at the end of the series (1 = the last close changed)."""
    n = 1
    while n < len(closes) and closes[-n - 1] == closes[-1]:
        n += 1
    return n


def _refused(spec: SafetySpec, reasons: Sequence[str], flags: Sequence[str],
             status: str = "INSUFFICIENT_DATA") -> SafetyResult:  # fmt: skip
    return SafetyResult(
        spec=spec.version, calibration=spec.calibration, score=None, score_exact=None, base=None,
        cap=None, cap_adjustment=0.0, binding_cap="NONE", state=None, grade=None, confidence=0.0,
        confidence_level=ConfidenceLevel.INSUFFICIENT, measures={}, factors=(), flags=tuple(flags),
        explanation=tuple(f"拒绝评分: {r}" for r in reasons), refusal_reasons=tuple(reasons),
        data_status=status,
    )  # fmt: skip


def compute_entry_safety(inp: FactorInput, spec: SafetySpec = ENTRY_SAFETY_V1) -> SafetyResult:
    validate_input(inp)
    cal = get_calendar(inp.calendar_code)
    flags = ["FUNDAMENTALS_NOT_AVAILABLE"]
    series = inp.series.get(Interval.D1)
    d = prepare(series, Interval.D1, inp.as_of, cal, 1, spec.min_history, spec.quality)
    if not d.usable:
        return _refused(spec, [f"daily data {d.quality.status.value}"], flags,
                        _DATA_STATUS.get(d.quality.status, "INSUFFICIENT_DATA"))  # fmt: skip
    if len(d.bars) < spec.min_history:
        return _refused(spec, [f"daily history {len(d.bars)} < {spec.min_history} sessions"], flags)
    run = frozen_run([b.close for b in d.bars])
    if run >= FROZEN_SESSIONS:
        return _refused(spec, [f"daily data STALE: last {run} closes unchanged (price frozen)"],
                        [*flags, "PRICE_FROZEN"], "STALE")  # fmt: skip
    assert series is not None
    hourly = None
    if Interval.H1 in inp.series:
        hourly = prepare(inp.series[Interval.H1], Interval.H1, inp.as_of, cal, 1, 22, spec.quality)
    last = d.bars[-1].ts
    market = _benchmark_environment(
        (inp.market_benchmark or {}).get(Interval.D1), last, inp.as_of, cal, spec
    )
    sector = _benchmark_environment(
        (inp.sector_benchmark or {}).get(Interval.D1), last, inp.as_of, cal, spec
    )
    m, d = compute_measures(d, hourly, market, sector, series.asset_type, spec)
    state = classify(m, spec)
    subs = subscores(m, state, spec)
    fin = finalize(m, state, subs, spec)
    conf = fin.coverage * d.quality.q
    level = confidence_level(conf, spec.confidence)

    if m.rsi_h is None:
        flags.append("RSI_1H_MISSING")
    if market is None:
        flags.append("MARKET_BENCHMARK_MISSING")
    if sector is None:
        flags.append("SECTOR_BENCHMARK_MISSING")
    if subs["Dv"].status is FactorStatus.MISSING:
        flags.append("VOLUME_MISSING")
    if m.support is None:
        flags.append("SUP_BROKEN")
    if fin.binding == "DD":
        flags.append("DD_GUARD")
    flags.extend(f"1d:{f}" for f in d.quality.flags)

    factors = tuple(
        FactorValue(
            name=k,
            family="SAFETY",
            period=Interval.D1,
            raw=subs[k].raw,
            normalized=subs[k].value,
            weight=fin.weight_share.get(k, 0.0),
            contribution=fin.contributions.get(k, 0.0),
            status=subs[k].status,
            note="neutral 0.5" if subs[k].status is FactorStatus.MISSING else None,
        )
        for k in SUB_NAMES
    )
    reasons: list[str] = []
    if level is ConfidenceLevel.INSUFFICIENT:
        reasons.append(f"confidence {conf:.6f} below {spec.confidence.low}")
    explanation = [STATE_TEXT[state]]
    if fin.binding != "NONE":
        which = "状态上限" if fin.binding == "STATE" else "回撤保护上限"
        explanation.append(f"{which} {fin.cap:.0f} 生效,调整 {fin.cap_adjustment:+.2f} 分")
    ranked = sorted(fin.contributions.items(), key=lambda kv: (-abs(kv[1]), kv[0]))
    explanation.extend(f"{SUB_LABEL[k]} 贡献 {v:+.2f} 分" for k, v in ranked[:3] if v != 0)
    explanation.append("基本面数据不可用,未扣分")
    explanation.append("权重与阈值未经历史验证(UNVALIDATED)")
    score = None if reasons else round2(fin.score)
    return SafetyResult(
        spec=spec.version,
        calibration=spec.calibration,
        score=score,
        score_exact=None if reasons else fin.score,
        base=fin.base,
        cap=fin.cap,
        cap_adjustment=fin.cap_adjustment,
        binding_cap=fin.binding,
        state=state,
        grade=None if score is None else safety_grade(score, spec),
        confidence=conf,
        confidence_level=level,
        measures=m.as_mapping(),
        factors=factors,
        flags=tuple(flags),
        explanation=tuple(f"拒绝评分: {r}" for r in reasons) + tuple(explanation),
        refusal_reasons=tuple(reasons),
        data_status="INSUFFICIENT_DATA" if reasons else "OK",
    )
