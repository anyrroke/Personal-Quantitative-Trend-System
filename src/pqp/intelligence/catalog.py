"""Factor catalog (Phase 5-A, `catalog-v1`).

One machine-readable entry per factor / pattern / risk component, with its family, module,
periods, direction, missing-data behaviour and implementation status. `check()` verifies the
catalog against the code (momentum families, entry-safety sub-scores and weights) so the
documentation cannot silently drift from the implementation.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from pqp.factors.entry_safety import SUB_LABEL, SUB_NAMES
from pqp.factors.momentum import FAMILY_FACTORS, FAMILY_LABEL
from pqp.factors.params import CALIBRATION, ENTRY_SAFETY_V1, MOMENTUM_V1
from pqp.intelligence.regime import INDEX_MIN_BARS, VIX_MIN_BARS

VERSION = "catalog-v1.1"  # v1.1: regime observations with their minimum history
PERIODS_ALL = ("5m", "15m", "1h", "1d", "1w")


@dataclass(frozen=True, slots=True)
class FactorEntry:
    name: str
    family: str
    module: str
    periods: tuple[str, ...]
    direction: str  # HIGHER_IS_STRONGER / HIGHER_IS_SAFER / HIGHER_IS_RISKIER / PATTERN
    missing: str  # behaviour when inputs are missing
    status: str  # IMPLEMENTED / MISSING (data not authorized) / DEFERRED
    calibration: str = CALIBRATION
    note: str = ""


def _m(name: str, family: str, note: str) -> FactorEntry:
    return FactorEntry(name, f"momentum.{family}", "pqp.factors.momentum", PERIODS_ALL,
                       "HIGHER_IS_STRONGER", "factor MISSING; family re-weighted, coverage drops",
                       "IMPLEMENTED", note=note)  # fmt: skip


def _s(name: str) -> FactorEntry:
    return FactorEntry(f"safety.{name}", "entry_safety", "pqp.factors.entry_safety", ("1d", "1h"),
                       "HIGHER_IS_SAFER", "neutral 0.5 (C1), confidence reduced", "IMPLEMENTED",
                       note=SUB_LABEL[name])  # fmt: skip


def _p(name: str, note: str) -> FactorEntry:
    return FactorEntry(f"mtf.{name}", "pattern", "pqp.intelligence.mtf", PERIODS_ALL, "PATTERN",
                       "period status MISSING / INSUFFICIENT_HISTORY; never borrowed from "
                       "another period", "IMPLEMENTED", note=note)  # fmt: skip


def _r(name: str, kind: str, scope: str) -> FactorEntry:
    return FactorEntry(f"risk.{scope}.{name}", f"risk.{kind}", "pqp.intelligence.risk", ("1d",),
                       "HIGHER_IS_RISKIER", "component excluded; coverage drops; level None "
                       "below 50% coverage", "IMPLEMENTED")  # fmt: skip


def _o(name: str, need: int, source: str) -> FactorEntry:
    return FactorEntry(f"regime.{source}.{name}", "regime.observation", "pqp.intelligence.regime",
                       ("1d",), "PATTERN", f"INSUFFICIENT_HISTORY below {need} bars (never "
                       "computed from a shorter window); excluded from rules and risk coverage",
                       "IMPLEMENTED", note=f"min history {need} daily bars")  # fmt: skip


MARKET_ANTICIPATION = ("vix_rising", "vix_percentile", "breadth_divergence",
                       "leadership_narrowing", "defensive_rotation", "credit_widening",
                       "curve_inversion", "dollar_surge", "rate_spike", "small_caps_lagging",
                       "distribution_days")  # fmt: skip
MARKET_CONFIRMATION = ("below_sma200", "trend_structure", "drawdown", "vix_level",
                       "breadth_weak", "realized_vol", "falling")  # fmt: skip
STOCK_ANTICIPATION = ("momentum_decaying", "bearish_divergence", "false_breakout",
                      "high_volume_down", "relative_strength_falling", "overextended_chase",
                      "unconfirmed_bearish_events", "short_long_divergence")  # fmt: skip
STOCK_CONFIRMATION = ("daily_downtrend", "weekly_downtrend", "breakdown", "drawdown",
                      "confirmed_bearish_fact")  # fmt: skip

MOMENTUM_NOTES = {
    "PM": "vol-normalized return", "EMA": "EMA alignment and slope",
    "RS_mkt": "relative strength vs market benchmark", "RS_sec": "vs sector benchmark",
    "DV": "directional volume", "VWAP": "VWAP deviation", "BO": "breakout confirmation",
    "RSI": "RSI (Wilder)", "MACD": "MACD histogram slope",
}  # fmt: skip

CATALOG: tuple[FactorEntry, ...] = (
    *(_m(f, fam, MOMENTUM_NOTES[f]) for fam, fs in FAMILY_FACTORS.items() for f in fs),
    *(_s(n) for n in SUB_NAMES),
    _p("trend", "EMA20/50 direction and tanh strength"),
    _p("momentum_change", "ROC now vs ROC shifted: STRENGTHENING / DECAYING / STEADY"),
    _p("volume_state", "relative volume vs price direction"),
    _p("breakout", "Donchian N + ATR buffer; FALSE_BREAKOUT / BREAKDOWN"),
    _p("reversal", "RSI divergences and EMA crosses"),
    _p("squeeze", "Bollinger bandwidth in its lowest quantile"),
    *(_o(n, k, "INDEX") for n, k in INDEX_MIN_BARS.items()),
    *(_o(n, k, "VIX") for n, k in VIX_MIN_BARS.items()),
    *(_r(n, "anticipation", "market") for n in MARKET_ANTICIPATION),
    *(_r(n, "confirmation", "market") for n in MARKET_CONFIRMATION),
    *(_r(n, "anticipation", "stock") for n in STOCK_ANTICIPATION),
    *(_r(n, "confirmation", "stock") for n in STOCK_CONFIRMATION),
    FactorEntry("opportunity.liquidity", "evidence", "pqp.intelligence.opportunity", ("1d",),
                "HIGHER_IS_SAFER", "reported as 'liquidity unknown'", "IMPLEMENTED",
                note="20-day average dollar volume"),
    FactorEntry("opportunity.valuation", "evidence", "pqp.intelligence.opportunity", ("1d",),
                "HIGHER_IS_RISKIER", "reported as 'valuation data MISSING'", "MISSING",
                note="P/E percentile; needs approved fundamentals (SEC / vendor) feed"),
    FactorEntry("options.momentum", "momentum.options", "-", (), "HIGHER_IS_STRONGER",
                "reported as unavailable", "MISSING",
                note="no authorized options data source"),
    FactorEntry("risk.portfolio", "risk.portfolio", "pqp.intelligence.risk", (),
                "HIGHER_IS_RISKIER", "status DEFERRED", "DEFERRED",
                note="needs the portfolio / holdings module"),
)  # fmt: skip


def by_name() -> Mapping[str, FactorEntry]:
    return {e.name: e for e in CATALOG}


def check() -> list[str]:
    """Catalog vs code consistency problems (empty list = consistent)."""
    problems: list[str] = []
    names = [e.name for e in CATALOG]
    if len(names) != len(set(names)):
        problems.append("duplicate catalog names")
    fams = {e.family.split(".", 1)[1] for e in CATALOG
            if e.family.startswith("momentum.") and e.status == "IMPLEMENTED"}  # fmt: skip
    if fams != set(FAMILY_LABEL) or fams != set(MOMENTUM_V1.family_weights):
        problems.append(f"momentum families {sorted(fams)} != code {sorted(FAMILY_LABEL)}")
    coded = {f for fs in FAMILY_FACTORS.values() for f in fs}
    listed = {e.name for e in CATALOG if e.module == "pqp.factors.momentum"}
    if coded != listed:
        problems.append(f"momentum factors differ: {sorted(coded ^ listed)}")
    subs = {e.name.removeprefix("safety.") for e in CATALOG if e.family == "entry_safety"}
    if subs != set(ENTRY_SAFETY_V1.weights):
        problems.append(f"safety sub-scores differ: {sorted(subs ^ set(ENTRY_SAFETY_V1.weights))}")
    if abs(sum(ENTRY_SAFETY_V1.weights.values()) - 100.0) > 1e-9:
        problems.append("entry safety weights do not sum to 100")
    if abs(sum(MOMENTUM_V1.family_weights.values()) - 100.0) > 1e-9:
        problems.append("momentum family weights do not sum to 100")
    listed_obs = {e.name: e.note for e in CATALOG if e.family == "regime.observation"}
    coded_obs = {
        f"regime.INDEX.{n}": f"min history {k} daily bars" for n, k in INDEX_MIN_BARS.items()
    }
    coded_obs |= {f"regime.VIX.{n}": f"min history {k} daily bars" for n, k in VIX_MIN_BARS.items()}
    if listed_obs != coded_obs:
        problems.append("regime observation minimum histories differ from the code")
    for name, need in INDEX_MIN_BARS.items():
        window = name.rsplit("_", 1)[-1]
        # level-over-window indicators need `window` bars; change / return ones need window + 1
        extra = 0 if name.startswith("drawdown") else 1
        required = int(window) + extra if window.isdigit() else 0
        if need < required:
            problems.append(f"INDEX.{name} minimum {need} shorter than its window")
    if VIX_MIN_BARS["percentile_252"] < 252:
        problems.append("VIX.percentile_252 minimum shorter than 252")
    if any(e.calibration != "UNVALIDATED" for e in CATALOG):
        problems.append("a catalog entry claims calibration")
    return problems
