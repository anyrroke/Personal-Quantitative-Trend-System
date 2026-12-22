"""Bull / Base / Bear fair value scenarios and margin of safety (Phase 6, UNVALIDATED).

Each scenario keeps its own, independent assumptions: a DCF assumption set and/or an explicit
exit multiple (an assumption, not a peer average). Its fair value is the mean of the methods that
produced a usable value; methods are also reported separately. Checks:

* assumption order: growth, margins, terminal growth and exit multiples Bear <= Base <= Bull;
  WACC Bear >= Base >= Bull (violations flagged, not silently fixed);
* result order: Bear <= Base <= Bull fair values (violation -> flagged; margin of safety is
  then INSUFFICIENT_DATA, a contradictory scenario set never yields a valuation verdict).

Margin of safety (premium = price / base - 1; thresholds UNVALIDATED):
UNDERVALUED premium <= -20%; FAIRLY_VALUED <= +15%; OVERVALUED above; SEVERELY_OVERVALUED when
the price is above the Bull fair value; INSUFFICIENT_DATA when Bear/Base/Bull are not all usable.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from pqp.valuation.contract import PitView
from pqp.valuation.dcf import DCFAssumptions, DCFResult, run_dcf
from pqp.valuation.params import (
    CALIBRATION,
    FAIR_PREMIUM_MAX,
    PIT_TRUST,
    UNDERVALUED_PREMIUM,
    UNVALIDATED_MODEL_CAP,
)
from pqp.valuation.relative import company_multiples
from pqp.valuation.types import NON_FINITE, Status, ValuationStatus, finite

VERSION = "scenarios-v1"
CORE_INPUTS = ("revenue", "ebit", "net_income", "eps", "fcf", "cash", "total_debt",
               "diluted_shares", "tax_rate", "depreciation_amortization", "price")  # fmt: skip


@dataclass(frozen=True, slots=True)
class Scenario:
    name: str  # BEAR / BASE / BULL
    dcf: DCFAssumptions | None = None
    exit_multiple: tuple[str, float] | None = None  # ("ev_ebitda", 18.0) - an assumption
    key_risks: tuple[str, ...] = ()
    cash_flow_note: str = ""


@dataclass(frozen=True, slots=True)
class ScenarioResult:
    name: str
    status: Status
    fair_value: float | None
    methods: Mapping[str, float | None]  # "dcf", "multiple:ev_ebitda" ...
    dcf: DCFResult | None
    assumptions: Mapping[str, object]
    key_risks: tuple[str, ...]
    data_completeness: float
    confidence: float
    reasons: tuple[str, ...]


def completeness(view: PitView) -> tuple[float, tuple[str, ...]]:
    getters = {
        "revenue": view.cur("revenue"), "ebit": view.ebit(), "net_income": view.cur("net_income"),
        "eps": view.eps(), "fcf": view.fcf(), "cash": view.cur("cash"),
        "total_debt": view.cur("total_debt"), "diluted_shares": view.diluted_shares(),
        "tax_rate": view.cur("tax_rate"),
        "depreciation_amortization": view.cur("depreciation_amortization"),
        "price": view.mkt("price"),
    }  # fmt: skip
    missing = tuple(k for k in CORE_INPUTS if getters[k] is None)
    return 1 - len(missing) / len(CORE_INPUTS), missing


def _exit_value(view: PitView, name: str, m: float) -> tuple[float | None, str]:
    shares, nd = view.diluted_shares(), view.net_debt()
    metric = {"pe": view.eps(), "forward_pe": view.cur("forward_eps"), "ps": view.cur("revenue"),
              "ev_ebitda": view.ebitda(), "ev_revenue": view.cur("revenue"),
              "ev_fcf": view.fcf()}.get(name)  # fmt: skip
    if not finite(m):
        return None, f"exit multiple {name} not a finite number: {m!r}"
    if name not in ("pe", "forward_pe", "ps", "ev_ebitda", "ev_revenue", "ev_fcf") or m <= 0:
        return None, f"unsupported exit multiple {name}={m}"
    if metric is None or metric <= 0:
        return None, f"{name}: metric missing or <= 0 (multiple not applicable)"
    if name in ("pe", "forward_pe"):
        v0 = m * metric
        return (v0, "") if finite(v0) else (None, "exit value not finite")
    if shares is None or not finite(shares) or shares <= 0:  # R6-01: never a sign flip
        return None, "diluted shares missing or <= 0"
    if name == "ps":
        v1 = m * metric / shares
        return (v1, "") if finite(v1) else (None, "exit value not finite")
    if nd is None:
        return None, "net debt missing"
    v = (m * metric - nd) / shares
    if not finite(v):
        return None, "exit value not finite"
    return (v, "") if v > 0 else (None, "implied equity <= 0")


def _check_agreement(agreement: object) -> None:
    """V-21f: the agreement factor caps the confidence; it must be a finite number in [0, 1]."""
    if not finite(agreement) or not 0.0 <= agreement <= 1.0:  # type: ignore[operator]
        raise ValueError(f"agreement must be a finite number in [0, 1], got {agreement!r}")


def evaluate(view: PitView, s: Scenario, agreement: float = 1.0) -> ScenarioResult:
    _check_agreement(agreement)
    comp, missing = completeness(view)
    methods: dict[str, float | None] = {}
    reasons: list[str] = []
    dres = None
    if s.dcf is not None:
        dres = run_dcf(view, s.dcf)
        methods["dcf"] = dres.fair_value_per_share
        if dres.status is not Status.OK:
            reasons.append(f"dcf {dres.status.value}: {'; '.join(dres.reasons or dres.missing)}")
    if s.exit_multiple is not None:
        v, why = _exit_value(view, *s.exit_multiple)
        methods[f"multiple:{s.exit_multiple[0]}"] = v
        if why:
            reasons.append(why)
    usable = [v for v in methods.values() if v is not None and finite(v)]
    # mean of shares (v / n), not sum / n: finite values near the float limit cannot overflow the
    # intermediate sum (V-21a); the result is still validated - never reported OK unless finite
    fair = sum(v / len(usable) for v in usable) if usable else None
    if fair is not None and not finite(fair):
        reasons.append(f"{NON_FINITE}: scenario fair value not representable ({fair!r})")
        fair = None
        status = Status.INVALID_INPUT
    elif not view.applicable:
        # R6-02: a not-applicable scenario carries no fair value (no verdict can follow)
        if fair is not None:
            reasons.append("no company financial statements: fair value not applicable")
        fair = None
        status = Status.NOT_APPLICABLE
    elif fair is None:
        status = Status.INSUFFICIENT_DATA
    else:
        status = Status.OK
    assumptions: dict[str, object] = {}
    if s.dcf is not None:
        a = s.dcf
        assumptions |= {"revenue_growth": a.revenue_growth, "operating_margin": a.operating_margin,
                        "tax_rate": a.tax_rate, "da_pct_revenue": a.da_pct_revenue,
                        "capex_pct_revenue": a.capex_pct_revenue,
                        **({"capex_path": a.capex_path} if a.capex_path is not None else {}),
                        "nwc_pct_incremental_revenue": a.nwc_pct_incremental_revenue,
                        "wacc": a.wacc, "terminal_growth": a.terminal_growth}  # fmt: skip
    if s.exit_multiple is not None:
        assumptions["exit_multiple"] = s.exit_multiple
    if s.cash_flow_note:
        assumptions["cash_flow_note"] = s.cash_flow_note
    if missing:
        reasons.append("missing inputs: " + ", ".join(missing))
    conf = min(comp, PIT_TRUST[view.pit_status.value], agreement, UNVALIDATED_MODEL_CAP)
    return ScenarioResult(s.name, status, fair, MappingProxyType(methods), dres,
                          MappingProxyType(assumptions), s.key_risks, round(comp, 4),
                          round(conf, 4), tuple(reasons))  # fmt: skip


@dataclass(frozen=True, slots=True)
class ScenarioSet:
    bear: ScenarioResult
    base: ScenarioResult
    bull: ScenarioResult
    assumption_flags: tuple[str, ...]
    result_order_ok: bool | None  # None when not all three have a fair value
    version: str = VERSION
    calibration: str = CALIBRATION


def _mean(xs: Sequence[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None  # R6-03: empty forecast -> no order check


def _assumption_flags(bear: Scenario, base: Scenario, bull: Scenario) -> list[str]:
    flags: list[str] = []
    if (bear.dcf, bear.exit_multiple) == (base.dcf, base.exit_multiple) == (
            bull.dcf, bull.exit_multiple):  # fmt: skip
        flags.append("SCENARIOS_IDENTICAL")
    if bear.dcf and base.dcf and bull.dcf:
        trio = (bear.dcf, base.dcf, bull.dcf)
        for label, key in (("revenue_growth", lambda a: _mean(a.revenue_growth)),
                           ("operating_margin", lambda a: _mean(a.operating_margin)),
                           ("terminal_growth", lambda a: a.terminal_growth)):  # fmt: skip
            v = [key(a) for a in trio]
            if any(x is None for x in v):
                continue
            if not v[0] <= v[1] <= v[2]:  # type: ignore[operator]
                flags.append(f"ASSUMPTION_ORDER:{label}")
        w = [a.wacc for a in trio]
        if not w[0] >= w[1] >= w[2]:
            flags.append("ASSUMPTION_ORDER:wacc")
    exits = [s.exit_multiple for s in (bear, base, bull)]
    if all(exits) and len({e[0] for e in exits if e}) == 1:
        m = [e[1] for e in exits if e]
        if not m[0] <= m[1] <= m[2]:
            flags.append("ASSUMPTION_ORDER:exit_multiple")
    return flags


def evaluate_set(view: PitView, bear: Scenario, base: Scenario, bull: Scenario,
                 agreement: float = 1.0) -> ScenarioSet:  # fmt: skip
    _check_agreement(agreement)
    names = (bear.name, base.name, bull.name)
    if names != ("BEAR", "BASE", "BULL"):
        raise ValueError(f"scenarios must be BEAR, BASE, BULL in order, got {names}")
    rb, rm, ru = (evaluate(view, s, agreement) for s in (bear, base, bull))
    flags = _assumption_flags(bear, base, bull)
    vals = [r.fair_value for r in (rb, rm, ru)]
    order = None
    if all(v is not None for v in vals):
        order = vals[0] <= vals[1] <= vals[2]  # type: ignore[operator]
        if not order:
            flags.append("RESULT_ORDER_VIOLATION")
    return ScenarioSet(rb, rm, ru, tuple(flags), order)


# ---- margin of safety ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MarginOfSafety:
    status: ValuationStatus
    current_price: float | None
    bear_value: float | None
    base_value: float | None
    bull_value: float | None
    upside_to_base: float | None  # base / price - 1
    downside_to_bear: float | None  # bear / price - 1
    margin_of_safety: float | None  # (base - price) / base
    premium_to_base: float | None  # price / base - 1
    reason: str = ""
    calibration: str = CALIBRATION


def margin_of_safety(price: float | None, scenarios: ScenarioSet) -> MarginOfSafety:
    bear, base, bull = (scenarios.bear.fair_value, scenarios.base.fair_value,
                        scenarios.bull.fair_value)  # fmt: skip

    def insufficient(why: str) -> MarginOfSafety:
        return MarginOfSafety(ValuationStatus.INSUFFICIENT_DATA, price, bear, base, bull,
                              None, None, None, None, why)  # fmt: skip

    if price is None or not finite(price) or price <= 0:
        return insufficient("current price missing or invalid")
    if bear is None or base is None or bull is None:
        return insufficient("Bear / Base / Bull fair values not all available")
    if not all(finite(x) for x in (bear, base, bull)):
        return insufficient("a scenario fair value is not finite")
    if base <= 0:
        return insufficient("base fair value <= 0")
    if any(r.status is not Status.OK for r in (scenarios.bear, scenarios.base, scenarios.bull)):
        return insufficient("a scenario status is not OK (R6-02)")
    if scenarios.result_order_ok is False:
        return insufficient("scenario results out of order (Bear <= Base <= Bull violated)")
    premium = (price - base) / base  # not price / base - 1: exact at band edges (-20% / +15%)
    ratios = {"upside_to_base": base / price - 1, "downside_to_bear": bear / price - 1,
              "margin_of_safety": (base - price) / base, "premium_to_base": premium}  # fmt: skip
    bad = [k for k, v in ratios.items() if not finite(v)]
    if bad:  # V-21c: a tiny price / base overflows the ratios - no verdict, never OK
        return insufficient(f"{NON_FINITE}: {', '.join(bad)} not representable")
    if price > bull:
        status = ValuationStatus.SEVERELY_OVERVALUED
    elif premium <= UNDERVALUED_PREMIUM:
        status = ValuationStatus.UNDERVALUED
    elif premium <= FAIR_PREMIUM_MAX:
        status = ValuationStatus.FAIRLY_VALUED
    else:
        status = ValuationStatus.OVERVALUED
    return MarginOfSafety(status, price, bear, base, bull, base / price - 1, bear / price - 1,
                          (base - price) / base, premium)  # fmt: skip


def implied_multiples(view: PitView) -> Mapping[str, float | None]:
    """Convenience: the company's current multiples (values only)."""
    return {k: m.value for k, m in company_multiples(view).items()}
