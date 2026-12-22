"""Risk-limit checks and portfolio risk level (WP8-4, `limits-v1`; resolves Phase 5 E-06 at the
portfolio layer). Every limit is an UNVALIDATED prior; every result is a review prompt for a
human, never an order.

Per limit: WITHIN (value < NEAR_FRACTION x limit), NEAR (>= NEAR_FRACTION x limit, <= limit),
BREACH (> limit), UNKNOWN (metric not computable - never assumed to be within).
Drawdown limits compare |drawdown| with the limit.

Portfolio risk level (separate from the Phase 5 market / stock levels, same R0-R4 vocabulary):
    coverage = share of limits that are not UNKNOWN; coverage < MIN_COVERAGE -> level None
               (INSUFFICIENT_DATA, never "R0 normal")
    R4: >= 3 breaches, or the drawdown limit AND the volatility limit both breached
    R3: 2 breaches;  R2: 1 breach;  R1: no breach, >= 1 NEAR;  R0: all WITHIN
    UNKNOWN limits are listed; with any UNKNOWN the level is at least R1 (cannot confirm R0).
"""

from __future__ import annotations

from dataclasses import dataclass, fields

from pqp.portfolio.risk import RiskReport
from pqp.portfolio.types import CALIBRATION, NO_EXECUTION, Errors, Status, worst

VERSION = "limits-v1"
NEAR_FRACTION = 0.8
MIN_COVERAGE = 0.5


@dataclass(frozen=True, slots=True)
class RiskLimits:
    max_position_weight: float = 0.10
    max_sector_weight: float = 0.30
    max_portfolio_volatility: float = 0.25  # annualised
    max_drawdown: float = 0.20  # |max drawdown| of the constant-weight history
    max_current_drawdown: float = 0.10
    max_days_to_liquidate: float = 5.0
    max_average_correlation: float = 0.70
    min_effective_n: float = 8.0  # a floor: BREACH when below
    calibration: str = CALIBRATION

    def validate(self) -> list[str]:
        e = Errors()
        for f in fields(self):
            if f.name != "calibration":
                e.num(f"limits.{f.name}", getattr(self, f.name), 0.0, lo_open=True)
        for k in ("max_position_weight", "max_sector_weight", "max_average_correlation"):
            e.num(f"limits.{k}", getattr(self, k), hi=1.0)
        return e.items


@dataclass(frozen=True, slots=True)
class LimitCheck:
    name: str
    value: float | None
    limit: float
    status: str  # WITHIN / NEAR / BREACH / UNKNOWN
    review: str  # suggested human review, never an order


@dataclass(frozen=True, slots=True)
class LimitReport:
    status: Status
    checks: tuple[LimitCheck, ...]
    level: int | None  # 0..4 = R0..R4; None = INSUFFICIENT_DATA
    level_name: str  # R0..R4 or INSUFFICIENT_DATA
    coverage: float
    breaches: tuple[str, ...]
    unknown: tuple[str, ...]
    errors: tuple[str, ...]
    calibration: str = CALIBRATION
    version: str = VERSION
    note: str = NO_EXECUTION
    flags: tuple[str, ...] = ()  # RR-03: data-quality flags of the risk report


def _check(name: str, value: float | None, limit: float, review: str,
           floor: bool = False) -> LimitCheck:  # fmt: skip
    if value is None:
        return LimitCheck(name, None, limit, "UNKNOWN", f"cannot verify {name}: data missing")
    if floor:
        status = (
            "BREACH" if value < limit else "NEAR" if value < limit / NEAR_FRACTION else "WITHIN"
        )
    else:
        status = (
            "BREACH" if value > limit else "NEAR" if value >= NEAR_FRACTION * limit else "WITHIN"
        )
    return LimitCheck(name, value, limit, status, review if status != "WITHIN" else "")


def check_limits(r: RiskReport, limits: RiskLimits | None = None) -> LimitReport:
    lim = limits or RiskLimits()
    errors = lim.validate()
    if errors:
        return LimitReport(Status.INVALID_INPUT, (), None, "INSUFFICIENT_DATA", 0.0, (), (),
                           tuple(errors))  # fmt: skip
    if r.status is Status.INVALID_INPUT:
        return LimitReport(Status.INVALID_INPUT, (), None, "INSUFFICIENT_DATA", 0.0, (), (),
                           ("risk report INVALID_INPUT",))  # fmt: skip

    def absval(x: float | None) -> float | None:
        return None if x is None else abs(x)

    checks = (
        _check("max_position_weight", r.max_position_weight.value, lim.max_position_weight,
               "review the largest position's size"),
        _check("max_sector_weight", r.max_sector_weight.value, lim.max_sector_weight,
               "review sector concentration"),
        _check("portfolio_volatility", r.portfolio_volatility.value,
               lim.max_portfolio_volatility, "review overall risk exposure"),
        _check("max_drawdown", absval(r.portfolio_max_drawdown.value), lim.max_drawdown,
               "review the portfolio's historical loss depth"),
        _check("current_drawdown", absval(r.portfolio_current_drawdown.value),
               lim.max_current_drawdown, "review positions behind the current drawdown"),
        _check("days_to_liquidate", r.max_days_to_liquidate.value, lim.max_days_to_liquidate,
               "review position size against traded volume"),
        _check("average_correlation", r.average_correlation.value,
               lim.max_average_correlation, "review diversification"),
        _check("effective_n", r.effective_n.value, lim.min_effective_n,
               "review the number of effective positions", floor=True),
    )  # fmt: skip
    breaches = tuple(c.name for c in checks if c.status == "BREACH")
    unknown = tuple(c.name for c in checks if c.status == "UNKNOWN")
    near = any(c.status == "NEAR" for c in checks)
    coverage = 1 - len(unknown) / len(checks)
    if coverage < MIN_COVERAGE:
        level = None
    elif len(breaches) >= 3 or {"max_drawdown", "portfolio_volatility"} <= set(breaches):
        level = 4
    elif breaches:
        level = 1 + len(breaches)
    elif near or unknown:
        level = 1
    else:
        level = 0
    status = Status.INSUFFICIENT_DATA if level is None else (
        Status.PARTIAL if unknown else Status.OK)  # fmt: skip
    # RR-03: limits computed on stale / UNVERIFIED / partial data are never plain OK
    status = worst([status, r.status]) if level is not None else status
    return LimitReport(status, checks, level, "INSUFFICIENT_DATA" if level is None else
                       f"R{level}", round(coverage, 4), breaches, unknown, (),
                       flags=tuple(r.flags))  # fmt: skip
