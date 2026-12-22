"""Discounting, terminal values, EV -> equity -> per share, one scenario (`dcf-engine-v1.1`).

Valuation date = end of year 0; end-of-year discounting, DF_t = 1 / (1 + WACC)^t, constant WACC.

    PV(FCFF)          = sum_{t=1..10} FCFF_t * DF_t
    Gordon growth     TV_10 = FCFF_11 / (WACC - g)          requires WACC > g and FCFF_11 > 0
    Exit multiple     TV_10 = EBITDA_10 * (EV / EBITDA)     requires EBITDA_10 > 0 and an
                                                             explicit multiple
    Enterprise value  EV = PV(FCFF) + TV_10 * DF_10         (computed SEPARATELY per method; the
                                                             two methods are never averaged)
    Equity value      Equity_0 = EV + cash - debt + sum(other_adjustments)   (valuation date)
    Value per share   (valuation date, per share outstanding at the valuation date, P1-01)
                      V_0 = (cash - debt + sum(adjustments)) / N_0
                            + sum_{t=1..10} FCFF_t * DF_t / N_t + TV_10 * DF_10 / N_10
                      every amount is divided by the shares outstanding WHEN it arises (N_t =
                      N_{t-1} * (1 + dilution_t), new shares issued without cash consideration),
                      then discounted to the valuation date - numerator and denominator always
                      refer to the same date. No dilution: V_0 = Equity_0 / N_0.
                      Reported alongside: Equity_0 / N_0 (no dilution) and the dilution cost.
    Margin of safety  = V_0 / market price - 1   (both per valuation-date share at the valuation
                      date; > 0: value above the price, < 0: below; NOT a trading signal)

Statuses: OK; NOT_MEANINGFUL (terminal FCFF / EBITDA <= 0, equity <= 0 - reported, no per-share
value); MISSING (exit multiple not supplied); INVALID_INPUT (validation error, WACC <= g, or any
non-finite intermediate / result). No value is ever clipped, zero-filled or replaced.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType

from pqp.valuation.dcf_engine.forecast import ForecastOverflow, YearForecast, forecast
from pqp.valuation.dcf_engine.model import (
    FORECAST_YEARS,
    MIN_WACC_G_SPREAD,
    SBC_DISCLOSURE,
    TERMINAL_DOMINANCE,
    WACC_RANGE,
    BaseFinancials,
    CalcStatus,
    Errors,
    SBCPolicy,
    ScenarioAssumptions,
    finite,
    validate_base,
    validate_price,
    validate_scenario,
)
from pqp.valuation.dcf_engine.wacc import WACCError, WACCResult, compute_wacc

GORDON = "GORDON_GROWTH"
EXIT = "EXIT_MULTIPLE"


@dataclass(frozen=True, slots=True)
class TerminalValue:
    method: str
    status: CalcStatus
    year: int  # the terminal value is a value AT THE END of this year
    value: float | None
    present_value: float | None
    driver: float | None  # FCFF_11 (Gordon) or EBITDA_10 (exit multiple)
    parameter: float | None  # terminal growth (Gordon) or EV/EBITDA multiple (exit)
    reason: str = ""


@dataclass(frozen=True, slots=True)
class MethodValuation:
    method: str
    status: CalcStatus
    terminal: TerminalValue
    pv_forecast_fcff: float | None
    enterprise_value: float | None
    equity_value: float | None
    intrinsic_value_per_share: float | None  # V_0: valuation date, dilution allocated by date
    value_per_share_no_dilution: float | None  # Equity_0 / N_0 (reference, ignores dilution)
    dilution_cost_per_share: float | None  # Equity_0 / N_0 - V_0
    terminal_share_of_ev: float | None  # PV(terminal) / EV
    margin_of_safety: float | None  # V_0 / price - 1
    reason: str = ""


@dataclass(frozen=True, slots=True)
class ScenarioValuation:
    name: str
    status: CalcStatus
    wacc: WACCResult | None
    wacc_used: float | None
    terminal_growth: float | None
    forecast: tuple[YearForecast, ...]
    terminal_year: YearForecast | None
    discount_factors: tuple[float, ...]
    gordon: MethodValuation | None
    exit_multiple: MethodValuation | None
    shares_current: float | None  # N_0, valuation date
    shares_diluted: float | None  # N_10, forecast year-10 share count (information)
    equity_bridge: Mapping[str, float]  # labels are unique (duplicates rejected, P1-02)
    sbc_policy: str
    sbc_disclosure: str
    errors: tuple[str, ...]
    flags: tuple[str, ...]
    per_share_basis: str = ""


def sbc_flags(policy: SBCPolicy, dilution: tuple[float, ...]) -> list[str]:
    """The inputs carry no SBC amount, so whether `annual_dilution` excludes (EXPENSED_IN_EBIT)
    or is (DILUTION_IN_SHARE_COUNT) the SBC issuance cannot be verified by the engine. The two
    combinations that risk counting SBC twice / not at all are flagged, never silently passed
    (values unchanged; review 2026-12-04)."""
    if policy is SBCPolicy.EXPENSED_IN_EBIT and any(d > 0 for d in dilution):
        return [
            "SBC_DOUBLE_COUNT_UNVERIFIED: EXPENSED_IN_EBIT with annual_dilution > 0 - the "
            "dilution path must be NON-SBC dilution only (not machine-verifiable)"
        ]
    if policy is SBCPolicy.DILUTION_IN_SHARE_COUNT and not any(d > 0 for d in dilution):
        return [
            "SBC_NOT_MODELLED: DILUTION_IN_SHARE_COUNT with zero dilution - margins exclude "
            "SBC and no share issuance is modelled, so SBC has no cost in this valuation"
        ]
    return []


class _NotFinite(ArithmeticError):
    pass


def _chk(label: str, x: float) -> float:
    if not finite(x):
        raise _NotFinite(f"{label} not finite ({x!r})")
    return x


def invalid_scenario(s: ScenarioAssumptions, errors: list[str], wacc: WACCResult | None = None,
             w: float | None = None) -> ScenarioValuation:  # fmt: skip
    policy = str(getattr(s, "sbc_policy", ""))
    try:
        disclosure = SBC_DISCLOSURE[SBCPolicy(policy)]
    except ValueError:
        disclosure = ""
    return ScenarioValuation(str(getattr(s, "name", "?")), CalcStatus.INVALID_INPUT, wacc, w,
                             None, (), None, (), None, None, None, None, MappingProxyType({}),
                             policy, disclosure, tuple(errors), ())  # fmt: skip


PER_SHARE_BASIS = (
    "valuation date (end of year 0), per share outstanding at the valuation date: cash, debt and "
    "adjustments / N_0; each year's FCFF / N_t; the year-10 terminal value / N_10; all discounted "
    "to the valuation date (shares added by dilution share only in cash flows after their issue)"
)


def _method(method: str, tv: TerminalValue, pv_fcff: float, pv_fcff_per_share: float,
            df10: float, bridge_total: float, shares_now: float, shares_10: float,
            price: float | None) -> MethodValuation:  # fmt: skip
    """pv_fcff_per_share = sum FCFF_t * DF_t / N_t (computed by the caller, see module doc)."""
    if tv.status is not CalcStatus.OK or tv.value is None:
        return MethodValuation(method, tv.status, tv, pv_fcff, None, None, None, None, None, None,
                               None, tv.reason)  # fmt: skip
    pv_tv = _chk(f"{method} PV(terminal)", tv.value * df10)
    tv = replace(tv, present_value=pv_tv)
    ev = _chk(f"{method} enterprise value", pv_fcff + pv_tv)
    equity = _chk(f"{method} equity value", ev + bridge_total)
    share = _chk(f"{method} PV(terminal) / EV", pv_tv / ev) if ev > 0 else None
    if equity <= 0:
        return MethodValuation(method, CalcStatus.NOT_MEANINGFUL, tv, pv_fcff, ev, equity, None,
                               None, None, share, None,
                               "equity value <= 0: no per-share value")  # fmt: skip
    bridge_ps = _chk(f"{method} bridge per valuation-date share", bridge_total / shares_now)
    tv_ps = _chk(f"{method} PV(terminal) per year-10 share", pv_tv / shares_10)
    v0 = _chk(f"{method} value per share", bridge_ps + pv_fcff_per_share + tv_ps)
    no_dil = _chk(f"{method} value per share without dilution", equity / shares_now)
    if v0 <= 0:
        return MethodValuation(method, CalcStatus.NOT_MEANINGFUL, tv, pv_fcff, ev, equity, None,
                               no_dil, None, share, None,
                               "dilution-allocated value per share <= 0")  # fmt: skip
    cost = _chk(f"{method} dilution cost per share", no_dil - v0)
    mos = None if price is None else _chk(f"{method} margin of safety", v0 / price - 1)
    return MethodValuation(method, CalcStatus.OK, tv, pv_fcff, ev, equity, v0, no_dil, cost,
                           share, mos)  # fmt: skip


def value_scenario(base: BaseFinancials, s: ScenarioAssumptions, price: float | None = None,
                   *, wacc_override: float | None = None) -> ScenarioValuation:  # fmt: skip
    """One scenario, both terminal-value methods. `wacc_override` (sensitivity analysis only)
    replaces the CAPM WACC with an explicit value, which is validated the same way."""
    # base financials are validated here too, so a direct call can never value a bridge whose
    # labels repeat (P1-02) or whose amounts are invalid
    errors = validate_base(base) + validate_scenario(s) + validate_price(price)
    if errors:
        return invalid_scenario(s, errors)
    wres: WACCResult | None = None
    flags: list[str] = []
    if wacc_override is None:
        try:
            wres = compute_wacc(s.wacc, f"scenario[{s.name}].wacc")
        except WACCError as exc:
            return invalid_scenario(s, [str(exc)])
        w = wres.wacc
        flags += wres.flags
    else:
        e = Errors()
        if not e.num("wacc_override", wacc_override, *WACC_RANGE, lo_open=True):
            return invalid_scenario(s, e.items)
        w = wacc_override
    g = s.terminal_growth
    if not w > g:
        return invalid_scenario(s, [f"scenario[{s.name}]: WACC {w!r} must be greater than terminal "
                            f"growth {g!r}"], wres, w)  # fmt: skip
    if w - g < MIN_WACC_G_SPREAD:
        flags.append(f"THIN_TERMINAL_SPREAD:{w - g:.4f}")
    try:
        years, y11 = forecast(base, s)
        dfs = tuple(_chk(f"discount factor {t}", 1 / (1 + w) ** t)
                    for t in range(1, FORECAST_YEARS + 1))  # fmt: skip
        pv_fcff = pv_fcff_ps = 0.0
        for y, df in zip(years, dfs, strict=True):
            pv_t = _chk(f"year {y.year} PV(FCFF)", y.fcff * df)
            pv_fcff = _chk("PV(FCFF)", pv_fcff + pv_t)
            pv_fcff_ps = _chk("PV(FCFF) per share", pv_fcff_ps + _chk(
                f"year {y.year} PV(FCFF) per year-{y.year} share", pv_t / y.shares))  # fmt: skip
        # every item is summed from the input tuple itself (never from a dict that could drop a
        # repeated label); labels are validated unique, so the mapping is a faithful record
        items = [("cash", base.cash), ("debt", -base.debt)]
        items += [(f"adjustment:{k}", v) for k, v in base.other_adjustments]
        bridge_total = 0.0
        for _, v in items:
            bridge_total = _chk("equity bridge", bridge_total + v)
        bridge = dict(items)  # labels unique: validate_base (above) rejects duplicates
        y10 = years[-1]
        if y11.fcff <= 0:
            g_tv = TerminalValue(GORDON, CalcStatus.NOT_MEANINGFUL, FORECAST_YEARS, None, None,
                                 y11.fcff, g, "terminal-year FCFF <= 0: Gordon value not "
                                 "meaningful")  # fmt: skip
        else:
            g_tv = TerminalValue(GORDON, CalcStatus.OK, FORECAST_YEARS,
                                 _chk("Gordon terminal value", y11.fcff / (w - g)), None,
                                 y11.fcff, g)  # fmt: skip
        if s.exit_multiple is None:
            x_tv = TerminalValue(EXIT, CalcStatus.MISSING, FORECAST_YEARS, None, None,
                                 y10.ebitda, None,
                                 "exit multiple not supplied (no default)")  # fmt: skip
        elif y10.ebitda <= 0:
            x_tv = TerminalValue(EXIT, CalcStatus.NOT_MEANINGFUL, FORECAST_YEARS, None, None,
                                 y10.ebitda, s.exit_multiple,
                                 "year-10 EBITDA <= 0: exit multiple not meaningful")  # fmt: skip
        else:
            x_tv = TerminalValue(EXIT, CalcStatus.OK, FORECAST_YEARS,
                                 _chk("exit-multiple terminal value",
                                      y10.ebitda * s.exit_multiple), None, y10.ebitda,
                                 s.exit_multiple)  # fmt: skip
        args = (pv_fcff, pv_fcff_ps, dfs[-1], bridge_total, base.shares_outstanding, y10.shares,
                price)  # fmt: skip
        gordon, exit_ = _method(GORDON, g_tv, *args), _method(EXIT, x_tv, *args)
    except (ForecastOverflow, _NotFinite, OverflowError, ZeroDivisionError) as exc:
        return invalid_scenario(s, [f"scenario[{s.name}]: {exc}"], wres, w)
    statuses = {gordon.status, exit_.status}
    if statuses == {CalcStatus.OK}:
        status = CalcStatus.OK
    elif CalcStatus.OK in statuses:
        status = CalcStatus.PARTIAL
    else:
        status = (CalcStatus.NOT_MEANINGFUL if CalcStatus.NOT_MEANINGFUL in statuses
                  else CalcStatus.MISSING)  # fmt: skip
    for m in (gordon, exit_):
        if m.terminal_share_of_ev is not None and m.terminal_share_of_ev > TERMINAL_DOMINANCE:
            flags.append(f"TERMINAL_DOMINATED:{m.method}:{m.terminal_share_of_ev:.2f}")
    policy = SBCPolicy(s.sbc_policy)
    flags += sbc_flags(policy, s.annual_dilution)
    return ScenarioValuation(s.name, status, wres, w, g, years, y11, dfs, gordon, exit_,
                             base.shares_outstanding, years[-1].shares, MappingProxyType(bridge),
                             policy.value, SBC_DISCLOSURE[policy], (), tuple(flags),
                             PER_SHARE_BASIS)  # fmt: skip
