"""10-year FCFF forecast (`dcf-engine-v1`).

Drivers: years 1-5 are the scenario's explicit YearDrivers; years 6-10 move LINEARLY from the
year-5 value to the steady state, reaching it in year 10 (x_t = x_5 + (x_ss - x_5) * (t - 5) / 5);
revenue growth converges to the terminal growth rate. Year 11 (for the Gordon terminal value)
applies the steady state with growth = terminal growth.

Per year t (revenue_0 / NWC_0 from the base financials):

    revenue_t = revenue_{t-1} * (1 + g_t)
    EBIT_t    = revenue_t * operating_margin_t
    taxes_t   = max(EBIT_t, 0) * tax_rate_t        (no tax credit on operating losses: NOLs not
                                                    modelled; for EBIT > 0 this is EBIT x (1 - t))
    D&A_t     = revenue_t * da_pct_t ;  CapEx_t = revenue_t * capex_pct_t   (both positive)
    NWC_t     = revenue_t * nwc_pct_t ; dNWC_t = NWC_t - NWC_{t-1}          (increase = outflow)
    FCFF_t    = EBIT_t - taxes_t + D&A_t - CapEx_t - dNWC_t
    EBITDA_t  = EBIT_t + D&A_t
    shares_t  = shares_{t-1} * (1 + dilution_t)

Every intermediate value is checked; a value that is not finite raises ForecastOverflow.
"""

from __future__ import annotations

from dataclasses import dataclass

from pqp.valuation.dcf_engine.model import (
    DETAILED_YEARS,
    FORECAST_YEARS,
    BaseFinancials,
    ScenarioAssumptions,
    YearDrivers,
    finite,
)


class ForecastOverflow(ArithmeticError):
    pass


@dataclass(frozen=True, slots=True)
class YearForecast:
    year: int
    revenue_growth: float
    revenue: float
    operating_margin: float
    ebit: float
    tax_rate: float
    taxes: float
    nopat: float
    da: float
    capex: float
    nwc: float
    delta_nwc: float
    fcff: float
    ebitda: float
    shares: float  # forecast diluted share count at year end
    explicit: bool  # True: years 1-5 explicit drivers; False: convergence / steady state


def _chk(label: str, x: float) -> float:
    if not finite(x):
        raise ForecastOverflow(f"{label} not finite ({x!r})")
    return x


def drivers_for_year(s: ScenarioAssumptions, t: int) -> YearDrivers:
    """Explicit drivers for t <= 5; linear convergence to the steady state for 6..10; the steady
    state itself (growth = terminal growth) for t > 10."""
    if 1 <= t <= DETAILED_YEARS:
        return s.years[t - 1]
    y5, ss = s.years[DETAILED_YEARS - 1], s.steady
    w = min(1.0, (t - DETAILED_YEARS) / (FORECAST_YEARS - DETAILED_YEARS))

    def lerp(a: float, b: float) -> float:
        return a + (b - a) * w

    return YearDrivers(lerp(y5.revenue_growth, s.terminal_growth),
                       lerp(y5.operating_margin, ss.operating_margin),
                       lerp(y5.tax_rate, ss.tax_rate), lerp(y5.da_pct_revenue, ss.da_pct_revenue),
                       lerp(y5.capex_pct_revenue, ss.capex_pct_revenue),
                       lerp(y5.nwc_pct_revenue, ss.nwc_pct_revenue))  # fmt: skip


def forecast(base: BaseFinancials, s: ScenarioAssumptions) -> tuple[tuple[YearForecast, ...],
                                                                       YearForecast]:  # fmt: skip
    """(years 1..10, year 11). Inputs must already be validated."""
    out: list[YearForecast] = []
    rev, nwc, shares = base.revenue, base.net_working_capital, base.shares_outstanding
    for t in range(1, FORECAST_YEARS + 2):
        d = drivers_for_year(s, t)
        rev = _chk(f"year {t} revenue", rev * (1 + d.revenue_growth))
        ebit = _chk(f"year {t} EBIT", rev * d.operating_margin)
        taxes = _chk(f"year {t} taxes", max(ebit, 0.0) * d.tax_rate)
        da = _chk(f"year {t} D&A", rev * d.da_pct_revenue)
        capex = _chk(f"year {t} CapEx", rev * d.capex_pct_revenue)
        new_nwc = _chk(f"year {t} NWC", rev * d.nwc_pct_revenue)
        dnwc = _chk(f"year {t} change in NWC", new_nwc - nwc)
        nopat = _chk(f"year {t} NOPAT", ebit - taxes)
        fcff = _chk(f"year {t} FCFF", nopat + da - capex - dnwc)
        ebitda = _chk(f"year {t} EBITDA", ebit + da)
        if t <= FORECAST_YEARS:
            shares = _chk(f"year {t} shares", shares * (1 + s.annual_dilution[t - 1]))
        out.append(YearForecast(t, d.revenue_growth, rev, d.operating_margin, ebit, d.tax_rate,
                                taxes, nopat, da, capex, new_nwc, dnwc, fcff, ebitda, shares,
                                t <= DETAILED_YEARS))  # fmt: skip
        nwc = new_nwc
    return tuple(out[:FORECAST_YEARS]), out[FORECAST_YEARS]
