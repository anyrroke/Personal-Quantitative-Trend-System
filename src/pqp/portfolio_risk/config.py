"""Versioned configuration of the Phase 11 engine. Every limit, threshold and scenario is DATA
(config/portfolio_risk.yaml, loaded by the service layer) - none is a permanent rule. Each config
object has a version and a hash that every result carries."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from typing import Any

from pqp.portfolio_risk.common import RiskError, fingerprint


def _num(m: Mapping[str, Any], key: str, default: float | None) -> float | None:
    v = m.get(key, default)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise RiskError(f"{key} must be a number or null")
    return float(v)


@dataclass(frozen=True)
class RiskConfig:
    """Risk-model settings (Module 3). Returns are DAILY SIMPLE returns of adjusted closes;
    annualisation uses `periods_per_year`."""

    version: str = "risk-config-v1"
    confidences: tuple[float, ...] = (0.95, 0.99)
    horizons: tuple[int, ...] = (1, 5, 10)
    windows: tuple[int, ...] = (60, 120, 252)
    window: int = 252  # the window used for the headline numbers
    estimator: str = "LEDOIT_WOLF"  # SAMPLE | LEDOIT_WOLF | EWMA
    ewma_lambda: float = 0.94
    mc_sims: int = 10_000
    mc_seed: int = 20261223
    min_obs: int = 40  # fewer aligned returns -> INSUFFICIENT_SAMPLE
    stale_days: int = 5  # last price older than this (calendar days) -> STALE_DATA
    periods_per_year: int = 252
    benchmark: str = "SPY"
    rolling_drawdown_window: int = 63
    condition_warn: float = 1e6  # covariance condition number above this -> MODEL_INSTABILITY

    def __post_init__(self) -> None:
        if not all(0.5 < c < 1 for c in self.confidences):
            raise RiskError("confidence levels must be in (0.5, 1)")
        if not all(h >= 1 for h in self.horizons) or self.window < 2:
            raise RiskError("horizons >= 1 and window >= 2 required")
        if self.estimator not in ("SAMPLE", "LEDOIT_WOLF", "EWMA"):
            raise RiskError("estimator must be SAMPLE, LEDOIT_WOLF or EWMA")

    def record(self) -> dict[str, Any]:
        d = {f.name: getattr(self, f.name) for f in fields(self)}
        return d | {"hash": fingerprint(d)}

    def with_(self, **kw: Any) -> RiskConfig:
        return replace(self, **kw)


@dataclass(frozen=True)
class BudgetConfig:
    """User risk limits (Module 6). None = not set (never checked, never assumed). The defaults
    are the examples of the requirements, editable in config/portfolio_risk.yaml."""

    version: str = "budget-v1"
    max_asset_risk_contribution: float | None = 0.25
    max_sector_risk_contribution: float | None = 0.45
    max_theme_exposure: float | None = 0.60
    max_volatility: float | None = 0.15  # annualised
    max_drawdown: float | None = 0.20  # |max drawdown| threshold
    max_gross: float | None = 1.0
    max_net: float | None = 1.0
    min_cash: float | None = 0.0
    max_beta: float | None = 1.3
    max_var_95_1d: float | None = 0.025  # fraction of NAV
    near_fraction: float = 0.9  # value >= near_fraction x limit -> NEAR
    # drawdown warning level (NEAR from here); None -> near_fraction x max_drawdown
    drawdown_warning: float | None = None

    @classmethod
    def from_mapping(cls, m: Mapping[str, Any]) -> BudgetConfig:
        kw: dict[str, Any] = {"version": str(m.get("version", cls.version))}
        for f in fields(cls):
            if f.name in ("version",):
                continue
            if f.name in m:
                kw[f.name] = _num(m, f.name, None)
        return cls(**kw)

    def scaled(self, factor: float, keys: tuple[str, ...]) -> BudgetConfig:
        """Copy with the named limits multiplied by `factor` (regime mapping)."""
        kw: dict[str, Any] = {k: (getattr(self, k) * factor if getattr(self, k) is not None
                                  else None) for k in keys}  # fmt: skip
        return replace(self, **kw)

    def record(self) -> dict[str, Any]:
        d = {f.name: getattr(self, f.name) for f in fields(self)}
        return d | {"hash": fingerprint(d)}


@dataclass(frozen=True)
class OptimizerConfig:
    version: str = "optimizer-v1"
    risk_aversion: float = 4.0  # gamma in mu'w - gamma/2 w' S w (annual units)
    expected_returns: str = "EQUILIBRIUM"  # EQUILIBRIUM | SHRUNK_HISTORICAL | USER
    shrinkage_to_mean: float = 0.7  # SHRUNK_HISTORICAL: mu = (1-d) mean_i + d grand mean
    risk_free: float = 0.0
    cost_bps: float = 10.0  # commission + slippage per unit traded, one way
    max_iter: int = 4000
    tol: float = 1e-9
    sensitivity_resamples: int = 12
    sensitivity_seed: int = 7
    unstable_weight_change: float = 0.10  # mean |dw| across resamples above this -> UNSTABLE

    def record(self) -> dict[str, Any]:
        d = {f.name: getattr(self, f.name) for f in fields(self)}
        return d | {"hash": fingerprint(d)}


@dataclass(frozen=True)
class RegimeRule:
    """What a market regime changes in the risk evaluation (11.6). All factors multiply the
    user's limits; checks are extra review items. Nothing sets a position size directly."""

    regime: str
    volatility_target_scale: float = 1.0
    budget_scale: float = 1.0  # applied to the risk-contribution / exposure limits
    check_high_beta_concentration: bool = False
    stress_frequency: str = "DAILY"
    check_whipsaw_turnover: bool = False
    simulate_derisking: bool = False
    note: str = ""


