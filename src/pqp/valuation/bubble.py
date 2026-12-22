"""Bubble & overvaluation detection (Phase 6, `bubble-v1`, every threshold UNVALIDATED).

A high multiple alone is not a bubble. The analysis is two-sided:

* RISK components (0..1, each with evidence): extreme PE / Forward PE / PS / EV/EBITDA (low
  weights), PEG, valuation vs growth, valuation vs margin, valuation vs free cash flow, price
  vs fundamentals divergence, historical multiple percentile (only with enough PIT history),
  multiple expansion speed, growth deceleration under a rich valuation, margin / FCF
  deterioration, dilution, leverage;
* SUPPORT components (counter-evidence for a high valuation): high growth, high margin,
  improving FCF, FCF yield, and caller-supplied qualitative evidence (moat, industry shift,
  long-term contracts, revenue visibility) weighted by evidence type.

    raw_risk   = weighted mean of available risk components (missing ones excluded)
    support    = weighted mean of available support components (0 when none, flagged)
    Bubble Risk Score = 100 * raw_risk * (1 - SUPPORT_DAMPING * support)
                        None (INSUFFICIENT_DATA) when risk coverage < MIN_BUBBLE_COVERAGE

The Overvaluation Score (price vs fair value / peers) is separate from the Bubble Risk Score.
No news or paid data are used; qualitative evidence comes only from the caller.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pqp.valuation.contract import PitView
from pqp.valuation.params import (
    BUBBLE_BANDS,
    CALIBRATION,
    EVIDENCE_WEIGHT,
    MIN_BUBBLE_COVERAGE,
    PIT_TRUST,
    SUPPORT_DAMPING,
    UNVALIDATED_MODEL_CAP,
)
from pqp.valuation.relative import RelativeResult, company_multiples, history_percentile
from pqp.valuation.scenarios import MarginOfSafety
from pqp.valuation.types import Status, check_finite, finite

VERSION = "bubble-v1"
QUALITATIVE_KINDS = frozenset({"MOAT", "INDUSTRY_SHIFT", "LONG_TERM_CONTRACTS",
                               "REVENUE_VISIBILITY", "OTHER"})  # fmt: skip


def _ramp(x: float, a: float, b: float) -> float:
    if x <= a:
        return 0.0
    if x >= b:
        return 1.0
    return (x - a) / (b - a)


@dataclass(frozen=True, slots=True)
class SupportEvidence:
    kind: str  # MOAT / INDUSTRY_SHIFT / LONG_TERM_CONTRACTS / REVENUE_VISIBILITY / OTHER
    strength: float  # 0..1, the caller's assessment
    evidence_type: str  # CONFIRMED_FACT / ANALYST_OPINION / MEDIA_REPORT / MODEL_INFERENCE
    summary: str

    def __post_init__(self) -> None:
        if self.kind not in QUALITATIVE_KINDS:
            raise ValueError(f"unknown support kind {self.kind!r}")
        if self.evidence_type not in EVIDENCE_WEIGHT:
            raise ValueError(f"unknown evidence type {self.evidence_type!r}")
        check_finite("SupportEvidence.strength", self.strength)
        if not 0.0 <= self.strength <= 1.0:
            raise ValueError("strength must be in [0, 1]")


@dataclass(frozen=True, slots=True)
class Component:
    name: str
    side: str  # RISK / SUPPORT
    value: float | None  # 0..1, None when the input is missing / not applicable
    weight: float
    evidence: str


@dataclass(frozen=True, slots=True)
class BubbleResult:
    status: Status
    bubble_risk_score: float | None
    band: str | None
    raw_risk: float | None
    support: float
    coverage: float
    components: tuple[Component, ...]
    evidence: tuple[str, ...]
    counter_evidence: tuple[str, ...]
    invalidation_conditions: tuple[str, ...]
    confidence: float
    flags: tuple[str, ...]
    version: str = VERSION
    calibration: str = CALIBRATION


INVALIDATION: Mapping[str, str] = {
    "peg_high": "EPS growth accelerates so that PEG falls below 2",
    "valuation_vs_growth": "revenue growth rises enough that PS / growth% falls below 0.5",
    "valuation_vs_margin": "operating margin expands above 30% at the current PS",
    "valuation_vs_fcf": "free cash flow grows so that EV/FCF falls below 40",
    "price_vs_fundamentals": "revenue / earnings growth catches up with the price move",
    "multiple_expansion": "the multiple stops expanding (earnings grow into the valuation)",
    "historical_percentile": "the multiple returns below its 80th historical percentile",
    "growth_deceleration": "revenue growth re-accelerates to the prior-year rate",
    "fcf_deterioration": "free cash flow returns to growth",
    "margin_deterioration": "operating margin recovers",
    "dilution": "share count growth falls below 2% a year",
    "leverage": "net debt / EBITDA falls below 2",
    "ps_extreme": "revenue grows into the valuation (PS below 10)",
    "pe_extreme": "earnings grow into the valuation (PE below 40)",
}  # fmt: skip
SUPPORT_INVALIDATION: Mapping[str, str] = {
    "high_growth": "revenue growth falls below 15% (the main support disappears)",
    "high_margin": "operating margin falls below 15%",
    "fcf_improving": "free cash flow stops improving",
    "fcf_yield": "free cash flow yield falls below 2%",
    "qualitative": "the qualitative support (moat / contracts / visibility) is refuted",
}


def _c(name: str, side: str, value: float | None, weight: float, evidence: str) -> Component:
    # non-finite -> missing, never clamped (max(nan, 0.0) would keep NaN)
    v = None if value is None or not finite(value) else min(max(value, 0.0), 1.0)
    return Component(name, side, v, weight, evidence if v is not None else "MISSING")


def bubble_analysis(
    view: PitView, support_evidence: Sequence[SupportEvidence] = ()
) -> BubbleResult:
    if not view.applicable:
        return BubbleResult(Status.NOT_APPLICABLE, None, None, None, 0.0, 0.0, (), (), (), (),
                            0.0, ("no company financial statements",))  # fmt: skip
    m = {k: v.value for k, v in company_multiples(view).items()}
    pe, fpe, ps, peg = m["pe"], m["forward_pe"], m["ps"], m["peg"]
    eve, evfcf, evrev = m["ev_ebitda"], m["ev_fcf"], m["ev_revenue"]
    g = view.growth("revenue")
    g_prev = view.growth_previous("revenue")
    margin, margin_prev = view.margin("operating"), view.margin("operating", previous=True)
    fcf, fcf_prev = view.fcf(), view.fcf(previous=True)
    price, price_1y = view.mkt("price"), view.mkt("price_1y_ago")
    mc = view.market_cap()
    flags: list[str] = []

    def opt(cond: bool, f: float) -> float | None:
        return f if cond else None

    # valuation vs growth
    if ps is None or g is None:
        vg = None
    elif g > 0:
        vg = _ramp(ps / (g * 100), 0.5, 1.5)
    else:
        vg = _ramp(ps, 2.0, 5.0)
    # valuation vs FCF
    if evfcf is not None:
        vf: float | None = _ramp(evfcf, 40, 100)
    elif fcf is not None and fcf <= 0 and evrev is not None:
        vf = _ramp(evrev, 3, 10)
    else:
        vf = None
    # price vs fundamentals
    pv = None
    if price is not None and price_1y is not None and price_1y > 0:
        fund = g if g is not None else view.growth("eps_diluted")
        if fund is not None:
            pv = _ramp((price / price_1y - 1) - fund, 0.3, 1.0)
    # historical percentile (PS preferred; PE otherwise)
    hp_name, hp_cur = ("ps", ps) if ps is not None else ("pe", pe)
    hp = history_percentile(view, hp_name, hp_cur)
    hist = _ramp(hp.percentile, 0.8, 1.0) if hp.percentile is not None else None
    if hp.status is not Status.OK:
        flags.append(f"HISTORY_MISSING:{hp.reason}")
    # multiple expansion (PS one year ago from PIT price / shares / revenue)
    exp = None
    rev_prev = view.prev("revenue")
    # R6-08: the share basis of a year ago must match the one used today (market_cap uses basic
    # shares), so diluted shares are not mixed in
    sh_prev = view.prev("shares_outstanding")
    if ps is not None and price_1y and rev_prev and sh_prev and rev_prev > 0:
        ps_prev = price_1y * sh_prev / rev_prev
        if ps_prev > 0:
            exp = _ramp(ps / ps_prev - 1, 0.3, 1.0)
    # deterioration
    decel = None
    if g is not None and g_prev is not None and ps is not None:
        decel = _ramp(g_prev - g, 0.05, 0.25) * _ramp(ps, 3, 10)
    md = _ramp(margin_prev - margin, 0.02, 0.10) if margin is not None and (
        margin_prev is not None) else None  # fmt: skip
    fd = None
    if fcf is not None and fcf_prev is not None and fcf_prev > 0:
        fd = 1.0 if fcf <= 0 else _ramp(-(fcf / fcf_prev - 1), 0.1, 0.5)
    sg = view.share_growth()
    nd, ebitda = view.net_debt(), view.ebitda()
    lev = None
    if nd is not None and ebitda is not None:
        lev = (1.0 if nd > 0 else 0.0) if ebitda <= 0 else _ramp(nd / ebitda, 2, 5)
    risk = [
        _c("pe_extreme", "RISK", opt(pe is not None, _ramp(pe or 0, 40, 100)), 0.5, f"PE {pe}"),
        _c("forward_pe_extreme", "RISK", opt(fpe is not None, _ramp(fpe or 0, 35, 80)), 0.5,
           f"forward PE {fpe}"),
        _c("ps_extreme", "RISK", opt(ps is not None, _ramp(ps or 0, 10, 30)), 0.75, f"PS {ps}"),
        _c("peg_high", "RISK", opt(peg is not None, _ramp(peg or 0, 2, 4)), 1.0, f"PEG {peg}"),
        _c("ev_ebitda_extreme", "RISK", opt(eve is not None, _ramp(eve or 0, 25, 60)), 0.75,
           f"EV/EBITDA {eve}"),
        _c("valuation_vs_growth", "RISK", vg, 1.0, f"PS {ps} vs revenue growth {g}"),
        _c("valuation_vs_margin", "RISK",
           opt(ps is not None and margin is not None,
               _ramp(ps or 0, 5, 20) * (1 - _ramp(margin or 0, 0.10, 0.30))), 0.75,
           f"PS {ps} vs operating margin {margin}"),
        _c("valuation_vs_fcf", "RISK", vf, 1.0, f"EV/FCF {evfcf}, FCF {fcf}"),
        _c("price_vs_fundamentals", "RISK", pv, 1.0, "1y price change minus fundamental growth"),
        _c("historical_percentile", "RISK", hist, 0.75,
           f"{hp_name} historical percentile {hp.percentile} (n={hp.observations})"),
        _c("multiple_expansion", "RISK", exp, 1.0, "PS change over one year"),
        _c("growth_deceleration", "RISK", decel, 0.75,
           f"revenue growth {g} vs prior {g_prev} at PS {ps}"),
        _c("margin_deterioration", "RISK", md, 0.5, f"operating margin {margin} vs {margin_prev}"),
        _c("fcf_deterioration", "RISK", fd, 0.5, f"FCF {fcf} vs {fcf_prev}"),
        _c("dilution", "RISK", opt(sg is not None, _ramp(sg or 0, 0.02, 0.08)), 0.5,
           f"share count growth {sg}"),
        _c("leverage", "RISK", lev, 0.5, f"net debt {nd} / EBITDA {ebitda}"),
    ]  # fmt: skip
    fi = None
    if fcf is not None and fcf_prev is not None:
        if fcf_prev <= 0 < fcf:
            fi = 1.0
        elif fcf_prev > 0 and fcf > 0:
            fi = _ramp(fcf / fcf_prev - 1, 0.1, 0.5)
    fy = _ramp(fcf / mc, 0.02, 0.06) if fcf is not None and mc else None
    qual = max((e.strength * EVIDENCE_WEIGHT[e.evidence_type] for e in support_evidence),
               default=None)  # fmt: skip
    sup = [
        _c("high_growth", "SUPPORT", opt(g is not None, _ramp(g or 0, 0.15, 0.40)), 1.0,
           f"revenue growth {g}"),
        _c("high_margin", "SUPPORT", opt(margin is not None, _ramp(margin or 0, 0.15, 0.35)),
           0.75, f"operating margin {margin}"),
        _c("fcf_improving", "SUPPORT", fi, 0.75, f"FCF {fcf_prev} -> {fcf}"),
        _c("fcf_yield", "SUPPORT", fy, 0.5, "FCF / market cap"),
        _c("qualitative", "SUPPORT", qual, 1.0,
           "; ".join(f"{e.kind} [{e.evidence_type}] {e.summary}" for e in support_evidence)),
    ]  # fmt: skip
    total = sum(c.weight for c in risk)
    have = [c for c in risk if c.value is not None]
    coverage = sum(c.weight for c in have) / total
    raw = (sum(c.weight * (c.value or 0) for c in have) / sum(c.weight for c in have)
           if have else None)  # fmt: skip
    have_s = [c for c in sup if c.value is not None]
    support = (sum(c.weight * (c.value or 0) for c in have_s) / sum(c.weight for c in have_s)
               if have_s else 0.0)  # fmt: skip
    if not have_s:
        flags.append("NO_SUPPORT_DATA (counter-evidence could not be assessed)")
    conf = round(min(coverage, PIT_TRUST[view.pit_status.value], UNVALIDATED_MODEL_CAP), 4)
    evidence = tuple(f"{c.name}: {c.evidence}" for c in risk if (c.value or 0) >= 0.5)
    counter = tuple(f"{c.name}: {c.evidence}" for c in sup if (c.value or 0) >= 0.5)
    inval = tuple(INVALIDATION[c.name] for c in risk if (c.value or 0) >= 0.5 and
                  c.name in INVALIDATION) + tuple(SUPPORT_INVALIDATION[c.name] for c in sup
                                                  if (c.value or 0) >= 0.5)  # fmt: skip
    if coverage < MIN_BUBBLE_COVERAGE or raw is None:
        return BubbleResult(Status.INSUFFICIENT_DATA, None, None, raw, round(support, 4),
                            round(coverage, 4), tuple(risk + sup), evidence, counter, inval, conf,
                            tuple(flags))  # fmt: skip
    score = round(100 * raw * (1 - SUPPORT_DAMPING * support), 2)
    if not finite(score):
        return BubbleResult(Status.INSUFFICIENT_DATA, None, None, None, round(support, 4),
                            round(coverage, 4), tuple(risk + sup), evidence, counter, inval, conf,
                            (*flags, "NON_FINITE_SCORE"))  # fmt: skip
    band = next(name for floor, name in BUBBLE_BANDS if score >= floor)
    return BubbleResult(Status.OK, score, band, round(raw, 4), round(support, 4),
                        round(coverage, 4), tuple(risk + sup), evidence, counter, inval, conf,
                        tuple(flags))  # fmt: skip


@dataclass(frozen=True, slots=True)
class OvervaluationResult:
    status: Status
    score: float | None  # 0..100, price premium to fair value / peers
    premium_to_base: float | None
    median_premium_to_peers: float | None
    calibration: str = CALIBRATION


def overvaluation(mos: MarginOfSafety, relative: RelativeResult | None) -> OvervaluationResult:
    parts: list[float] = []
    pb = mos.premium_to_base if mos.premium_to_base is None or finite(mos.premium_to_base) else None
    if pb is not None:
        parts.append(_ramp(pb, 0.0, 1.0))
    prems = sorted(i.premium_to_peers for i in (relative.implied.values() if relative else ())
                   if i.premium_to_peers is not None and finite(i.premium_to_peers)
                   and i.peer_median is not None
                   and i.status is Status.OK)  # fmt: skip
    pp = prems[len(prems) // 2] if prems else None
    if pp is not None:
        parts.append(_ramp(pp, 0.0, 1.0))
    if not parts:
        return OvervaluationResult(Status.INSUFFICIENT_DATA, None, pb, pp)
    return OvervaluationResult(Status.OK, round(100 * sum(parts) / len(parts), 2), pb, pp)
