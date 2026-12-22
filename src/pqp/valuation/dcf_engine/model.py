"""DCF engine inputs, statuses, PIT metadata and validation (`dcf-engine-v1.1`).

Units and signs (all money amounts in `Provenance.units`, e.g. "USD millions"; rates as decimals,
0.08 = 8%):

* revenue, cash, debt >= 0 levels at the base date (the last reported fiscal year);
* net working capital (NWC) is a signed level; an INCREASE in NWC is an investment (cash outflow);
* CapEx and D&A are positive amounts expressed as % of revenue; CapEx is an outflow;
* other_adjustments are SIGNED amounts added to equity in the EV -> equity bridge
  (+ non-operating assets, - minority interest / preferred / other claims);
* dilution rates are annual increases of the share count from shares issued WITHOUT cash
  consideration (0.02 = +2% shares per year), >= 0; buybacks are not modelled (a buyback at a fair
  price is a value-neutral distribution, and no buyback price is an input) - negative rates are
  INVALID. Value per share is allocated by date (see valuation.py, P1-01);
* dates: `financials_period_end` must be a plain `datetime.date` (a `datetime` is rejected, P2-02);
  timestamps must be timezone-aware datetimes; dates are compared on the UTC calendar date of a
  timestamp (`ts.astimezone(UTC).date()`).

Nothing is defaulted silently: a value that is None is MISSING, a value outside its documented
range or not finite is INVALID - both are reported as validation errors, never replaced.
Ranges below are UNVALIDATED sanity priors (no back-test), not estimates.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from math import isfinite

MODEL_VERSION = "dcf-engine-v1.1"  # v1.1: per-share basis by date, unique labels
CALIBRATION = "UNVALIDATED"
DETAILED_YEARS = 5  # years 1-5: explicit drivers
FORECAST_YEARS = 10  # years 6-10: linear convergence to the steady state
NO_ADVICE = (
    "DCF output is a model estimate for research only - not a buy or sell recommendation. "
    "Margin of safety is not a trading signal. Nothing here places, cancels or changes orders."
)

# ---- sanity ranges (UNVALIDATED priors; inclusive unless stated) ----
GROWTH_RANGE = (-0.9, 2.0)
MARGIN_RANGE = (-1.0, 1.0)
TAX_RANGE = (0.0, 0.6)
PCT_REVENUE_RANGE = (0.0, 1.0)  # D&A, CapEx
NWC_PCT_RANGE = (-1.0, 1.0)
RISK_FREE_RANGE = (-0.05, 0.25)
BETA_RANGE = (-1.0, 5.0)
ERP_RANGE = (0.0, 0.25)
COST_OF_DEBT_RANGE = (0.0, 0.5)
WACC_RANGE = (0.0, 0.5)  # exclusive low
WACC_USUAL_RANGE = (0.05, 0.15)  # outside: flagged UNUSUAL_WACC
TERMINAL_GROWTH_RANGE = (-0.05, 0.10)
MIN_WACC_G_SPREAD = 0.01  # wacc - g below this: flagged THIN_TERMINAL_SPREAD
EXIT_MULTIPLE_RANGE = (0.0, 100.0)  # exclusive low
DILUTION_RANGE = (0.0, 0.5)  # 0 inclusive (no buybacks), 0.5 exclusive
TERMINAL_DOMINANCE = 0.75  # PV(terminal) / EV above this: flagged TERMINAL_DOMINATED


class CalcStatus(StrEnum):
    OK = "OK"
    PARTIAL = "PARTIAL"  # one terminal-value method usable, the other not (reason given)
    MISSING = "MISSING"  # a required explicit input was not supplied
    NOT_MEANINGFUL = "NOT_MEANINGFUL"  # computed, but unusable (e.g. equity <= 0)
    INVALID_INPUT = "INVALID_INPUT"  # invalid / non-finite input or a non-representable result


STATUS_ORDER = (CalcStatus.OK, CalcStatus.PARTIAL, CalcStatus.MISSING,
                CalcStatus.NOT_MEANINGFUL, CalcStatus.INVALID_INPUT)  # fmt: skip


def worst(statuses: Sequence[CalcStatus]) -> CalcStatus:
    return max(statuses, key=STATUS_ORDER.index) if statuses else CalcStatus.MISSING


class ScenarioName(StrEnum):
    BULL = "BULL"
    BASE = "BASE"
    BEAR = "BEAR"
    EXTREME_BEAR = "EXTREME_BEAR"


class SBCPolicy(StrEnum):
    """How stock-based compensation enters the model - exactly once, never twice."""

    # operating margin is AFTER the SBC expense (SBC treated as a cash-like cost in FCFF); the
    # dilution path must then cover only NON-SBC dilution (converts, M&A ...)
    EXPENSED_IN_EBIT = "EXPENSED_IN_EBIT"
    # operating margin EXCLUDES SBC (added back); its cost enters only through the forecast share
    # count growth (dilution path = SBC issuance net of buybacks)
    DILUTION_IN_SHARE_COUNT = "DILUTION_IN_SHARE_COUNT"


SBC_DISCLOSURE = {
    SBCPolicy.EXPENSED_IN_EBIT: "SBC is expensed in EBIT (operating margins are after SBC) and "
    "reduces FCFF; the share-count path covers non-SBC dilution only, so SBC is not counted twice",
    SBCPolicy.DILUTION_IN_SHARE_COUNT: "operating margins exclude SBC; its cost enters only "
    "through the forecast share count (each year's cash flow is shared with the shares then "
    "outstanding), so SBC is not counted twice",
}


class DataQuality(StrEnum):
    VALID = "VALID"
    SUSPECT = "SUSPECT"
    UNCHECKED = "UNCHECKED"
    INVALID = "INVALID"


def finite(x: object) -> bool:
    if not isinstance(x, (int, float)) or isinstance(x, bool):
        return False
    try:  # R6-05: an int beyond the float range is not a representable finite number
        return isfinite(float(x))
    except OverflowError:
        return False


class Errors:
    """Collects validation errors as 'field: problem' strings (never raises on bad data)."""

    def __init__(self) -> None:
        self.items: list[str] = []

    def num(self, name: str, x: object, lo: float | None = None, hi: float | None = None,
            lo_open: bool = False, hi_open: bool = False) -> bool:  # fmt: skip
        if x is None:
            self.items.append(f"{name}: MISSING")
            return False
        if not finite(x):
            self.items.append(f"{name}: not a finite number ({x!r})")
            return False
        v = float(x)  # type: ignore[arg-type]
        if lo is not None and (v < lo or (lo_open and v == lo)):
            self.items.append(f"{name}: {v!r} below {'(' if lo_open else '['}{lo}")
            return False
        if hi is not None and (v > hi or (hi_open and v == hi)):
            self.items.append(f"{name}: {v!r} above {hi}{')' if hi_open else ']'}")
            return False
        return True

    def add(self, msg: str) -> None:
        self.items.append(msg)


# ---- inputs ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Provenance:
    """Point-in-time and lineage metadata (reserved for a future PIT data resolver)."""

    valuation_as_of: datetime  # decision time of the valuation (timezone-aware)
    financials_period_end: date  # effective date of the base financials (fiscal period end)
    financials_published_at: datetime | None  # when they became public (None: unproven)
    assumptions_as_of: datetime  # when the scenario assumptions were set (timezone-aware)
    source: str
    data_quality: DataQuality
    currency: str
    units: str  # e.g. "USD millions"
    shares_basis: str  # e.g. "diluted shares, millions"
    lineage: tuple[str, ...] = ()  # identifiers of every input record (statements, filings ...)


@dataclass(frozen=True, slots=True)
class BaseFinancials:
    revenue: float  # last fiscal year, > 0
    net_working_capital: float  # level at the base date (signed)
    cash: float  # >= 0
    debt: float  # >= 0, all interest-bearing debt
    shares_outstanding: float  # current diluted shares, > 0
    other_adjustments: tuple[tuple[str, float], ...] = ()  # signed, added to equity


@dataclass(frozen=True, slots=True)
class YearDrivers:
    revenue_growth: float
    operating_margin: float  # EBIT / revenue (see SBCPolicy)
    tax_rate: float  # applied to positive EBIT only (no credit for operating losses)
    da_pct_revenue: float
    capex_pct_revenue: float
    nwc_pct_revenue: float  # NWC level as % of the same year's revenue


@dataclass(frozen=True, slots=True)
class SteadyState:
    """Year-10 targets; years 6-10 move linearly from the year-5 drivers to these values.
    Revenue growth converges to the scenario's terminal growth rate."""

    operating_margin: float
    tax_rate: float
    da_pct_revenue: float
    capex_pct_revenue: float
    nwc_pct_revenue: float


