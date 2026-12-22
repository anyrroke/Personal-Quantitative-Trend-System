"""SYNTHETIC TEST DATA for the DCF engine tests (`pqp.valuation.dcf_engine`).

Every number is artificial and labelled SYNTHETIC-TEST-DATA: not a real company, not real market
data, never written anywhere. Units: "USD millions" (money), "millions" (shares).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime

from pqp.valuation.dcf_engine.model import (
    BaseFinancials,
    DataQuality,
    DCFInput,
    Provenance,
    SBCPolicy,
    ScenarioAssumptions,
    ScenarioName,
    SensitivitySpec,
    SteadyState,
    WACCInputs,
    YearDrivers,
)

SRC = "SYNTHETIC-TEST-DATA"
AS_OF = datetime(2026, 3, 31, 21, 0, tzinfo=UTC)
PROV = Provenance(
    valuation_as_of=AS_OF,
    financials_period_end=date(2025, 12, 31),
    financials_published_at=datetime(2026, 2, 15, 21, 0, tzinfo=UTC),
    assumptions_as_of=datetime(2026, 3, 30, 12, 0, tzinfo=UTC),
    source=SRC,
    data_quality=DataQuality.VALID,
    currency="USD",
    units="USD millions",
    shares_basis="diluted shares, millions",
    lineage=("SYNTHETIC:10-K FY2025 income statement", "SYNTHETIC:10-K FY2025 balance sheet"),
)
BASE = BaseFinancials(revenue=1000.0, net_working_capital=100.0, cash=300.0, debt=200.0,
                      shares_outstanding=100.0)  # fmt: skip
WACC = WACCInputs(risk_free_rate=0.04, beta=1.1, equity_risk_premium=0.05,
                  pre_tax_cost_of_debt=0.06, tax_rate=0.21, debt_value=200.0,
                  equity_value=1800.0)  # fmt: skip


def years(growth: tuple[float, ...], margin: float, tax: float = 0.21, da: float = 0.04,
          capex: float = 0.05, nwc: float = 0.10) -> tuple[YearDrivers, ...]:  # fmt: skip
    return tuple(YearDrivers(g, margin, tax, da, capex, nwc) for g in growth)


def scenario(name: ScenarioName = ScenarioName.BASE, growth: tuple[float, ...] = (0.10, 0.09,
             0.08, 0.07, 0.06), margin: float = 0.20, steady_margin: float = 0.20,
             g: float = 0.025, multiple: float | None = 12.0, dilution: float = 0.01,
             wacc: WACCInputs = WACC,
             policy: SBCPolicy = SBCPolicy.EXPENSED_IN_EBIT) -> ScenarioAssumptions:  # fmt: skip
    steady = SteadyState(steady_margin, 0.21, 0.04, 0.05, 0.10)
    return ScenarioAssumptions(name, years(growth, margin), steady, wacc, g, multiple,
                               (dilution,) * 10, policy, f"{SRC} {name.value}")  # fmt: skip


def four() -> tuple[ScenarioAssumptions, ...]:
    return (
        scenario(ScenarioName.BULL, (0.15, 0.14, 0.12, 0.10, 0.08), 0.24, 0.24, 0.03, 15.0),
        scenario(ScenarioName.BASE),
        scenario(ScenarioName.BEAR, (0.04, 0.03, 0.03, 0.02, 0.02), 0.16, 0.16, 0.02, 9.0,
                 wacc=replace(WACC, beta=1.3)),
        scenario(ScenarioName.EXTREME_BEAR, (-0.10, -0.05, 0.0, 0.01, 0.01), 0.08, 0.10, 0.01,
                 6.0, dilution=0.02, wacc=replace(WACC, beta=1.6)),
    )  # fmt: skip


SENS = SensitivitySpec(ScenarioName.BASE, (0.07, 0.08, 0.09), (0.01, 0.02, 0.03),
                       (8.0, 12.0, 16.0), (-0.02, 0.0, 0.02), (-0.02, 0.0, 0.02))  # fmt: skip


def dcf_input(**kw: object) -> DCFInput:
    base: dict[str, object] = {"provenance": PROV, "base": BASE, "scenarios": four(),
                               "market_price": 40.0, "sensitivity": SENS}  # fmt: skip
    base.update(kw)
    return DCFInput(**base)  # type: ignore[arg-type]
