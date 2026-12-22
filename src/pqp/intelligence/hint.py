"""Combined BUY / SELL research hint (rule `hint-v1`, approved by the user 2026-12-19;
design: docs/project/buy-sell-hint-and-symbol-search-design.md, section A).

Pure computation over the outputs of existing modules, passed in as plain values (this package
imports no valuation, options or market-data module):

  V valuation    ValuationReport.valuation_score (0..100, 50 = at Base) / valuation_confidence
  M momentum     MomentumResult.score (0..100, 50 neutral) / confidence
  O options      UnderlyingReport.components: directional_optimism, downside_protection_demand,
                 call_crowding (each score in [-1, 1] with a confidence)
  N news         news_score() below (time-decayed event clusters)
  R stock risk   stock_risk().level R0..R4 / coverage

A research hint for a human decision only: it is never an instruction, never executed, and stays
UNVERIFIED_SIGNAL until validated on history (weights and thresholds are UNVALIDATED)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import Any

from pqp.intelligence.types import NO_EXECUTION

RULE_VERSION = "hint-v1"
NO_ADVICE = "research hint only - not investment advice, not a buy or sell instruction"

# ---- parameters (approved 2026-12-19; UNVALIDATED) -----------------------------------------
WEIGHTS: Mapping[str, float] = {"V": 0.30, "M": 0.20, "O": 0.20, "N": 0.15, "R": 0.15}
OPTION_WEIGHTS: Mapping[str, float] = {
    "directional_optimism": 0.6,  # bullish skew / call-heavy volume -> positive
    "downside_protection_demand": -0.2,  # more put protection demand -> negative
    "call_crowding": -0.2,  # crowded calls are read contrarian -> negative
}
RISK_X: Mapping[str, float] = {"R0": 0.2, "R1": 0.0, "R2": -0.3, "R3": -0.7, "R4": -1.0}
MIN_COVERAGE = 0.60
CONFLICT_SPREAD = 1.2
BUY_WATCH_AT, LEAN_BUY_AT = 40.0, 15.0
SELL_WATCH_AT, LEAN_SELL_AT = -40.0, -15.0
BUY_VALUATIONS = frozenset({"UNDERVALUED", "FAIRLY_VALUED"})
BAD_ENTRY_STATES = frozenset({"CHASE", "VALUE_TRAP", "BEAR_RALLY"})
RISK_ORDER = ("R0", "R1", "R2", "R3", "R4")

NEWS_HALF_LIFE_DAYS = 3.0
NEWS_LOOKBACK_DAYS = 10
NEWS_EVIDENCE_WEIGHT: Mapping[str, float] = {
    "CONFIRMED_FACT": 1.0,
    "ANALYST_OPINION": 0.6,
    "MEDIA_REPORT": 0.4,
}
NEWS_SIGN: Mapping[str, int] = {"BULLISH": 1, "BEARISH": -1}  # MIXED / UNCLEAR do not count


class Hint(StrEnum):
    BUY_WATCH = "BUY_WATCH"
    LEAN_BUY = "LEAN_BUY"
    NEUTRAL = "NEUTRAL"
    LEAN_SELL = "LEAN_SELL"
    SELL_WATCH = "SELL_WATCH"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"


LADDER = (Hint.SELL_WATCH, Hint.LEAN_SELL, Hint.NEUTRAL, Hint.LEAN_BUY, Hint.BUY_WATCH)
HINT_ZH: Mapping[Hint, str] = {
    Hint.BUY_WATCH: "买入提示",
    Hint.LEAN_BUY: "偏多观察",
    Hint.NEUTRAL: "中性",
    Hint.LEAN_SELL: "偏空观察",
    Hint.SELL_WATCH: "卖出提示",
    Hint.INSUFFICIENT_DATA: "数据不足, 不给提示",
}
COMPONENT_ZH: Mapping[str, str] = {
    "V": "估值", "M": "价格动量", "O": "期权情绪", "N": "新闻", "R": "个股风险",
}  # fmt: skip


HINT_EN: Mapping[Hint, str] = {
    Hint.BUY_WATCH: "Buy watch",
    Hint.LEAN_BUY: "Lean buy",
    Hint.NEUTRAL: "Neutral",
    Hint.LEAN_SELL: "Lean sell",
    Hint.SELL_WATCH: "Sell watch",
    Hint.INSUFFICIENT_DATA: "Insufficient data, no hint",
}
COMPONENT_EN: Mapping[str, str] = {
    "V": "Valuation", "M": "Momentum", "O": "Options sentiment", "N": "News", "R": "Stock risk",
}  # fmt: skip
# English for the fixed Chinese texts of reasons / blocks / invalidations (UI language switch)
_SIDE_EN = {"偏多": "bullish", "偏空": "bearish", "中性": "neutral"}
_TEXT_EN: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(p), r)
    for p, r in (
        (
            r"^个股风险 R4 \(EXIT_THESIS_INVALIDATED\): 强制卖出提示$",
            "Stock risk R4 (EXIT_THESIS_INVALIDATED): forced sell watch",
        ),
        (
            r"^严重高估且动量分 < 40: 至少偏空观察$",
            "Severely overvalued and momentum < 40: at least lean sell",
        ),
        (r"^估值缺失: 最多偏多观察$", "Valuation missing: at most lean buy"),
        (r"^估值状态 (.+): 不给买入档$", r"Valuation status \1: no buy tier"),
        (r"^个股风险未知: 最多偏多观察$", "Stock risk unknown: at most lean buy"),
        (r"^个股风险 (\S+) 高于 R2: 不给买入档$", r"Stock risk \1 above R2: no buy tier"),
        (r"^入场状态 (.+): 不给买入档$", r"Entry state \1: no buy tier"),
        (r"^入场状态未知: 最多偏多观察$", "Entry state unknown: at most lean buy"),
        (r"^大盘风险 R4: 不给买入档$", "Market risk R4: no buy tier"),
        (r"^大盘风险未知: 最多偏多观察$", "Market risk unknown: at most lean buy"),
        (r"^个股风险升到 R3 或以上$", "Stock risk rises to R3 or higher"),
        (r"^估值转为 (.+)$", r"Valuation turns \1"),
        (r"^动量分跌破 50$", "Momentum score falls below 50"),
        (r"^入场状态变为 (.+)$", r"Entry state becomes \1"),
        (r"^个股风险回落到 R2 或以下$", "Stock risk falls back to R2 or lower"),
        (r"^估值回到 FAIRLY_VALUED 或更便宜$", "Valuation back to FAIRLY_VALUED or cheaper"),
        (r"^动量分回到 50 以上$", "Momentum score back above 50"),
    )
)
_REASON = re.compile(r"^(.+?)(偏多|偏空|中性) \(原始值 (.*), 置信度 ([0-9.]+), 来源 (.*)\)$")
_COMPONENT_BY_ZH = {v: k for k, v in COMPONENT_ZH.items()}


def text_en(zh: str) -> str:
    """English of one reason / block / invalidation text (unknown text is returned as is)."""
    m = _REASON.match(zh)
    if m and m.group(1) in _COMPONENT_BY_ZH:
        name = COMPONENT_EN[_COMPONENT_BY_ZH[m.group(1)]]
        return (f"{name} {_SIDE_EN[m.group(2)]} (raw {m.group(3)}, confidence {m.group(4)}, "
                f"source {m.group(5)})")  # fmt: skip
    for pat, rep in _TEXT_EN:
        if pat.match(zh):
            return pat.sub(rep, zh)
    return zh


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


# ---- inputs --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Scored:
    """One raw signal: value, confidence (0..1) and where / when it came from."""

    value: float
    confidence: float
    source: str = "unknown"
    as_of: datetime | None = None


@dataclass(frozen=True, slots=True)
class HintInputs:
    valuation: Scored | None = None  # valuation_score 0..100
    valuation_status: str | None = None  # UNDERVALUED / FAIRLY_VALUED / OVERVALUED / ...
    momentum: Scored | None = None  # momentum score 0..100
    options: Mapping[str, Scored] = field(default_factory=dict)  # component name -> [-1, 1]
    news: Scored | None = None  # news_score() result, already in [-1, 1]
    risk_level: str | None = None  # R0..R4, None = unknown
    risk_coverage: float = 0.0
    risk_source: str = "unknown"
    entry_state: str | None = None  # SafetyResult.state
    market_risk_level: str | None = None  # regime.market_risk level R0..R4


@dataclass(frozen=True, slots=True)
class NewsEvent:
    """One event cluster as the news layer reports it (intelligence.news.EventCluster)."""

    direction: str
    magnitude: float  # 0..1
    evidence_type: str
    published_at: datetime  # first publication (aware); must be known at `as_of`
    source: str = "news"


# ---- news component (new: time decay) ------------------------------------------------------


def news_score(events: Iterable[NewsEvent], as_of: datetime,
               trading_days_between: Callable[[date, date], int],
               local_date: Callable[[datetime], date]) -> Scored | None:  # fmt: skip
    """Sum of sign x magnitude x evidence weight x 0.5^(age / 3 trading days) over the last
    10 trading days, clipped to [-1, 1]. Events published after `as_of` are ignored (no look-
    ahead). No directional event -> None (missing, never 0)."""
    total, count, newest = 0.0, 0, None
    today = local_date(as_of)
    for e in events:
        sign = NEWS_SIGN.get(e.direction, 0)
        if sign == 0 or e.published_at > as_of:
            continue
        age = trading_days_between(local_date(e.published_at), today)
        if age < 0 or age > NEWS_LOOKBACK_DAYS:
            continue
        w = NEWS_EVIDENCE_WEIGHT.get(e.evidence_type, 0.0)
        total += sign * _clip(e.magnitude, 0.0, 1.0) * w * 0.5 ** (age / NEWS_HALF_LIFE_DAYS)
        count += 1
        newest = e.published_at if newest is None or e.published_at > newest else newest
    if count == 0:
        return None
    return Scored(_clip(total), min(1.0, count / 3) * 0.8, "news", newest)


def calendar_day_counter(calendar: Any) -> Callable[[date, date], int]:
    """Trading days from `a` (exclusive) to `b` (inclusive) on a pqp.calendar calendar."""

    def between(a: date, b: date) -> int:
        if b < a:
            return -1
        return max(0, len(calendar.sessions(a, b)) - (1 if calendar.is_trading_day(a) else 0))

    return between


# ---- result --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Component:
    name: str
    x: float
    confidence: float
    weight: float
    raw: Any
    source: str
    as_of: datetime | None

    @property
    def contribution(self) -> float:
        return self.weight * self.confidence * self.x


@dataclass(frozen=True, slots=True)
class HintResult:
    hint: Hint
    score: float | None  # -100..+100; None when not computable
    coverage: float
    components: tuple[Component, ...]
    reasons: tuple[str, ...]
    blocked_by: tuple[str, ...]
    invalidation: tuple[str, ...]
    flags: tuple[str, ...]
    rule_version: str = RULE_VERSION
    status: str = "UNVERIFIED_SIGNAL"
    note: str = NO_ADVICE
    execution: str = NO_EXECUTION

    def as_dict(self) -> dict[str, Any]:
        return {
            "hint": self.hint.value,
            "hint_label": HINT_ZH[self.hint],
            "hint_label_en": HINT_EN[self.hint],
            "score": None if self.score is None else round(self.score, 1),
            "coverage": round(self.coverage, 2),
            "components": [
                {
                    "name": c.name,
                    "label": COMPONENT_ZH[c.name],
                    "label_en": COMPONENT_EN[c.name],
                    "x": round(c.x, 3),
                    "confidence": round(c.confidence, 3),
                    "weight": c.weight,
                    "raw": c.raw,
                    "source": c.source,
                    "as_of": c.as_of.isoformat() if c.as_of else None,
                }
                for c in self.components
            ],
            "reasons": list(self.reasons),
            "blocked_by": list(self.blocked_by),
            "invalidation": list(self.invalidation),
            "reasons_en": [text_en(x) for x in self.reasons],
            "blocked_by_en": [text_en(x) for x in self.blocked_by],
            "invalidation_en": [text_en(x) for x in self.invalidation],
            "flags": list(self.flags),
            "rule_version": self.rule_version,
            "status": self.status,
            "note": self.note,
        }


# ---- scoring -------------------------------------------------------------------------------


def _components(inp: HintInputs) -> list[Component]:
    out: list[Component] = []
    if inp.valuation is not None:
        v = inp.valuation
        out.append(Component("V", _clip((v.value - 50) / 50), _clip(v.confidence, 0, 1),
                             WEIGHTS["V"], v.value, v.source, v.as_of))  # fmt: skip
    if inp.momentum is not None:
        m = inp.momentum
        out.append(Component("M", _clip((m.value - 50) / 50), _clip(m.confidence, 0, 1),
                             WEIGHTS["M"], m.value, m.source, m.as_of))  # fmt: skip
    present = {k: s for k, s in inp.options.items() if k in OPTION_WEIGHTS}
    if present:
        wsum = sum(abs(OPTION_WEIGHTS[k]) for k in present)
        x = sum(OPTION_WEIGHTS[k] * _clip(s.value) for k, s in present.items()) / wsum
        conf = sum(_clip(s.confidence, 0, 1) for s in present.values()) / len(present)
        first = next(iter(present.values()))
        dates = [s.as_of for s in present.values() if s.as_of is not None]
        out.append(Component("O", _clip(x), conf, WEIGHTS["O"],
                             {k: s.value for k, s in present.items()}, first.source,
                             max(dates) if dates else None))  # fmt: skip
    if inp.news is not None:
        n = inp.news
        out.append(Component("N", _clip(n.value), _clip(n.confidence, 0, 1), WEIGHTS["N"],
                             n.value, n.source, n.as_of))  # fmt: skip
    level = inp.risk_level
    if level is not None and level in RISK_X:
        out.append(Component("R", RISK_X[level], _clip(inp.risk_coverage, 0, 1),
                             WEIGHTS["R"], level, inp.risk_source, None))  # fmt: skip
    return out


def _tier(score: float) -> Hint:
    if score >= BUY_WATCH_AT:
        return Hint.BUY_WATCH
    if score >= LEAN_BUY_AT:
        return Hint.LEAN_BUY
    if score <= SELL_WATCH_AT:
        return Hint.SELL_WATCH
    if score <= LEAN_SELL_AT:
        return Hint.LEAN_SELL
    return Hint.NEUTRAL


def _toward_neutral(h: Hint) -> Hint:
    i = LADDER.index(h)
    return LADDER[i + 1] if i < 2 else LADDER[i - 1] if i > 2 else h


def _cap_buy(h: Hint, cap: Hint) -> Hint:
    """Lower a buy-side hint to at most `cap` (sell-side hints are untouched)."""
    return cap if LADDER.index(h) > LADDER.index(cap) else h


def _reason(c: Component) -> str:
    side = "偏多" if c.x > 0 else "偏空" if c.x < 0 else "中性"
    if isinstance(c.raw, Mapping):  # options: name=value per component, readable in the UI
        raw: object = ", ".join(f"{k}={float(v):+.2f}" for k, v in c.raw.items())
    else:
        raw = c.raw if not isinstance(c.raw, float) else round(c.raw, 2)
    return (
        f"{COMPONENT_ZH[c.name]}{side} (原始值 {raw}, 置信度 {c.confidence:.2f}, 来源 {c.source})"
    )


def _invalidation(h: Hint) -> tuple[str, ...]:
    if h in (Hint.BUY_WATCH, Hint.LEAN_BUY):
        return ("个股风险升到 R3 或以上", "估值转为 OVERVALUED / SEVERELY_OVERVALUED",
                "动量分跌破 50", "入场状态变为 CHASE / VALUE_TRAP / BEAR_RALLY")  # fmt: skip
    if h in (Hint.SELL_WATCH, Hint.LEAN_SELL):
        return ("个股风险回落到 R2 或以下", "估值回到 FAIRLY_VALUED 或更便宜",
                "动量分回到 50 以上")  # fmt: skip
    return ()


def compute_hint(inp: HintInputs) -> HintResult:
    comps = _components(inp)
    names = {c.name for c in comps}
    coverage = sum(c.weight for c in comps)
    denom = sum(c.weight * c.confidence for c in comps)
    flags: list[str] = ["UNVERIFIED_SIGNAL", "NO_ADVICE"]
    blocked: list[str] = []

    forced: Hint | None = None
    if inp.risk_level == "R4":
        forced = Hint.SELL_WATCH
        blocked.append("个股风险 R4 (EXIT_THESIS_INVALIDATED): 强制卖出提示")
    elif (inp.valuation_status == "SEVERELY_OVERVALUED" and inp.momentum is not None
          and inp.momentum.value < 40):  # fmt: skip
        forced = Hint.LEAN_SELL
        blocked.append("严重高估且动量分 < 40: 至少偏空观察")

    score = 100 * sum(c.contribution for c in comps) / denom if denom > 0 else None
    insufficient = (score is None or coverage < MIN_COVERAGE - 1e-9
                    or not names & {"V", "M"})  # fmt: skip
    if insufficient and forced is None:
        flags.append("INSUFFICIENT_DATA")
        return HintResult(Hint.INSUFFICIENT_DATA, score, coverage, tuple(comps), (), (), (),
                          tuple(flags))  # fmt: skip

    hint = _tier(score) if score is not None else Hint.NEUTRAL
    xs = [c.x for c in comps if c.confidence > 0]
    if len(xs) >= 2 and max(xs) - min(xs) >= CONFLICT_SPREAD - 1e-9:
        flags.append("COMPONENT_CONFLICT")
        hint = _toward_neutral(hint)

    if hint in (Hint.BUY_WATCH, Hint.LEAN_BUY):
        vs = inp.valuation_status
        if vs is None or vs == "INSUFFICIENT_DATA":
            if hint is Hint.BUY_WATCH:
                blocked.append("估值缺失: 最多偏多观察")
            hint = _cap_buy(hint, Hint.LEAN_BUY)
        elif vs not in BUY_VALUATIONS:
            blocked.append(f"估值状态 {vs}: 不给买入档")
            hint = _cap_buy(hint, Hint.NEUTRAL)
        if inp.risk_level is None:
            if hint is Hint.BUY_WATCH:
                blocked.append("个股风险未知: 最多偏多观察")
            hint = _cap_buy(hint, Hint.LEAN_BUY)
        elif RISK_ORDER.index(inp.risk_level) > RISK_ORDER.index("R2"):
            blocked.append(f"个股风险 {inp.risk_level} 高于 R2: 不给买入档")
            hint = _cap_buy(hint, Hint.NEUTRAL)
        if inp.entry_state in BAD_ENTRY_STATES:
            blocked.append(f"入场状态 {inp.entry_state}: 不给买入档")
            hint = _cap_buy(hint, Hint.NEUTRAL)
        elif inp.entry_state is None and hint is Hint.BUY_WATCH:
            blocked.append("入场状态未知: 最多偏多观察")
            hint = _cap_buy(hint, Hint.LEAN_BUY)
        if inp.market_risk_level == "R4":
            blocked.append("大盘风险 R4: 不给买入档")
            hint = _cap_buy(hint, Hint.NEUTRAL)
        elif inp.market_risk_level is None and hint is Hint.BUY_WATCH:
            blocked.append("大盘风险未知: 最多偏多观察")
            hint = _cap_buy(hint, Hint.LEAN_BUY)

    if forced is not None and LADDER.index(hint) > LADDER.index(forced):
        hint = forced
    if insufficient:
        flags.append("INSUFFICIENT_DATA_FORCED_SELL_ONLY")

    top = sorted(comps, key=lambda c: abs(c.contribution), reverse=True)[:3]
    return HintResult(hint, score, coverage, tuple(comps),
                      tuple(_reason(c) for c in top if c.contribution != 0), tuple(blocked),
                      _invalidation(hint), tuple(flags))  # fmt: skip


__all__ = [
    "COMPONENT_EN",
    "HINT_EN",
    "HINT_ZH",
    "RULE_VERSION",
    "WEIGHTS",
    "Component",
    "Hint",
    "HintInputs",
    "HintResult",
    "NewsEvent",
    "Scored",
    "calendar_day_counter",
    "compute_hint",
    "news_score",
    "text_en",
]  # fmt: skip