@dataclass(frozen=True, slots=True)
class WACCInputs:
    risk_free_rate: float
    beta: float
    equity_risk_premium: float
    pre_tax_cost_of_debt: float
    tax_rate: float  # marginal tax rate for the debt tax shield
    debt_value: float  # market value of debt, >= 0
    equity_value: float  # market value of equity, > 0


@dataclass(frozen=True, slots=True)
class ScenarioAssumptions:
    name: ScenarioName
    years: tuple[YearDrivers, ...]  # exactly DETAILED_YEARS entries
    steady: SteadyState
    wacc: WACCInputs
    terminal_growth: float
    exit_multiple: float | None  # EV / EBITDA at the end of year 10 (None: method not run)
    annual_dilution: tuple[float, ...]  # exactly FORECAST_YEARS entries
    sbc_policy: SBCPolicy
    rationale: str = ""


@dataclass(frozen=True, slots=True)
class SensitivitySpec:
    scenario: ScenarioName = ScenarioName.BASE
    wacc_values: tuple[float, ...] = ()
    terminal_growth_values: tuple[float, ...] = ()
    exit_multiple_values: tuple[float, ...] = ()
    revenue_growth_shifts: tuple[float, ...] = ()  # added to years 1-5 growth
    operating_margin_shifts: tuple[float, ...] = ()  # added to years 1-5 and steady margins


