"""Step 6: both scores side by side and the quadrant label.

The two scores are computed independently and never averaged or combined; this module issues
no buy / sell / position instruction (that belongs to the later rating stage, R-8).
"""

from __future__ import annotations

from datetime import date

from pqp.calendar import get_calendar
from pqp.factors.entry_safety import compute_entry_safety
from pqp.factors.momentum import compute_momentum
from pqp.factors.params import (
    ENTRY_SAFETY_V1,
    MOMENTUM_V1,
    QUADRANT_HIGH,
    QUADRANT_LOW,
    MomentumSpec,
    SafetySpec,
)
from pqp.factors.quality import calendar_info
from pqp.factors.types import (
    ConfidenceLevel,
    DualScore,
    FactorInput,
    MomentumResult,
    Quadrant,
    SafetyResult,
)
from pqp.factors.validation import bar_problem, input_digest

INTERPRETATION = {
    Quadrant.HIGH_MOMENTUM_HIGH_SAFETY: "趋势健康、位置合理,可进入后续评级与风控评估",
    Quadrant.HIGH_MOMENTUM_LOW_SAFETY: "动量强但位置过热或追高,等待回踩或整理",
    Quadrant.LOW_MOMENTUM_HIGH_SAFETY: "位置合理但缺乏动能,观察并等待动能确认",
    Quadrant.LOW_MOMENTUM_LOW_SAFETY: "动量弱且位置不安全,回避",
    Quadrant.MIXED: "至少一个评分处于中间区间,没有明确结论",
    Quadrant.INSUFFICIENT_DATA: "数据不足,至少一个评分被拒绝",
}
NO_ADVICE = "本库不生成买入、卖出或仓位建议"


def quadrant(m: MomentumResult, s: SafetyResult) -> Quadrant:
    """Boundaries on the rounded scores: high >= 60, low <= 40, otherwise mid (MIXED)."""
    if (
        m.score is None
        or s.score is None
        or m.confidence_level is ConfidenceLevel.INSUFFICIENT
        or s.confidence_level is ConfidenceLevel.INSUFFICIENT
    ):
        return Quadrant.INSUFFICIENT_DATA
    hi_m, lo_m = m.score >= QUADRANT_HIGH, m.score <= QUADRANT_LOW
    hi_s, lo_s = s.score >= QUADRANT_HIGH, s.score <= QUADRANT_LOW
    if hi_m and hi_s:
        return Quadrant.HIGH_MOMENTUM_HIGH_SAFETY
    if hi_m and lo_s:
        return Quadrant.HIGH_MOMENTUM_LOW_SAFETY
    if lo_m and hi_s:
        return Quadrant.LOW_MOMENTUM_HIGH_SAFETY
    if lo_m and lo_s:
        return Quadrant.LOW_MOMENTUM_LOW_SAFETY
    return Quadrant.MIXED


def _sessions(inp: FactorInput) -> list[date]:
    cal = get_calendar(inp.calendar_code)
    days: list[date] = []
    for mapping in (inp.series, inp.market_benchmark or {}, inp.sector_benchmark or {}):
        for series in mapping.values():
            # only valid bars: an invalid one (e.g. naive timestamp) is counted, never used
            days.extend(cal.local_date(b.ts) for b in series.bars if bar_problem(b) is None)
    days.append(cal.local_date(inp.as_of))
    return days


def evaluate(
    inp: FactorInput,
    momentum_spec: MomentumSpec = MOMENTUM_V1,
    safety_spec: SafetySpec = ENTRY_SAFETY_V1,
) -> DualScore:
    momentum = compute_momentum(inp, momentum_spec)
    safety = compute_entry_safety(inp, safety_spec)
    q = quadrant(momentum, safety)
    notes = [NO_ADVICE]
    if ConfidenceLevel.LOW in (momentum.confidence_level, safety.confidence_level):
        notes.append("LOW_CONFIDENCE")
    digest = input_digest(inp, [("specs", [momentum_spec.version, safety_spec.version])])
    return DualScore(
        momentum=momentum,
        entry_safety=safety,
        quadrant=q,
        interpretation=INTERPRETATION[q],
        notes=tuple(notes),
        calendar=calendar_info(inp.calendar_code, _sessions(inp)),
        input_digest=digest,
        manifest_ids=tuple(
            sorted(
                {
                    s.manifest_id
                    for mapping in (
                        inp.series,
                        inp.market_benchmark or {},
                        inp.sector_benchmark or {},
                    )
                    for s in mapping.values()
                    if s.manifest_id
                }
            )
        ),
    )


__all__ = ["evaluate", "quadrant"]
