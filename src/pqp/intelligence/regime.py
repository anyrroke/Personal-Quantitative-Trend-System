"""Market regime analysis (Phase 5-E, `regime-v1`, thresholds UNVALIDATED).

Two layers, never mixed:
* OBSERVATIONS - measured values with their source and as-of time (index trend structure,
  VIX, yields, curve, dollar, credit spread, breadth, sector rotation, leaders, volume and
  volatility). A missing input is an observation with status MISSING - never a "normal" value.
* INFERENCES - rule-based labels (RISK_ON, RISK_OFF, TRENDING_UP, TRENDING_DOWN, RANGE_BOUND,
  HIGH_VOLATILITY, TRANSITION) each naming the observations it used, its rule and a
  confidence equal to the share of its inputs that were available.
Everything is point in time: only bars / values dated <= as_of are used.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from math import isfinite, sqrt
from types import MappingProxyType

from pqp.calendar import ExchangeCalendar, get_calendar
from pqp.core.enums import Interval
from pqp.factors.indicators import mean, sample_std, sma
from pqp.factors.types import BarPoint, PriceSeries
from pqp.factors.validation import bar_problem

VERSION = "regime-v1"
STRUCTURE_RULE = "share of: close>SMA20/50/100/200, SMA50>200"
DEFENSIVE = frozenset({"XLU", "XLP", "XLV"})


@dataclass(frozen=True, slots=True)
class MarketInput:
    as_of: datetime
    indices: Mapping[str, PriceSeries]  # daily: e.g. NDX, SPX, DJI, RUT
    vix: PriceSeries | None = None
    rates: Mapping[str, Sequence[tuple[date, float]]] = field(default_factory=dict)
    # rate keys used: DGS10, DGS2 (percent), DXY (dollar index), HY_OAS (credit spread, pct)
    members: Sequence[PriceSeries] = ()  # breadth universe (daily)
    sectors: Mapping[str, PriceSeries] = field(default_factory=dict)  # sector ETFs (daily)
    leaders: Sequence[PriceSeries] = ()  # market leaders (daily)
    benchmark: str = "SPX"
    defensive: frozenset[str] = DEFENSIVE
    calendar_code: str = "NYSE"


@dataclass(frozen=True, slots=True)
class Observation:
    name: str
    value: float | None
    status: str  # OK / MISSING / INSUFFICIENT_HISTORY
    source: str
    as_of: datetime | date | None
    kind: str = "OBSERVED"
    detail: str = ""


@dataclass(frozen=True, slots=True)
class Inference:
    label: str
    active: bool
    confidence: float  # share of the rule's inputs that were available
    rule: str
    evidence: tuple[str, ...]  # observation names used
    kind: str = "INFERRED"


@dataclass(frozen=True, slots=True)
class RegimeReport:
    version: str
    calibration: str
    as_of: datetime
    observations: Mapping[str, Observation]
    inferences: tuple[Inference, ...]
    primary: str  # highest-priority active label, or UNKNOWN
    coverage: float  # share of observations OK
    flags: tuple[str, ...] = ()
    benchmark: str = "SPX"  # the MarketInput benchmark the observations were built against

    def value(self, name: str) -> float | None:
        o = self.observations.get(name)
        return o.value if o is not None and o.status == "OK" else None


# R5-03: newest usable bar may lag as_of by at most this many completed sessions (UNVALIDATED);
# older data is STALE, never reported as a current OK observation
MAX_LAG_SESSIONS: Mapping[Interval, int] = MappingProxyType({
    Interval.D1: 3, Interval.W1: 7, Interval.MO1: 25,
    Interval.M1: 1, Interval.M5: 1, Interval.M15: 1, Interval.H1: 1,
})  # fmt: skip
RATE_MAX_AGE_DAYS = 10  # R5-03: a macro series older than this (calendar days) is STALE
_LONGEST_BAR = timedelta(days=40)  # no bar (up to 1mo) can still be forming after this long


def bar_end(interval: Interval, ts: datetime, cal: ExchangeCalendar) -> datetime | None:
    """When the bar starting at `ts` is complete (same rule as factors.quality._bar_end, also
    for 1w / 1mo: the last session close of the period). None when `ts` is on no session."""
    d = cal.local_date(ts)
    if interval.is_intraday or interval is Interval.D1:
        s = cal.session(d)
        if s is None:
            return None
        return min(ts + interval.duration, s.regular_close) if interval.is_intraday else (
            s.regular_close)  # fmt: skip
    if interval is Interval.W1:
        first = d - timedelta(days=d.weekday())
        last = first + timedelta(days=6)
    else:
        first = d.replace(day=1)
        last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    sessions = cal.sessions(first, last)
    return sessions[-1].regular_close if sessions else None


def closes_until(series: PriceSeries, as_of: datetime, cal_code: str = "NYSE") -> list[BarPoint]:
    """Final, valid bars COMPLETED by as_of (R5-01: filtered on the bar END, not its start - a
    session / week still running at as_of is never used with its future close)."""
    done = completed(series, as_of, cal_code)
    bars = {b.ts: b for b in done if b.is_final and bar_problem(b) is None}
    return [bars[t] for t in sorted(bars)]


def completed(series: PriceSeries, as_of: datetime, cal_code: str = "NYSE") -> list[BarPoint]:
    """Bars (in input order) whose period has ENDED by as_of; a bar on no session near as_of
    cannot be shown complete and is left out (factors.quality treats it as off-grid)."""
    cal = get_calendar(cal_code)
    horizon = as_of - _LONGEST_BAR
    out: list[BarPoint] = []
    for b in series.bars:
        if b.ts > as_of:
            continue
        if b.ts > horizon:
            end = bar_end(series.interval, b.ts, cal)
            if end is None or end > as_of:  # still forming, or not provably complete
                continue
        out.append(b)
    return out


def lag_sessions(interval: Interval, last_ts: datetime, as_of: datetime, cal_code: str) -> int:
    """Completed sessions after the one holding the newest bar's end (0 = up to date)."""
    cal = get_calendar(cal_code)
    end = bar_end(interval, last_ts, cal) or last_ts
    start = cal.local_date(end) + timedelta(days=1)
    stop = cal.local_date(as_of)
    if start > stop:
        return 0
    return sum(1 for s in cal.sessions(start, stop) if s.regular_close <= as_of)