MAX_AXIS = 25  # sensitivity axis length cap


@dataclass(frozen=True, slots=True)
class DCFInput:
    provenance: Provenance
    base: BaseFinancials
    scenarios: tuple[ScenarioAssumptions, ...]  # BULL, BASE, BEAR, EXTREME_BEAR (each once)
    market_price: float | None = None  # per share, same currency; None: no margin of safety
    sensitivity: SensitivitySpec | None = None


# ---- validation -----------------------------------------------------------------------------


def _aware(e: Errors, name: str, ts: object) -> bool:
    if not isinstance(ts, datetime):
        e.add(f"{name}: MISSING" if ts is None else f"{name}: not a datetime")
        return False
    if ts.utcoffset() is None:
        e.add(f"{name}: must be timezone-aware")
        return False
    return True


def lineage_valid(lineage: object) -> bool:
    """A lineage is a tuple of non-empty strings (DCF-05)."""
    return isinstance(lineage, tuple) and all(isinstance(x, str) and x.strip() for x in lineage)


def utc_date(ts: datetime) -> date:
    """Calendar date of an aware timestamp in UTC (the single date-conversion policy)."""
    return ts.astimezone(UTC).date()


def validate_provenance(p: Provenance) -> tuple[list[str], str, list[str]]:
    """(errors, data_status, flags). data_status: PIT_COMPLETE / PIT_UNPROVEN / PIT_VIOLATION /
    DATA_INVALID. Data published or assumptions set after the valuation time are future data."""
    e, flags = Errors(), []
    ok_v = _aware(e, "provenance.valuation_as_of", p.valuation_as_of)
    ok_a = _aware(e, "provenance.assumptions_as_of", p.assumptions_as_of)
    pit_violation = False
    period_end = p.financials_period_end
    # type contract (P2-02): a plain date. datetime is a subclass of date, so it is excluded
    # explicitly - a date vs datetime comparison would raise TypeError
    ok_d = isinstance(period_end, date) and not isinstance(period_end, datetime)
    if period_end is None:
        e.add("provenance.financials_period_end: MISSING")
    elif not ok_d:
        e.add("provenance.financials_period_end: must be a datetime.date, not "
              f"{type(period_end).__name__} (a timestamp is not silently truncated)")  # fmt: skip
    elif ok_v and period_end > utc_date(p.valuation_as_of):
        e.add("provenance.financials_period_end: after the valuation date (future data)")
        pit_violation = True
    unproven = p.financials_published_at is None
    if not unproven and _aware(e, "provenance.financials_published_at",
                               p.financials_published_at) and ok_v:  # fmt: skip
        pub = p.financials_published_at
        assert pub is not None
        if pub > p.valuation_as_of:
            e.add("provenance.financials_published_at: after valuation_as_of (future data)")
            pit_violation = True
        if ok_d and utc_date(pub) < period_end:
            e.add("provenance.financials_published_at: before the period end")
    if ok_v and ok_a and p.assumptions_as_of > p.valuation_as_of:
        e.add("provenance.assumptions_as_of: after valuation_as_of (future information)")
        pit_violation = True
    for k in ("source", "currency", "units", "shares_basis"):
        if not isinstance(getattr(p, k), str) or not getattr(p, k).strip():
            e.add(f"provenance.{k}: MISSING")
    try:
        quality = DataQuality(p.data_quality)
    except ValueError:
        e.add(f"provenance.data_quality: unknown {p.data_quality!r}")
        quality = DataQuality.INVALID
    if quality is DataQuality.INVALID:
        e.add("provenance.data_quality: INVALID data cannot be valued")
    elif quality is not DataQuality.VALID:
        flags.append(f"DATA_QUALITY_{quality.value}")
    if not lineage_valid(
        p.lineage
    ):  # DCF-05: a non-tuple lineage used to raise TypeError in the report
        e.add("provenance.lineage: must be a tuple of non-empty strings")
    elif not p.lineage:
        flags.append("LINEAGE_EMPTY")
    if unproven:
        flags.append("PIT_UNPROVEN: financials_published_at missing")
    status = ("PIT_VIOLATION" if pit_violation else "DATA_INVALID" if e.items
              else "PIT_UNPROVEN" if unproven else "PIT_COMPLETE")  # fmt: skip
    return e.items, status, flags


