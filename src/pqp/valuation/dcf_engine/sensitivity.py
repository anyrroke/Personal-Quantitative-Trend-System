"""Sensitivity analysis (`dcf-engine-v1`). Deterministic grids over one scenario.

Matrices (cell value = intrinsic value per diluted share of the named method):

* WACC x terminal growth        (Gordon growth; explicit WACC values override the CAPM WACC)
* WACC x exit multiple          (exit multiple)
* revenue growth shift          (rows: additive shift of the year 1-5 growth; cols: both methods)
* operating margin shift        (rows: additive shift of the year 1-5 and steady margins)
* revenue growth x margin shift (Gordon growth)

Every cell is valued through `value_scenario` with full validation. An invalid combination (e.g.
WACC <= g, a shifted driver out of range, an overflow) is a cell with its status and reason and
value None - never a number. Axis lengths are configurable, capped at MAX_AXIS.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from pqp.valuation.dcf_engine.model import (
    MAX_AXIS,
    BaseFinancials,
    CalcStatus,
    Errors,
    ScenarioAssumptions,
    SensitivitySpec,
)
from pqp.valuation.dcf_engine.valuation import (
    EXIT,
    GORDON,
    MethodValuation,
    ScenarioValuation,
    value_scenario,
)


@dataclass(frozen=True, slots=True)
class Cell:
    row: float
    col: float | str
    status: CalcStatus
    value: float | None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class Matrix:
    name: str
    row_axis: str
    col_axis: str
    metric: str
    rows: tuple[float, ...]
    cols: tuple[float | str, ...]
    cells: tuple[tuple[Cell, ...], ...]


def _cell(row: float, col: float | str, sv: ScenarioValuation, method: str) -> Cell:
    if sv.status is CalcStatus.INVALID_INPUT:
        return Cell(row, col, CalcStatus.INVALID_INPUT, None, "; ".join(sv.errors))
    m: MethodValuation | None = sv.gordon if method == GORDON else sv.exit_multiple
    if m is None or m.status is not CalcStatus.OK or m.intrinsic_value_per_share is None:
        status = m.status if m is not None else CalcStatus.MISSING
        return Cell(row, col, status, None, m.reason if m is not None else "")
    return Cell(row, col, CalcStatus.OK, m.intrinsic_value_per_share)


def _axis(e: Errors, name: str, xs: Sequence[float]) -> bool:
    if len(xs) > MAX_AXIS:
        e.add(f"sensitivity.{name}: {len(xs)} values > {MAX_AXIS}")
        return False
    return all([e.num(f"sensitivity.{name}[{i}]", x) for i, x in enumerate(xs)])


def _grid(name: str, row_axis: str, col_axis: str, metric: str, rows: Sequence[float],
          cols: Sequence[float | str],
          f: Callable[[float, float | str], Cell]) -> Matrix:  # fmt: skip
    cells = tuple(tuple(f(r, c) for c in cols) for r in rows)
    return Matrix(name, row_axis, col_axis, metric, tuple(rows), tuple(cols), cells)


def _shift(s: ScenarioAssumptions, growth: float = 0.0, margin: float = 0.0) -> ScenarioAssumptions:
    years = tuple(replace(y, revenue_growth=y.revenue_growth + growth,
                          operating_margin=y.operating_margin + margin)
                  for y in s.years)  # fmt: skip
    steady = replace(s.steady, operating_margin=s.steady.operating_margin + margin)
    return replace(s, years=years, steady=steady)


def sensitivity(base: BaseFinancials, s: ScenarioAssumptions,
                spec: SensitivitySpec) -> tuple[tuple[Matrix, ...], tuple[str, ...]]:  # fmt: skip
    """(matrices, errors). An empty axis skips the matrices that need it."""
    e = Errors()
    axes = {"wacc_values": spec.wacc_values, "terminal_growth_values": spec.terminal_growth_values,
            "exit_multiple_values": spec.exit_multiple_values,
            "revenue_growth_shifts": spec.revenue_growth_shifts,
            "operating_margin_shifts": spec.operating_margin_shifts}  # fmt: skip
    if not all([_axis(e, k, v) for k, v in axes.items()]):
        return (), tuple(e.items)
    per = "intrinsic value per diluted share"
    out: list[Matrix] = []
    if spec.wacc_values and spec.terminal_growth_values:
        out.append(_grid("wacc_x_terminal_growth", "wacc", "terminal_growth", f"{per} ({GORDON})",
                         spec.wacc_values, spec.terminal_growth_values,
                         lambda w, g: _cell(w, g, value_scenario(
                             base, replace(s, terminal_growth=float(g)), wacc_override=w),
                             GORDON)))  # fmt: skip
    if spec.wacc_values and spec.exit_multiple_values:
        out.append(_grid("wacc_x_exit_multiple", "wacc", "exit_multiple", f"{per} ({EXIT})",
                         spec.wacc_values, spec.exit_multiple_values,
                         lambda w, m: _cell(w, m, value_scenario(
                             base, replace(s, exit_multiple=float(m)), wacc_override=w),
                             EXIT)))  # fmt: skip
    methods: tuple[float | str, ...] = (GORDON, EXIT)
    if spec.revenue_growth_shifts:
        out.append(_grid("revenue_growth_shift", "revenue_growth_shift", "method", per,
                         spec.revenue_growth_shifts, methods,
                         lambda d, m: _cell(d, m, value_scenario(base, _shift(s, growth=d)),
                                            str(m))))  # fmt: skip
    if spec.operating_margin_shifts:
        out.append(_grid("operating_margin_shift", "operating_margin_shift", "method", per,
                         spec.operating_margin_shifts, methods,
                         lambda d, m: _cell(d, m, value_scenario(base, _shift(s, margin=d)),
                                            str(m))))  # fmt: skip
    if spec.revenue_growth_shifts and spec.operating_margin_shifts:
        out.append(_grid("revenue_growth_x_operating_margin", "revenue_growth_shift",
                         "operating_margin_shift", f"{per} ({GORDON})",
                         spec.revenue_growth_shifts, spec.operating_margin_shifts,
                         lambda d, m: _cell(d, m, value_scenario(
                             base, _shift(s, growth=d, margin=float(m))), GORDON)))  # fmt: skip
    return tuple(out), ()
