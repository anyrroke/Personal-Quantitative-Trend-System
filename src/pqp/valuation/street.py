"""Street valuation methods side by side (rule `street-v1`, UNVALIDATED; requested 2026-12-22).

What sell-side analysts publish and use, computed from real published inputs - nothing here is
our own forecast. Pure; the runtime fetches the consensus (Yahoo) and the benchmark P/Es.

Methods (each a fair value per share, with its formula, inputs and a confidence label):
* analyst_target - the median 12-month analyst price target (range low - high). Confidence by
  analyst count: >= 10 HIGH, 3-9 MEDIUM, < 3 LOW.
* forward_pe_sector - next-year consensus EPS x the sector ETF's trailing P/E (sector-map-v1).
* forward_pe_market - next-year consensus EPS x SPY's trailing P/E.
* consensus_dcf - 10-year DCF: revenue growth years 1-2 from the consensus revenue estimates
  (only when the consensus base year matches the latest SEC fiscal year within 2 %), years 3-10
  linear to the terminal growth; margin, D&A, working capital, tax, WACC and terminal growth from
  dcf-input-v1.1 Base; capex converges to D&A x (1 + g) by year 10.
* history_dcf - our own dcf-input-v1.1 Base (history rule; conservative for fast growers).

Composite: the median of the available method values, the range min - max. Verdict
(street-verdict-v1): price below 80 % of the median -> UNDERVALUED, above 120 % -> OVERVALUED
(above the highest method -> SEVERELY_OVERVALUED), else FAIRLY_VALUED; fewer than 2 methods ->
INSUFFICIENT_DATA. Score for the research hint's V (user decision 2026-12-22, replaces the
history DCF): cheapness 0-100 = 100 x clamp(0.5 - (price / median - 1) / 2) - the Phase 6
formula with the median in place of the Base value; confidence = 0.1 x methods, at most 0.5
(UNVALIDATED_MODEL_CAP). Indicators shown, not priced:
forward P/E, trailing P/E, EV/EBITDA, PEG (forward P/E / 2-year EPS CAGR in %), consensus growth,
recommendation counts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median
from typing import Any

from pqp.core.financial_inputs import Consensus, Quote
from pqp.valuation.contract import PitView
from pqp.valuation.dcf import DCFAssumptions, run_dcf
from pqp.valuation.dcf_inputs import DcfInputs
from pqp.valuation.types import Status

VERSION = "street-v1"
CALIBRATION = "UNVALIDATED"
YEARS = 10
BAND = 0.20
ALIGN = 0.02
CONFIDENCE_CAP = 0.5  # = UNVALIDATED_MODEL_CAP


@dataclass(frozen=True, slots=True)
class Method:
    name: str
    value: float | None
    confidence: str  # HIGH / MEDIUM / LOW
    formula: str
    inputs: dict[str, Any] = field(default_factory=dict)
    reason: str | None = None
    low: float | None = None
    high: float | None = None

    def view(self) -> dict[str, Any]:
        r = _r
        return {"name": self.name, "value": r(self.value), "low": r(self.low),
                "high": r(self.high), "confidence": self.confidence, "formula": self.formula,
                "inputs": {k: (r(v) if isinstance(v, float) else v)
                           for k, v in self.inputs.items()},
                "reason": self.reason}  # fmt: skip


def _r(v: float | None) -> float | None:
    return None if v is None else round(v, 4)


@dataclass(frozen=True, slots=True)
class Street:
    methods: tuple[Method, ...]
    price: float | None
    central: float | None
    low: float | None
    high: float | None
    verdict: str
    indicators: dict[str, Any]
    flags: tuple[str, ...]

    @property
    def score(self) -> float | None:
        """0-100 cheapness against the median (50 = price at the median)."""
        if self.central is None or self.price is None or self.central <= 0:
            return None
        prem = self.price / self.central - 1
        return round(100 * min(1.0, max(0.0, 0.5 - prem / 2)), 2)

    @property
    def confidence(self) -> float:
        n = sum(1 for m in self.methods if m.value is not None and m.value > 0)
        return 0.0 if self.central is None else round(min(CONFIDENCE_CAP, 0.1 * n), 2)

    def view(self) -> dict[str, Any]:
        return {"rule_version": VERSION, "calibration": CALIBRATION, "band": BAND,
                "score": self.score, "confidence": self.confidence,
                "methods": [m.view() for m in self.methods], "price": _r(self.price),
                "central": _r(self.central), "low": _r(self.low), "high": _r(self.high),
                "verdict": self.verdict, "indicators": self.indicators,
                "flags": list(self.flags)}  # fmt: skip


def _conf(n: int | None) -> str:
    return "HIGH" if n and n >= 10 else "MEDIUM" if n and n >= 3 else "LOW"


def _target(c: Consensus | None) -> Method:
    f = "median analyst 12-month price target (range low - high)"
    if c is None or (c.target_median is None and c.target_mean is None):
        return Method("analyst_target", None, "LOW", f, reason="no published analyst target")
    v = c.target_median if c.target_median is not None else c.target_mean
    return Method("analyst_target", v, _conf(c.analysts), f,
                  {"analysts": c.analysts, "mean": c.target_mean, "source": c.source},
                  low=c.target_low, high=c.target_high)  # fmt: skip


def _pe(name: str, c: Consensus | None, pe: Quote | None, what: str) -> Method:
    f = f"next-year consensus EPS x {what} trailing P/E"
    if c is None or c.eps_next is None:
        return Method(name, None, "MEDIUM", f, reason="no consensus EPS for next year")
    if c.eps_next <= 0:
        return Method(name, None, "MEDIUM", f, reason="next-year consensus EPS <= 0")
    if pe is None or pe.value <= 0:
        return Method(name, None, "MEDIUM", f, reason=f"{what} P/E unavailable")
    return Method(name, c.eps_next * pe.value, "MEDIUM", f,
                  {"eps_next": c.eps_next, "pe": pe.value, "pe_source": pe.source,
                   "eps_analysts": c.eps_analysts})  # fmt: skip


def _consensus_dcf(c: Consensus | None, d: DcfInputs | None, view: PitView | None) -> Method:
    f = ("10-year DCF: growth y1-2 = consensus revenue, y3-10 linear to terminal growth; "
         "other inputs dcf-input-v1.1 Base; capex -> D&A x (1 + g) by year 10")  # fmt: skip
    if c is None or None in (c.revenue_current, c.revenue_next, c.revenue_year_ago):
        return Method("consensus_dcf", None, "MEDIUM", f, reason="no consensus revenue estimates")
    if d is None or view is None or d.base.dcf is None:
        return Method("consensus_dcf", None, "MEDIUM", f,
                      reason="dcf-input-v1.1 Base not available")  # fmt: skip
    base_rev = view.cur("revenue")
    assert c.revenue_current is not None and c.revenue_next is not None
    assert c.revenue_year_ago is not None
    if base_rev is None or abs(c.revenue_year_ago - base_rev) > ALIGN * abs(base_rev):
        return Method("consensus_dcf", None, "MEDIUM", f,
                      {"consensus_base_revenue": c.revenue_year_ago, "sec_revenue": base_rev},
                      reason="consensus base year != latest SEC fiscal year")  # fmt: skip
    b = d.base.dcf
    g1 = c.revenue_current / c.revenue_year_ago - 1
    g2 = c.revenue_next / c.revenue_current - 1
    t = b.terminal_growth
    growth = (g1, g2, *(g2 + (t - g2) * k / (YEARS - 2) for k in range(1, YEARS - 1)))
    c1, c_end = b.capex_pct_revenue, b.da_pct_revenue * (1 + t)
    capex = tuple(c1 + (c_end - c1) * k / (YEARS - 1) for k in range(YEARS))
    a = DCFAssumptions(growth, (b.operating_margin[0],) * YEARS, b.da_pct_revenue, c1,
                       b.nwc_pct_incremental_revenue, b.wacc, t, b.tax_rate,
                       f"{VERSION} consensus", capex)  # fmt: skip
    r = run_dcf(view, a)
    inputs = {"growth_y1": g1, "growth_y2": g2, "terminal_growth": t, "wacc": b.wacc,
              "operating_margin": b.operating_margin[0]}  # fmt: skip
    if r.status is not Status.OK:
        return Method("consensus_dcf", None, "MEDIUM", f, inputs,
                      reason=f"dcf {r.status.value}: {'; '.join(r.reasons)}")  # fmt: skip
    return Method("consensus_dcf", r.fair_value_per_share, "MEDIUM", f, inputs)


def build(price: float | None, consensus: Consensus | None, sector_pe: Quote | None,
          market_pe: Quote | None, d: DcfInputs | None, view: PitView | None,
          history_value: float | None) -> Street:  # fmt: skip
    why = None if history_value is not None else "history DCF Base unavailable"
    hist = Method("history_dcf", history_value, "LOW",
                  "dcf-input-v1.1 Base (3-year history rule, 5 years)", reason=why)  # fmt: skip
    methods = (_target(consensus), _pe("forward_pe_sector", consensus, sector_pe, "sector ETF"),
               _pe("forward_pe_market", consensus, market_pe, "SPY"),
               _consensus_dcf(consensus, d, view), hist)  # fmt: skip
    values = [m.value for m in methods if m.value is not None and m.value > 0]
    flags: list[str] = []
    central = median(values) if len(values) >= 2 else None
    high = max(values) if values else None
    if central is None:
        verdict = "INSUFFICIENT_DATA"
        flags.append("STREET_FEWER_THAN_2_METHODS")
    elif price is None:
        verdict = "INSUFFICIENT_DATA"
        flags.append("NO_PRICE")
    elif price < central * (1 - BAND):
        verdict = "UNDERVALUED"
    elif high is not None and price > high:
        verdict = "SEVERELY_OVERVALUED"
    elif price > central * (1 + BAND):
        verdict = "OVERVALUED"
    else:
        verdict = "FAIRLY_VALUED"
    ind: dict[str, Any] = {}
    if consensus is not None:
        c = consensus
        fpe = price / c.eps_next if price and c.eps_next and c.eps_next > 0 else c.forward_pe
        cagr = None
        if c.eps_next and c.eps_year_ago and c.eps_next > 0 and c.eps_year_ago > 0:
            cagr = (c.eps_next / c.eps_year_ago) ** 0.5 - 1
        ind = {"forward_pe": _r(fpe), "trailing_pe": _r(c.trailing_pe),
               "ev_to_ebitda": _r(c.ev_to_ebitda), "eps_cagr_2y": _r(cagr),
               "peg": _r(fpe / (cagr * 100)) if fpe and cagr and cagr > 0 else None,
               "revenue_growth_current": _r(c.revenue_current / c.revenue_year_ago - 1)
               if c.revenue_current and c.revenue_year_ago else None,
               "revenue_growth_next": _r(c.revenue_next / c.revenue_current - 1)
               if c.revenue_next and c.revenue_current else None,
               "recommendations": dict(c.recommendations), "source": c.source,
               "received_at": c.received_at.isoformat()}  # fmt: skip
    else:
        flags.append("NO_ANALYST_CONSENSUS")
    return Street(methods, price, central, min(values) if values else None,
                  max(values) if values else None, verdict, ind, tuple(flags))  # fmt: skip


__all__ = ["VERSION", "Method", "Street", "build"]