def validate_base(b: BaseFinancials) -> list[str]:
    e = Errors()
    e.num("base.revenue", b.revenue, 0.0, lo_open=True)
    e.num("base.net_working_capital", b.net_working_capital)
    e.num("base.cash", b.cash, 0.0)
    e.num("base.debt", b.debt, 0.0)
    e.num("base.shares_outstanding", b.shares_outstanding, 0.0, lo_open=True)
    seen: dict[str, str] = {}
    adjustments = b.other_adjustments if isinstance(b.other_adjustments, tuple) else None
    if adjustments is None:
        e.add("base.other_adjustments: must be a tuple of (label, signed amount)")
    for i, adj in enumerate(adjustments or ()):
        if not (isinstance(adj, tuple) and len(adj) == 2 and isinstance(adj[0], str)
                and adj[0].strip()):  # fmt: skip
            e.add(f"base.other_adjustments[{i}]: must be (non-empty label, signed amount)")
            continue
        e.num(f"base.other_adjustments[{adj[0]}]", adj[1])
        # P1-02: labels must be unique (case / surrounding blanks ignored) - a repeated label
        # would otherwise be one bridge line silently replacing another
        key = adj[0].strip().casefold()
        if key in seen:
            e.add(f"base.other_adjustments[{i}]: duplicate label {adj[0]!r} (same as "
                  f"{seen[key]!r}); combine them into one line or use distinct labels")  # fmt: skip
        else:
            seen[key] = adj[0]
    return e.items