def is_stale(series: PriceSeries, bars: Sequence[BarPoint], as_of: datetime,
             cal_code: str) -> bool:  # fmt: skip
    if not bars:
        return False
    limit = MAX_LAG_SESSIONS.get(series.interval, 1)
    return lag_sessions(series.interval, bars[-1].ts, as_of, cal_code) > limit


def _points(values: Sequence[tuple[date, float]], as_of: datetime,
            cal_code: str) -> tuple[list[float], date | None]:  # fmt: skip
    """Finite points known by as_of (R5-02: a NaN / inf value is dropped, never an OK level)
    and the date of the newest one."""
    cutoff = get_calendar(cal_code).local_date(as_of)
    pts = [(d, v) for d, v in sorted(values) if d <= cutoff and _finite(v)]
    return [v for _, v in pts], (pts[-1][0] if pts else None)


def _finite(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and isfinite(v)


class _Obs:
    def __init__(self, as_of: datetime, cal_code: str = "NYSE") -> None:
        self.as_of = as_of
        self.cal_code = cal_code
        self.items: dict[str, Observation] = {}

    def ok(self, name: str, value: float, source: str, at: datetime | date | None,
           detail: str = "") -> None:  # fmt: skip
        self.items[name] = Observation(name, value, "OK", source, at, detail=detail)

    def missing(self, name: str, source: str, status: str = "MISSING", detail: str = "") -> None:
        self.items[name] = Observation(name, None, status, source, None, detail=detail)


# Minimum history per indicator: every window-named indicator needs its full window (a 252-day
# drawdown is never computed from 210 bars). Indicators are gated independently, so a short
# history only removes the indicators it cannot support.
INDEX_MIN_BARS: Mapping[str, int] = MappingProxyType({
    "ret_20": 21, "rvol_20": 21, "distribution_25": 26, "ret_60": 61, "structure": 200,
    "above_sma200": 200, "drawdown_252": 252,
})  # fmt: skip
VIX_MIN_BARS: Mapping[str, int] = MappingProxyType(
    {"level": 1, "change_20": 21, "percentile_252": 252}
)


def _index_obs(o: _Obs, code: str, series: PriceSeries | None) -> None:
    if series is None:
        for n in INDEX_MIN_BARS:
            o.missing(f"{code}.{n}", code)
        return
    bars = closes_until(series, o.as_of, o.cal_code)
    if is_stale(series, bars, o.as_of, o.cal_code):  # R5-03
        for n in INDEX_MIN_BARS:
            o.missing(f"{code}.{n}", code, "STALE", f"newest bar {bars[-1].ts.isoformat()}")
        return
    c = [b.close for b in bars]
    n_bars = len(c)
    at = bars[-1].ts if bars else None

    def short(name: str) -> bool:
        need = INDEX_MIN_BARS[name]
        if n_bars < need:
            o.missing(f"{code}.{name}", code, "INSUFFICIENT_HISTORY", f"{n_bars} bars < {need}")
            return True
        return False

    if not short("structure"):
        smas = {n: sma(c, n)[-1] for n in (20, 50, 100, 200)}
        s50, s200 = smas[50], smas[200]
        checks = [c[-1] > (smas[n] or 0) for n in (20, 50, 100, 200)]
        checks.append(bool(s50 and s200 and s50 > s200))
        o.ok(f"{code}.structure", sum(checks) / 5, code, at, STRUCTURE_RULE)
    if not short("above_sma200"):
        s200 = sma(c, 200)[-1]
        o.ok(f"{code}.above_sma200", 1.0 if s200 is not None and c[-1] > s200 else 0.0, code, at)
    if not short("drawdown_252"):
        o.ok(f"{code}.drawdown_252", c[-1] / max(c[-252:]) - 1, code, at)
    if not short("ret_20"):
        o.ok(f"{code}.ret_20", c[-1] / c[-21] - 1, code, at)
    if not short("ret_60"):
        o.ok(f"{code}.ret_60", c[-1] / c[-61] - 1, code, at)
    if not short("rvol_20"):
        rets = [c[i] / c[i - 1] - 1 for i in range(n_bars - 20, n_bars)]
        o.ok(f"{code}.rvol_20", sample_std(rets) * sqrt(252), code, at)
    if not short("distribution_25"):
        vols = [b.volume for b in bars]
        if any(v is None for v in vols[-26:]):
            o.missing(f"{code}.distribution_25", code, detail="volume unavailable")
        else:
            dist = 0
            for i in range(n_bars - 25, n_bars):
                v, pv = vols[i], vols[i - 1]
                if c[i] / c[i - 1] - 1 < -0.002 and v is not None and pv is not None and v > pv:
                    dist += 1
            o.ok(f"{code}.distribution_25", float(dist), code, at, "down >0.2% on higher volume")


def _series_change(o: _Obs, name: str, values: list[float], at: datetime, lag: int = 20,
                   mode: str = "diff") -> None:  # fmt: skip
    if len(values) <= lag:
        o.missing(f"{name}.change_20", name, "INSUFFICIENT_HISTORY")
        return
    change = values[-1] - values[-1 - lag] if mode == "diff" else values[-1] / values[-1 - lag] - 1
    o.ok(f"{name}.change_20", change, name, at)


def observe(inp: MarketInput) -> dict[str, Observation]:
    o = _Obs(inp.as_of, inp.calendar_code)
    cc = inp.calendar_code
    for code in sorted(set(inp.indices) | {"NDX", "SPX", "DJI", "RUT"}):
        _index_obs(o, code, inp.indices.get(code))
    # VIX
    if inp.vix is None:
        for n in ("VIX.level", "VIX.change_20", "VIX.percentile_252"):
            o.missing(n, "VIX")
    else:
        vb = closes_until(inp.vix, inp.as_of, cc)
        v = [b.close for b in vb]
        stale = is_stale(inp.vix, vb, inp.as_of, cc)  # R5-03
        for name, need in VIX_MIN_BARS.items():
            if stale:
                o.missing(f"VIX.{name}", "VIX", "STALE", f"newest bar {vb[-1].ts.isoformat()}")
            elif len(v) < need:
                o.missing(f"VIX.{name}", "VIX", "INSUFFICIENT_HISTORY", f"{len(v)} bars < {need}")
            elif name == "level":
                o.ok("VIX.level", v[-1], "VIX", vb[-1].ts)
            elif name == "change_20":
                _series_change(o, "VIX", v, vb[-1].ts, mode="ratio")
            else:
                window = v[-252:]
                o.ok("VIX.percentile_252", sum(1 for x in window if x <= v[-1]) / len(window),
                     "VIX", vb[-1].ts)  # fmt: skip
    # rates, curve, dollar, credit
    for key in ("DGS10", "DGS2", "DXY", "HY_OAS"):
        pts, newest = _points(inp.rates.get(key, ()), inp.as_of, cc)
        if not pts or newest is None:
            o.missing(f"{key}.level", key)
            o.missing(f"{key}.change_20", key)
            continue
        age = (get_calendar(cc).local_date(inp.as_of) - newest).days
        if age > RATE_MAX_AGE_DAYS:  # R5-03
            o.missing(f"{key}.level", key, "STALE", f"newest point {newest.isoformat()}")
            o.missing(f"{key}.change_20", key, "STALE", f"newest point {newest.isoformat()}")
            continue
        o.ok(f"{key}.level", pts[-1], key, newest)
        _series_change(o, key, pts, inp.as_of, mode="ratio" if key == "DXY" else "diff")
    d10, d2 = o.items["DGS10.level"].value, o.items["DGS2.level"].value
    if d10 is not None and d2 is not None:
        o.ok("CURVE_10Y_2Y", d10 - d2, "DGS10-DGS2", None)
    else:
        o.missing("CURVE_10Y_2Y", "DGS10-DGS2")
    # breadth
    above50 = above200 = up = down = counted = 0
    for s in inp.members:
        bars = closes_until(s, inp.as_of, cc)
        if len(bars) < 201 or is_stale(s, bars, inp.as_of, cc):
            continue
        c = [b.close for b in bars]
        counted += 1
        above50 += c[-1] > (sma(c, 50)[-1] or 0)
        above200 += c[-1] > (sma(c, 200)[-1] or 0)
        up += c[-1] > c[-2]
        down += c[-1] < c[-2]
    if counted >= 10:
        o.ok("BREADTH.above_sma50", above50 / counted, "members", inp.as_of, f"n={counted}")
        o.ok("BREADTH.above_sma200", above200 / counted, "members", inp.as_of, f"n={counted}")
        o.ok("BREADTH.advance_ratio", up / max(1, up + down), "members", inp.as_of)
    else:
        for n in ("BREADTH.above_sma50", "BREADTH.above_sma200", "BREADTH.advance_ratio"):
            o.missing(n, "members", detail=f"{counted} usable members < 10")
    # sectors: relative strength vs benchmark over 20 days, defensive minus cyclical
    bench = inp.indices.get(inp.benchmark)
    bench_ret = o.items.get(f"{inp.benchmark}.ret_20")
    rs: dict[str, float] = {}
    if bench is not None and bench_ret is not None and bench_ret.value is not None:
        for name, s in inp.sectors.items():
            bars = closes_until(s, inp.as_of, cc)
            if len(bars) >= 21 and not is_stale(s, bars, inp.as_of, cc):
                rs[name] = bars[-1].close / bars[-21].close - 1 - bench_ret.value
    defensive = [v for k, v in rs.items() if k in inp.defensive]
    cyclical = [v for k, v in rs.items() if k not in inp.defensive]
    if defensive and cyclical:
        o.ok("SECTORS.defensive_minus_cyclical", mean(defensive) - mean(cyclical), "sectors",
             inp.as_of, "20d relative strength vs benchmark")  # fmt: skip
        o.ok("SECTORS.leadership_breadth", sum(1 for v in rs.values() if v > 0) / len(rs),
             "sectors", inp.as_of)  # fmt: skip
    else:
        o.missing("SECTORS.defensive_minus_cyclical", "sectors")
        o.missing("SECTORS.leadership_breadth", "sectors")
    # leaders
    cut = [(s, closes_until(s, inp.as_of, cc)) for s in inp.leaders]
    lead = [b for s, b in cut if len(b) >= 51 and not is_stale(s, b, inp.as_of, cc)]
    if len(lead) >= 3:
        share = sum(1 for b in lead if b[-1].close > (sma([x.close for x in b], 50)[-1] or 0))
        o.ok("LEADERS.above_sma50", share / len(lead), "leaders", inp.as_of, f"n={len(lead)}")
    else:
        o.missing("LEADERS.above_sma50", "leaders", detail="fewer than 3 leaders with history")
    # small caps and tech vs benchmark
    for code in ("RUT", "NDX"):
        a, b = o.items.get(f"{code}.ret_20"), bench_ret
        if a and b and a.value is not None and b.value is not None:
            o.ok(f"{code}.rs_vs_{inp.benchmark}", a.value - b.value, code, inp.as_of)
        else:
            o.missing(f"{code}.rs_vs_{inp.benchmark}", code)
    return o.items


def _rule(label: str, obs: Mapping[str, Observation], needs: Sequence[str],
          test: object, rule: str) -> Inference:  # fmt: skip
    values = {n: obs[n].value for n in needs if n in obs and obs[n].status == "OK"}
    confidence = len(values) / len(needs)
    try:
        active = bool(test(values)) if confidence == 1.0 else False  # type: ignore[operator]
    except (KeyError, TypeError):
        active = False
    return Inference(label, active, confidence, rule, tuple(sorted(values)))


PRIORITY = ("RISK_OFF", "HIGH_VOLATILITY", "TRENDING_DOWN", "TRANSITION", "RISK_ON",
            "TRENDING_UP", "RANGE_BOUND")  # fmt: skip


def analyse(inp: MarketInput) -> RegimeReport:
    obs = observe(inp)
    b = inp.benchmark
    inferences = [
        _rule("TRENDING_UP", obs, [f"{b}.structure", f"{b}.ret_20"],
              lambda v: v[f"{b}.structure"] >= 0.8 and v[f"{b}.ret_20"] > 0,
              "structure >= 0.8 and 20d return > 0"),
        _rule("TRENDING_DOWN", obs, [f"{b}.structure", f"{b}.ret_20"],
              lambda v: v[f"{b}.structure"] <= 0.2 and v[f"{b}.ret_20"] < 0,
              "structure <= 0.2 and 20d return < 0"),
        _rule("RANGE_BOUND", obs, [f"{b}.ret_60", f"{b}.structure"],
              lambda v: abs(v[f"{b}.ret_60"]) < 0.03 and 0.2 < v[f"{b}.structure"] < 0.8,
              "|60d return| < 3% and mixed structure"),
        _rule("HIGH_VOLATILITY", obs, ["VIX.level", f"{b}.rvol_20"],
              lambda v: v["VIX.level"] > 25 or v[f"{b}.rvol_20"] > 0.25,
              "VIX > 25 or 20d realized vol > 25%"),
        _rule("RISK_ON", obs, [f"{b}.structure", "VIX.level", "BREADTH.above_sma50",
                               "SECTORS.defensive_minus_cyclical"],
              lambda v: v[f"{b}.structure"] >= 0.6 and v["VIX.level"] < 20
              and v["BREADTH.above_sma50"] > 0.6 and v["SECTORS.defensive_minus_cyclical"] < 0,
              "uptrend, VIX < 20, breadth > 60%, cyclicals lead"),
        _rule("RISK_OFF", obs, ["VIX.level", "VIX.change_20", "BREADTH.above_sma50",
                                "SECTORS.defensive_minus_cyclical"],
              lambda v: (v["VIX.level"] > 25 or v["VIX.change_20"] > 0.3)
              and (v["BREADTH.above_sma50"] < 0.4 or v["SECTORS.defensive_minus_cyclical"] > 0),
              "VIX high or spiking, and weak breadth or defensives leading"),
        _rule("TRANSITION", obs, [f"{b}.structure", "BREADTH.above_sma50", "VIX.change_20"],
              lambda v: (v[f"{b}.structure"] >= 0.6 and (v["BREADTH.above_sma50"] < 0.5
                                                         or v["VIX.change_20"] > 0.2))
              or (v[f"{b}.structure"] <= 0.4 and v["BREADTH.above_sma50"] > 0.6),
              "price structure and breadth / volatility disagree"),
    ]  # fmt: skip
    active = {i.label for i in inferences if i.active}
    primary = next((label for label in PRIORITY if label in active), "UNKNOWN")
    ok = sum(1 for x in obs.values() if x.status == "OK")
    flags = ["MODEL_UNVALIDATED"]
    if ok / len(obs) < 0.5:
        flags.append("LOW_OBSERVATION_COVERAGE")
    return RegimeReport(VERSION, "UNVALIDATED", inp.as_of, obs, tuple(inferences), primary,
                        ok / len(obs), tuple(flags), b)  # fmt: skip
