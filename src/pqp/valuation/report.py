"""Valuation report: separate answers to four separate questions (Phase 6, `report-v1`).

1. Is the business good?            -> fundamentals_quality (growth, margins, FCF, leverage,
                                        dilution) - says nothing about the price;
2. Is the stock cheap?              -> margin of safety status + valuation_score (cheapness);
3. Is the valuation reliable?       -> valuation_confidence, data completeness, PIT status,
                                        model agreement / disagreement, missing inputs;
4. Is there bubble / overheating?   -> bubble risk score + overvaluation score.

These are never merged into one number. A good business is not called cheap; missing data never
produce an optimistic or pessimistic verdict (they produce INSUFFICIENT_DATA / low confidence).
Momentum Score and Entry Safety Score are deliberately NOT inputs.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from pqp.valuation.bubble import (
    BubbleResult,
    OvervaluationResult,
    SupportEvidence,
    bubble_analysis,
    overvaluation,
)
from pqp.valuation.contract import PitView
from pqp.valuation.params import (
    CALIBRATION,
    DISAGREEMENT_DISPERSION,
    PIT_TRUST,
    UNVALIDATED_MODEL_CAP,
    VERSION,
)
from pqp.valuation.relative import Peer, RelativeResult, _median, peer_valuation
from pqp.valuation.scenarios import (
    MarginOfSafety,
    Scenario,
    ScenarioSet,
    completeness,
    evaluate,
    evaluate_set,
    margin_of_safety,
)
from pqp.valuation.types import NO_ADVICE, NON_FINITE, PitStatus, Status, ValuationStatus, finite

UNVALIDATED_ASSUMPTIONS = (
    "DCF / exit-multiple scenario assumptions are inputs, not estimates validated on history",
    "margin-of-safety bands (-20% / +15% / above Bull)",
    "bubble component ramps and weights",
    "support damping 0.5",
    "model disagreement dispersion 0.5",
    "minimum 3 comparable peers",
    "minimum 20 PIT observations for historical percentiles",
)


def _ramp(x: float, a: float, b: float) -> float:
    return 0.0 if x <= a else 1.0 if x >= b else (x - a) / (b - a)


@dataclass(frozen=True, slots=True)
class Agreement:
    method_values: Mapping[str, float]
    agreement: float  # 1 - dispersion (floored at 0); 1.0 with fewer than 2 methods
    dispersion: float | None  # (max - min) / median
    disagreement: bool
    direction_conflict: bool  # some methods above the price, some below
    note: str


def model_agreement(values: Mapping[str, float], price: float | None) -> Agreement:
    vals = {k: v for k, v in values.items() if finite(v) and v > 0}
    if price is not None and not finite(price):
        price = None
    if len(vals) < 2:
        return Agreement(MappingProxyType(vals), 1.0, None, False, False,
                         "fewer than two methods: agreement not assessable")  # fmt: skip
    s = sorted(vals.values())
    med = _median(s)
    disp = (s[-1] - s[0]) / med
    conflict = price is not None and min(s) < price < max(s)
    if not finite(disp):  # V-21e: an overflowed spread is "not assessable", never inf
        return Agreement(MappingProxyType(vals), 0.0, None, True, conflict,
                         f"{NON_FINITE}: method dispersion not representable - treated as "
                         "maximal disagreement")  # fmt: skip
    return Agreement(MappingProxyType(vals), round(max(0.0, 1 - disp), 4), round(disp, 4),
                     disp > DISAGREEMENT_DISPERSION, conflict,
                     "methods disagree" if disp > DISAGREEMENT_DISPERSION else "")  # fmt: skip


@dataclass(frozen=True, slots=True)
class FundamentalsQuality:
    score: float | None  # 0..100 business quality, independent of price
    components: Mapping[str, float | None]
    note: str = "business quality only - a high score does NOT mean the stock is cheap"
    status: Status = Status.OK  # INVALID_INPUT: a component is not computable (V-22)
    invalid: tuple[str, ...] = ()  # components whose inputs / ratio are not finite


def fundamentals_quality(view: PitView) -> FundamentalsQuality:
    """Components and score are validated at every step (V-22): a non-finite input or ratio
    (e.g. an overflowed EBITDA, inf / inf) makes that component INVALID - not missing, not 0 -
    and the score is then not computed (None, status INVALID_INPUT), never NaN."""
    g, margin, fcf, rev = (view.growth("revenue"), view.margin("operating"), view.fcf(),
                           view.cur("revenue"))  # fmt: skip
    nd, ebitda, sg = view.net_debt(), view.ebitda(), view.share_growth()
    invalid: list[str] = []

    def comp(name: str, inputs: Sequence[float | None], raw: Callable[[], float],
             score: Callable[[float], float]) -> float | None:  # fmt: skip
        """inputs -> raw ratio -> 0..1 score; each stage must be finite. The raw ratio is checked
        BEFORE the ramp: an overflowed ratio (e.g. debt / tiny EBITDA = inf) is invalid, it is not
        clamped into a normal-looking score."""
        if any(x is None for x in inputs):
            return None
        if not all(finite(x) for x in inputs):
            invalid.append(f"{name}: input not finite")
            return None
        r = raw()
        if not finite(r):
            invalid.append(f"{name}: intermediate ratio not finite")
            return None
        v = score(r)
        if not finite(v):
            invalid.append(f"{name}: result not finite")
            return None
        return v

    def num(x: float | None) -> float:
        assert x is not None  # comp() returns before raw() when an input is missing
        return x

    lev_ok = ebitda is not None and finite(ebitda) and ebitda > 0
    comps: dict[str, float | None] = {
        "growth": comp("growth", [g], lambda: num(g), lambda r: _ramp(r, 0.0, 0.25)),
        "operating_margin": comp("operating_margin", [margin], lambda: num(margin),
                                 lambda r: _ramp(r, 0.0, 0.30)),
        "fcf_margin": None if rev is not None and finite(rev) and rev <= 0 else comp(
            "fcf_margin", [fcf, rev], lambda: num(fcf) / num(rev), lambda r: _ramp(r, 0.0, 0.20)),
        "leverage": comp("leverage", [nd, ebitda], lambda: num(nd) / num(ebitda),
                         lambda r: 1 - _ramp(r, 1.0, 4.0)) if lev_ok else comp(
            "leverage", [nd, ebitda], lambda: num(nd), lambda r: 0.0 if r > 0 else 1.0),
        "dilution": comp("dilution", [sg], lambda: num(sg), lambda r: 1 - _ramp(r, 0.01, 0.06)),
    }  # fmt: skip
    if invalid:
        why = tuple(f"{NON_FINITE}: {x}" for x in invalid)
        return FundamentalsQuality(None, MappingProxyType(comps), status=Status.INVALID_INPUT,
                                   invalid=why)  # fmt: skip
    have = [v for v in comps.values() if v is not None]
    score = round(100 * sum(have) / len(have), 2) if len(have) >= 3 else None
    if score is not None and not finite(score):  # defensive
        return FundamentalsQuality(None, MappingProxyType(comps), status=Status.INVALID_INPUT,
                                   invalid=(f"{NON_FINITE}: score",))  # fmt: skip
    return FundamentalsQuality(
        score,
        MappingProxyType(comps),
        status=Status.OK if score is not None else Status.INSUFFICIENT_DATA,
    )


@dataclass(frozen=True, slots=True)
class ValuationReport:
    symbol: str
    as_of: str
    mode: str
    status: Status
    # 1. business
    fundamentals: FundamentalsQuality
    # 2. price vs value
    scenarios: ScenarioSet
    margin: MarginOfSafety
    valuation_status: ValuationStatus
    valuation_score: float | None  # 0..100 cheapness (50 = at Base fair value)
    relative: RelativeResult
    # 3. reliability (never merged with the value)
    valuation_confidence: float
    valuation_quality: str  # HIGH / MEDIUM / LOW
    data_completeness: float
    pit_status: PitStatus
    real_pit_validation: str
    agreement: Agreement
    missing_inputs: tuple[str, ...]
    unvalidated_assumptions: tuple[str, ...]
    flags: tuple[str, ...]
    # 4. bubble / overheating
    bubble: BubbleResult
    overvaluation_score: OvervaluationResult
    version: str = VERSION
    calibration: str = CALIBRATION
    note: str = NO_ADVICE


def build_report(view: PitView, bear: Scenario, base: Scenario, bull: Scenario,
                 peers: Sequence[Peer] = (),
                 support: Sequence[SupportEvidence] = ()) -> ValuationReport:  # fmt: skip
    relative = peer_valuation(view, peers)
    price = view.mkt("price")
    pre = evaluate(view, base)  # Base methods (DCF / exit multiple) for the agreement check
    methods = {f"base:{k}": v for k, v in pre.methods.items() if v is not None}
    methods |= {f"peers:{k}": i.implied_price for k, i in relative.implied.items()
                if i.implied_price is not None}  # fmt: skip
    agr = model_agreement(methods, price)
    sset = evaluate_set(view, bear, base, bull, agr.agreement)
    mos = margin_of_safety(price, sset)
    bub = bubble_analysis(view, support)
    ov = overvaluation(mos, relative)
    comp, missing = completeness(view)
    flags = list(view.flags) + list(sset.assumption_flags)
    fq = fundamentals_quality(view)
    non_finite = [f"scenario {s.name}" for s in (sset.bear, sset.base, sset.bull)
                  if any(r.startswith(NON_FINITE) for r in s.reasons)]  # fmt: skip
    if mos.reason.startswith(NON_FINITE):
        non_finite.append("margin of safety")
    if relative.status is Status.INVALID_INPUT or any(
            i.reason.startswith(NON_FINITE) for i in relative.implied.values()):  # fmt: skip
        flags.append("NON_FINITE_RESULT:relative valuation")
    if fq.status is Status.INVALID_INPUT:
        flags.append("NON_FINITE_RESULT:fundamentals quality (score not computed)")
    flags += [f"NON_FINITE_RESULT:{x}" for x in non_finite]
    if agr.disagreement:
        flags.append(f"MODEL_DISAGREEMENT:{agr.dispersion}")
    if agr.direction_conflict:
        flags.append("MODEL_DIRECTION_CONFLICT (some methods above the price, some below)")
    reliability = min(comp, PIT_TRUST[view.pit_status.value], agr.agreement)
    quality = "HIGH" if reliability >= 0.8 else "MEDIUM" if reliability >= 0.6 else "LOW"
    prem = mos.premium_to_base
    score = (None if prem is None or not finite(prem)
             else round(100 * min(1.0, max(0.0, 0.5 - prem / 2)), 2))  # fmt: skip
    status = Status.NOT_APPLICABLE if not view.applicable else (
        Status.INVALID_INPUT if non_finite  # a non-representable result is never OK (V-21)
        else Status.OK if mos.status is not ValuationStatus.INSUFFICIENT_DATA
        else Status.INSUFFICIENT_DATA)  # fmt: skip
    return ValuationReport(
        view.symbol, view.as_of.isoformat(), view.mode, status, fq, sset,
        mos, mos.status, score, relative, round(min(reliability, UNVALIDATED_MODEL_CAP), 4),
        quality, round(comp, 4), view.pit_status, view.real_pit_validation, agr, missing,
        UNVALIDATED_ASSUMPTIONS, tuple(dict.fromkeys(flags)), bub, ov,
    )  # fmt: skip


# ---- interfaces for other layers (plain data; no imports of those layers) ---------------------


def to_opportunity_valuation(view: PitView, report: ValuationReport) -> dict[str, object]:
    """The `valuation` mapping accepted by pqp.intelligence.opportunity.detect (P/E and its PIT
    history). Empty when PE is not applicable - opportunity detection then reports valuation
    as MISSING instead of assuming anything."""
    pe = report.relative.multiples["pe"]
    if pe.status is not Status.OK or pe.value is None:
        return {}
    hist = [h.value for h in view.multiple_history if h.name == "pe" and h.value is not None]
    return {"pe": pe.value, "pe_history": hist, "valuation_status": report.valuation_status.value,
            "valuation_confidence": report.valuation_confidence}  # fmt: skip


def backtest_record(report: ValuationReport) -> dict[str, object]:
    """Flat, versioned record for a future Phase 7 back-test (no back-test is implemented here).
    Carries the PIT status so a back-test can refuse records that are not PIT complete."""
    return {
        "symbol": report.symbol, "as_of": report.as_of, "mode": report.mode,
        "version": report.version, "calibration": report.calibration,
        "pit_status": report.pit_status.value, "real_pit_validation": report.real_pit_validation,
        "status": report.status.value, "valuation_status": report.valuation_status.value,
        "bear": report.margin.bear_value, "base": report.margin.base_value,
        "bull": report.margin.bull_value, "price": report.margin.current_price,
        "valuation_score": report.valuation_score,
        "valuation_confidence": report.valuation_confidence,
        "fundamentals_quality": report.fundamentals.score,
        "fundamentals_quality_status": report.fundamentals.status.value,
        "bubble_risk_score": report.bubble.bubble_risk_score,
        "overvaluation_score": report.overvaluation_score.score,
        "data_completeness": report.data_completeness,
    }  # fmt: skip