def _drivers(e: Errors, prefix: str, d: YearDrivers | SteadyState, growth: bool) -> None:
    if growth:
        e.num(f"{prefix}.revenue_growth", getattr(d, "revenue_growth", None), *GROWTH_RANGE)
    e.num(f"{prefix}.operating_margin", d.operating_margin, *MARGIN_RANGE)
    e.num(f"{prefix}.tax_rate", d.tax_rate, *TAX_RANGE)
    e.num(f"{prefix}.da_pct_revenue", d.da_pct_revenue, *PCT_REVENUE_RANGE)
    e.num(f"{prefix}.capex_pct_revenue", d.capex_pct_revenue, *PCT_REVENUE_RANGE)
    e.num(f"{prefix}.nwc_pct_revenue", d.nwc_pct_revenue, *NWC_PCT_RANGE)


def validate_wacc_inputs(e: Errors, prefix: str, w: WACCInputs) -> None:
    e.num(f"{prefix}.risk_free_rate", w.risk_free_rate, *RISK_FREE_RANGE)
    e.num(f"{prefix}.beta", w.beta, *BETA_RANGE)
    e.num(f"{prefix}.equity_risk_premium", w.equity_risk_premium, *ERP_RANGE)
    e.num(f"{prefix}.pre_tax_cost_of_debt", w.pre_tax_cost_of_debt, *COST_OF_DEBT_RANGE)
    e.num(f"{prefix}.tax_rate", w.tax_rate, *TAX_RANGE)
    e.num(f"{prefix}.debt_value", w.debt_value, 0.0)
    e.num(f"{prefix}.equity_value", w.equity_value, 0.0, lo_open=True)


def validate_scenario(s: ScenarioAssumptions) -> list[str]:
    e = Errors()
    try:
        name = ScenarioName(s.name).value
    except ValueError:
        e.add(f"scenario.name: unknown {s.name!r}")
        name = str(s.name)
    p = f"scenario[{name}]"
    if not isinstance(s.years, tuple) or len(s.years) != DETAILED_YEARS:
        e.add(f"{p}.years: exactly {DETAILED_YEARS} explicit years required")
    else:
        for i, y in enumerate(s.years, start=1):
            if not isinstance(y, YearDrivers):  # R6-09: a malformed year is an input error
                e.add(f"{p}.year{i}: must be YearDrivers, got {type(y).__name__}")
                continue
            _drivers(e, f"{p}.year{i}", y, True)
    if not isinstance(s.steady, SteadyState):
        e.add(f"{p}.steady: MISSING")
    else:
        _drivers(e, f"{p}.steady", s.steady, False)
    if not isinstance(s.wacc, WACCInputs):
        e.add(f"{p}.wacc: MISSING")
    else:
        validate_wacc_inputs(e, f"{p}.wacc", s.wacc)
    e.num(f"{p}.terminal_growth", s.terminal_growth, *TERMINAL_GROWTH_RANGE)
    if s.exit_multiple is not None:
        e.num(f"{p}.exit_multiple", s.exit_multiple, *EXIT_MULTIPLE_RANGE, lo_open=True)
    if not isinstance(s.annual_dilution, tuple) or len(s.annual_dilution) != FORECAST_YEARS:
        e.add(f"{p}.annual_dilution: exactly {FORECAST_YEARS} annual rates required "
              "(use 0.0 explicitly for no dilution)")  # fmt: skip
    else:
        for i, d in enumerate(s.annual_dilution, start=1):
            e.num(f"{p}.annual_dilution[{i}]", d, *DILUTION_RANGE, hi_open=True)
    try:
        SBCPolicy(s.sbc_policy)
    except ValueError:
        e.add(f"{p}.sbc_policy: must be one of {[x.value for x in SBCPolicy]}")
    return e.items


def validate_price(price: object) -> list[str]:
    if price is None:
        return []
    e = Errors()
    e.num("market_price", price, 0.0, lo_open=True)
    return e.items
