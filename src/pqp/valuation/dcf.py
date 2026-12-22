"""Discounted cash flow valuation (Phase 6, `dcf-v1`, assumptions UNVALIDATED).

Unlevered free cash flow per forecast year t:

    revenue_t = revenue_{t-1} * (1 + g_t)
    EBIT_t    = revenue_t * operating_margin_t
    NOPAT_t   = EBIT_t * (1 - tax)        if EBIT_t > 0, else EBIT_t (no tax credit on losses)
    FCF_t     = NOPAT_t + D&A_t - CapEx_t - dNWC_t
                D&A_t = revenue_t * da_pct ; CapEx_t = revenue_t * capex_pct
                dNWC_t = (revenue_t - revenue_{t-1}) * nwc_pct
    PV        = sum FCF_t / (1 + WACC)^t
    TV        = FCF_N * (1 + g_T) / (WACC - g_T)      (Gordon growth; requires g_T < WACC)
    EV        = PV + TV / (1 + WACC)^N
    Equity    = EV - (total debt - cash)
    Fair value per share = Equity / diluted shares

Never zero-fills: missing base revenue, cash, debt or shares -> MISSING (no value). Invalid
parameters (g_T >= WACC, WACC <= 0, ...) -> INVALID_INPUT. A non-positive terminal FCF or
non-positive equity -> NOT_MEANINGFUL (no fair value, the reason is reported).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

from pqp.valuation.contract import PitView
from pqp.valuation.params import (
    CALIBRATION,
    EXTREME_GROWTH,
    MAX_FORECAST_YEARS,
    MIN_WACC_G_SPREAD,
    TERMINAL_DOMINANCE,
    TERMINAL_GROWTH_USUAL_RANGE,
    WACC_HARD_RANGE,
    WACC_USUAL_RANGE,
)
from pqp.valuation.types import Status, finite

VERSION = "dcf-v1"


@dataclass(frozen=True, slots=True)
class DCFAssumptions:
    revenue_growth: tuple[float, ...]  # one per forecast year
    operating_margin: tuple[float, ...]  # one per forecast year
    da_pct_revenue: float
    capex_pct_revenue: float
    nwc_pct_incremental_revenue: float
    wacc: float
    terminal_growth: float
    tax_rate: float | None = None  # None: use the reported tax rate from the view
    label: str = ""
    # optional capex / revenue per forecast year (dcf-input-v1.1 convergence); None: the
    # constant capex_pct_revenue every year (unchanged behaviour)
    capex_path: tuple[float, ...] | None = None


@dataclass(frozen=True, slots=True)
class DCFResult:
    status: Status
    fair_value_per_share: float | None
    enterprise_value: float | None
    equity_value: float | None
    pv_forecast: float | None
    pv_terminal: float | None
    terminal_share: float | None  # PV(terminal) / EV
    revenue_path: tuple[float, ...]
    fcf_path: tuple[float, ...]
    missing: tuple[str, ...]
    reasons: tuple[str, ...]
    flags: tuple[str, ...]
    assumptions: DCFAssumptions
    version: str = VERSION
    calibration: str = CALIBRATION


def _fail(a: DCFAssumptions, status: Status, missing: Sequence[str] = (),
          reasons: Sequence[str] = (), flags: Sequence[str] = ()) -> DCFResult:  # fmt: skip
    return DCFResult(status, None, None, None, None, None, None, (), (), tuple(missing),
                     tuple(reasons), tuple(flags), a)  # fmt: skip


def validate(a: DCFAssumptions) -> tuple[list[str], list[str]]:
    """(invalid reasons, warning flags). Finiteness is checked first: NaN fails every ordinary
    comparison, so range tests alone would let it through."""
    bad: list[str] = []
    flags: list[str] = []
    scalars = {"da_pct_revenue": a.da_pct_revenue, "capex_pct_revenue": a.capex_pct_revenue,
               "nwc_pct_incremental_revenue": a.nwc_pct_incremental_revenue, "wacc": a.wacc,
               "terminal_growth": a.terminal_growth}  # fmt: skip
    if a.tax_rate is not None:
        scalars["tax_rate"] = a.tax_rate
    bad += [f"{k} not a finite number: {v!r}" for k, v in scalars.items() if not finite(v)]
    bad += [f"revenue_growth[{i}] not a finite number: {v!r}"
            for i, v in enumerate(a.revenue_growth) if not finite(v)]  # fmt: skip
    bad += [f"operating_margin[{i}] not a finite number: {v!r}"
            for i, v in enumerate(a.operating_margin) if not finite(v)]  # fmt: skip
    bad += [f"capex_path[{i}] not a finite number: {v!r}"
            for i, v in enumerate(a.capex_path or ()) if not finite(v)]  # fmt: skip
    if bad:
        return bad, flags
    n = len(a.revenue_growth)
    if n == 0 or n > MAX_FORECAST_YEARS:
        bad.append(f"forecast years {n} not in 1..{MAX_FORECAST_YEARS}")
    if len(a.operating_margin) != n:
        bad.append("operating_margin length differs from revenue_growth")
    if a.capex_path is not None:
        if len(a.capex_path) != n:
            bad.append("capex_path length differs from revenue_growth")
        if any(c < 0 for c in a.capex_path):
            bad.append("capex_path negative")
    lo, hi = WACC_HARD_RANGE
    if not lo < a.wacc <= hi:
        bad.append(f"WACC {a.wacc} outside ({lo}, {hi}]")
    if a.terminal_growth <= -1:  # R6-04: (1 + g) <= 0 makes the terminal value <= 0
        bad.append(f"terminal growth {a.terminal_growth} <= -100%")
    if a.terminal_growth >= a.wacc:
        bad.append(f"terminal growth {a.terminal_growth} >= WACC {a.wacc}")
    if a.tax_rate is not None and not 0.0 <= a.tax_rate <= 0.6:
        bad.append(f"tax rate {a.tax_rate} outside [0, 0.6]")
    for name in ("da_pct_revenue", "capex_pct_revenue"):
        if getattr(a, name) < 0:
            bad.append(f"{name} negative")
    if any(g <= -1 for g in a.revenue_growth):
        bad.append("revenue growth <= -100%")
    if any(not -1.0 <= m <= 1.0 for m in a.operating_margin):
        bad.append("operating margin outside [-100%, 100%]")
    if bad:
        return bad, flags
    if not WACC_USUAL_RANGE[0] <= a.wacc <= WACC_USUAL_RANGE[1]:
        flags.append(f"UNUSUAL_WACC:{a.wacc}")
    if not TERMINAL_GROWTH_USUAL_RANGE[0] <= a.terminal_growth <= TERMINAL_GROWTH_USUAL_RANGE[1]:
        flags.append(f"UNUSUAL_TERMINAL_GROWTH:{a.terminal_growth}")
    if a.wacc - a.terminal_growth < MIN_WACC_G_SPREAD:
        flags.append("TERMINAL_SPREAD_THIN")
    if any(abs(g) > EXTREME_GROWTH for g in a.revenue_growth):
        flags.append("EXTREME_GROWTH")
    return bad, flags


def run_dcf(view: PitView, a: DCFAssumptions) -> DCFResult:
    if not view.applicable:
        return _fail(a, Status.NOT_APPLICABLE, reasons=["no company financial statements"])
    bad, flags = validate(a)
    if bad:
        return _fail(a, Status.INVALID_INPUT, reasons=bad)
    base = view.cur("revenue")
    tax = a.tax_rate if a.tax_rate is not None else view.cur("tax_rate")
    shares, debt, cash = view.diluted_shares(), view.cur("total_debt"), view.cur("cash")
    missing = [n for n, v in (("revenue", base), ("tax_rate", tax), ("diluted_shares", shares),
                              ("total_debt", debt), ("cash", cash)) if v is None]  # fmt: skip
    if missing or base is None or tax is None or shares is None or debt is None or cash is None:
        return _fail(a, Status.MISSING, missing=missing, reasons=["required inputs missing"])
    if not all(finite(x) for x in (base, tax, shares, debt, cash)):
        return _fail(a, Status.INVALID_INPUT, reasons=["non-finite base input"])
    if base <= 0:
        return _fail(a, Status.INVALID_INPUT, reasons=["base revenue must be positive"])
    if shares <= 0:
        return _fail(a, Status.INVALID_INPUT, reasons=["diluted shares must be positive"])
    if view.cur("diluted_shares") is None:
        flags.append("BASIC_SHARES_USED")
    if not 0.0 <= tax <= 0.6:
        return _fail(a, Status.INVALID_INPUT, reasons=[f"tax rate {tax} outside [0, 0.6]"])
    rev_prev = base
    revs: list[float] = []
    fcfs: list[float] = []
    pv = 0.0
    for t, (g, m) in enumerate(zip(a.revenue_growth, a.operating_margin, strict=True), start=1):
        rev = rev_prev * (1 + g)
        ebit = rev * m
        nopat = ebit * (1 - tax) if ebit > 0 else ebit
        capex = a.capex_path[t - 1] if a.capex_path is not None else a.capex_pct_revenue
        fcf = (nopat + rev * a.da_pct_revenue - rev * capex
               - (rev - rev_prev) * a.nwc_pct_incremental_revenue)  # fmt: skip
        pv += fcf / (1 + a.wacc) ** t
        revs.append(rev)
        fcfs.append(fcf)
        rev_prev = rev
    if any(f < 0 for f in fcfs):
        flags.append("NEGATIVE_FCF_YEARS:" + ",".join(str(i + 1) for i, f in enumerate(fcfs)
                                                      if f < 0))  # fmt: skip
    n = len(fcfs)
    if not finite(pv) or not all(finite(f) for f in revs + fcfs):
        return _fail(a, Status.INVALID_INPUT, reasons=["forecast overflowed to a non-finite value"],
                     flags=flags)  # fmt: skip
    if fcfs[-1] <= 0:
        return DCFResult(Status.NOT_MEANINGFUL, None, None, None, pv, None, None, tuple(revs),
                         tuple(fcfs), (), ("terminal-year FCF <= 0: Gordon terminal value is "
                         "not meaningful",), tuple(flags), a)  # fmt: skip
    tv = fcfs[-1] * (1 + a.terminal_growth) / (a.wacc - a.terminal_growth)
    if tv <= 0:  # R6-04: defensive - the Status contract: TV <= 0 is NOT_MEANINGFUL
        return DCFResult(Status.NOT_MEANINGFUL, None, None, None, pv, None, None, tuple(revs),
                         tuple(fcfs), (), ("terminal value <= 0: not meaningful",),
                         tuple(flags), a)  # fmt: skip
    pv_tv = tv / (1 + a.wacc) ** n
    ev = pv + pv_tv
    equity_check = ev - (debt - cash)
    if not all(finite(x) for x in (tv, pv_tv, ev, equity_check, equity_check / shares)):
        return _fail(a, Status.INVALID_INPUT, reasons=["valuation result not finite"],
                     flags=flags)  # fmt: skip
    share = pv_tv / ev if ev > 0 else None
    if share is not None and share > TERMINAL_DOMINANCE:
        flags.append(f"TERMINAL_DOMINATED:{share:.2f}")
    equity = ev - (debt - cash)
    if debt - cash < 0:
        flags.append("NET_CASH")
    if equity <= 0:
        return DCFResult(Status.NOT_MEANINGFUL, None, ev, equity, pv, pv_tv, share, tuple(revs),
                         tuple(fcfs), (), ("equity value <= 0 after net debt",), tuple(flags),
                         a)  # fmt: skip
    return DCFResult(Status.OK, equity / shares, ev, equity, pv, pv_tv, share, tuple(revs),
                     tuple(fcfs), (), (), tuple(flags), a)  # fmt: skip


@dataclass(frozen=True, slots=True)
class Sensitivity:
    waccs: tuple[float, ...]
    terminal_growths: tuple[float, ...]
    values: tuple[tuple[float | None, ...], ...]  # [wacc][g] fair value per share
    statuses: tuple[tuple[Status, ...], ...]


def sensitivity(view: PitView, a: DCFAssumptions, waccs: Sequence[float],
                terminal_growths: Sequence[float]) -> Sensitivity:  # fmt: skip
    """WACC x terminal-growth grid; invalid combinations (g >= WACC) stay None / INVALID_INPUT."""
    values: list[tuple[float | None, ...]] = []
    statuses: list[tuple[Status, ...]] = []
    for w in waccs:
        row = [run_dcf(view, replace(a, wacc=w, terminal_growth=g)) for g in terminal_growths]
        values.append(tuple(r.fair_value_per_share for r in row))
        statuses.append(tuple(r.status for r in row))
    return Sensitivity(tuple(waccs), tuple(terminal_growths), tuple(values), tuple(statuses))