@dataclass(frozen=True)
class RegimeMap:
    version: str = "regime-risk-v1"
    rules: tuple[RegimeRule, ...] = field(default_factory=tuple)

    @classmethod
    def from_mapping(cls, m: Mapping[str, Any]) -> RegimeMap:
        rules = []
        for name, r in (m.get("rules") or {}).items():
            if not isinstance(r, Mapping):
                raise RiskError(f"regime rule {name} must be a mapping")
            rules.append(RegimeRule(
                regime=str(name),
                volatility_target_scale=float(r.get("volatility_target_scale", 1.0)),
                budget_scale=float(r.get("budget_scale", 1.0)),
                check_high_beta_concentration=bool(r.get("check_high_beta_concentration", False)),
                stress_frequency=str(r.get("stress_frequency", "DAILY")),
                check_whipsaw_turnover=bool(r.get("check_whipsaw_turnover", False)),
                simulate_derisking=bool(r.get("simulate_derisking", False)),
                note=str(r.get("note", "")),
            ))  # fmt: skip
        return cls(str(m.get("version", cls.version)), tuple(rules))

    def rule(self, regime: str) -> RegimeRule | None:
        return next((r for r in self.rules if r.regime == regime), None)

    def record(self) -> dict[str, Any]:
        d = {"version": self.version, "rules": [r.__dict__ for r in self.rules]}
        return d | {"hash": fingerprint(d)}


DEFAULT_REGIME_MAP = RegimeMap(
    "regime-risk-v1",
    (
        RegimeRule("BULL_TREND", note="normal limits"),
        RegimeRule("BEAR_TREND", 0.8, 0.8, simulate_derisking=True,
                   note="re-check long risk, drawdown and correlation; simulate de-risking"),
        RegimeRule("SIDEWAYS", 1.0, 1.0, check_whipsaw_turnover=True,
                   note="whipsaw risk: check turnover / costs; breakouts may be false"),
        RegimeRule("HIGH_VOLATILITY", 0.75, 0.8, check_high_beta_concentration=True,
                   stress_frequency="INTRADAY",
                   note="lower volatility target and budgets; check high-beta concentration"),
        RegimeRule("LOW_VOLATILITY", 1.0, 1.0, note="volatility may be under-estimated"),
        RegimeRule("TRANSITION", 0.9, 0.9, note="direction unclear: modestly tighter limits"),
    ),
)  # fmt: skip
