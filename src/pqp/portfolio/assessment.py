"""Risk & counter-evidence (R-7) and composite rating with a staged entry SUGGESTION (R-8)
(WP8-8, `assessment-v1`, thresholds UNVALIDATED). Nothing is ordered.

The rating is a GATE classification, never a weighted average of scores (Phase 5 / 6 rule:
separate questions are not merged into one number):

    AVOID              stock risk >= avoid_stock_level, or market risk >= avoid_market_level
    INSUFFICIENT_DATA  (otherwise) a required input is missing, unusable, future-dated (PIT) or
                       expired: signal, momentum, entry safety, stock risk, market risk
    CANDIDATE          every gate passes (momentum >= min, entry safety >= min, stock and market
                       risk <= max) and no blocking counter-evidence
    WATCH              everything else

Counter-evidence (listed, never averaged away): Phase 5 risk evidence and invalidation
conditions; an enabled Phase 6 valuation that is OVERVALUED / SEVERELY_OVERVALUED BLOCKS
CANDIDATE (-> WATCH). Phase 6 valuations are UNVERIFIED: DISABLED by default (only flagged);
an UNDERVALUED valuation never upgrades a category.

Entry plan (CANDIDATE with a positive size suggestion only): three tranches 50% / 25% / 25% of
the suggested shares (floor; remainder to the last), each with its condition, and the stop.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from pqp.portfolio.adapters import (
    EXIT_TYPES,
    WATCH_TYPES,
    RiskView,
    SignalView,
    ValuationView,
)
from pqp.portfolio.sizing import SizingSuggestion
from pqp.portfolio.types import CALIBRATION, NO_EXECUTION, Errors, Status

VERSION = "assessment-v1"
TRANCHES = (0.50, 0.25, 0.25)


@dataclass(frozen=True, slots=True)
class Thresholds:
    min_momentum: float = 55.0
    min_entry_safety: float = 50.0
    max_stock_level: int = 2
    max_market_level: int = 2
    avoid_stock_level: int = 3
    avoid_market_level: int = 4
    allow_unverified_valuation: bool = False  # Phase 6 valuation DISABLED by default
    max_risk_age_days: float = 5.0  # R8-04: older risk readings are UNKNOWN, not current
    max_valuation_age_days: float = 120.0
    calibration: str = CALIBRATION

    def validate(self) -> list[str]:
        e = Errors()
        e.num("min_momentum", self.min_momentum, 0.0, 100.0)
        e.num("min_entry_safety", self.min_entry_safety, 0.0, 100.0)
        for k in ("max_stock_level", "max_market_level", "avoid_stock_level",
                  "avoid_market_level"):  # fmt: skip
            v = getattr(self, k)
            if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 4:
                e.add(f"{k}: must be an int 0..4")
        e.num("max_risk_age_days", self.max_risk_age_days, 0.0, lo_open=True)
        e.num("max_valuation_age_days", self.max_valuation_age_days, 0.0, lo_open=True)
        if not isinstance(self.allow_unverified_valuation, bool):
            e.add("allow_unverified_valuation: must be a bool")
        return e.items


@dataclass(frozen=True, slots=True)
class Gate:
    name: str
    result: str  # PASS / FAIL / UNKNOWN
    detail: str


@dataclass(frozen=True, slots=True)
class Tranche:
    number: int
    shares: int
    condition: str


@dataclass(frozen=True, slots=True)
class Assessment:
    symbol: str
    as_of: str
    category: str  # CANDIDATE / WATCH / AVOID / INSUFFICIENT_DATA / INVALID_INPUT
    gates: tuple[Gate, ...]
    counter_evidence: tuple[str, ...]
    entry_plan: tuple[Tranche, ...]
    stop: float | None
    flags: tuple[str, ...]
    errors: tuple[str, ...] = ()
    calibration: str = CALIBRATION
    version: str = VERSION
    note: str = NO_EXECUTION


def _pit(name: str, ts: datetime | None, as_of: datetime,
         max_age_days: float | None = None) -> str | None:  # fmt: skip
    if ts is None:
        return f"{name}: time unknown"
    if ts > as_of:
        return f"{name}: known only after as_of (future data)"
    if max_age_days is not None and (as_of - ts).total_seconds() > max_age_days * 86400:
        return f"{name}: older than {max_age_days:g} days (stale)"
    return None


def _consistency(symbol: str, signal: SignalView | None, stock: RiskView | None,
                 market: RiskView | None, valuation: ValuationView | None,
                 sizing: SizingSuggestion | None) -> list[str]:  # fmt: skip
    """R8-05: every input must describe this symbol / the right scope."""
    bad: list[str] = []
    if signal is not None and signal.symbol != symbol:
        bad.append(f"signal is for {signal.symbol!r}, not {symbol!r}")
    if stock is not None and (stock.scope != "STOCK" or stock.subject != symbol):
        bad.append(f"stock risk is {stock.scope}/{stock.subject!r}, not STOCK/{symbol!r}")
    if market is not None and market.scope != "MARKET":
        bad.append(f"market risk has scope {market.scope!r}, not MARKET")
    if valuation is not None and valuation.symbol != symbol:
        bad.append(f"valuation is for {valuation.symbol!r}, not {symbol!r}")
    if sizing is not None and sizing.symbol != symbol:
        bad.append(f"sizing is for {sizing.symbol!r}, not {symbol!r}")
    return bad


def assess(symbol: str, as_of: datetime, signal: SignalView | None, stock_risk: RiskView | None,
           market_risk: RiskView | None, valuation: ValuationView | None = None,
           sizing: SizingSuggestion | None = None,
           thresholds: Thresholds | None = None) -> Assessment:  # fmt: skip
    th = thresholds or Thresholds()
    errors = th.validate()
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        errors.append("as_of: must be a timezone-aware datetime")
    if not errors:
        errors += _consistency(symbol, signal, stock_risk, market_risk, valuation, sizing)
    if errors:
        return Assessment(symbol, str(as_of), "INVALID_INPUT", (), (), (), None, (), tuple(errors))
    gates: list[Gate] = []
    counter: list[str] = []
    flags: list[str] = []

    sig_problem = None
    if signal is None:
        sig_problem = "no Phase 5 signal"
    elif not signal.usable:
        sig_problem = "; ".join(signal.problems)
    else:
        sig_problem = _pit("signal", signal.generated_at, as_of)
        if sig_problem is None and signal.expires_at is not None and signal.expires_at < as_of:
            sig_problem = "signal expired"
    if sig_problem is not None or signal is None:
        gates += [Gate("momentum", "UNKNOWN", sig_problem or ""),
                  Gate("entry_safety", "UNKNOWN", sig_problem or "")]  # fmt: skip
    else:
        m, s = signal.momentum_score or 0.0, signal.entry_safety_score or 0.0
        gates.append(Gate("momentum", "PASS" if m >= th.min_momentum else "FAIL",
                          f"{m} vs >= {th.min_momentum}"))  # fmt: skip
        gates.append(Gate("entry_safety", "PASS" if s >= th.min_entry_safety else "FAIL",
                          f"{s} vs >= {th.min_entry_safety}"))  # fmt: skip
        counter += [f"risk evidence: {x}" for x in signal.risk_evidence]
        if signal.signal_status == "UNVERIFIED_SIGNAL":  # R8-03: carried, never hidden
            flags.append("UNVERIFIED_SIGNAL: Phase 5 model not validated on history")
        counter += [f"invalidation: {x}" for x in signal.invalidation]
        otype = signal.opportunity_type
        if otype in EXIT_TYPES:  # RR-01: an exit warning is never an entry
            counter.append(f"Phase 5 {otype}: the thesis is invalidated or exit risk is high")
            gates.append(Gate("signal_type", "FAIL", f"{otype} is not an entry signal"))
        elif otype in WATCH_TYPES:
            gates.append(Gate("signal_type", "FAIL", f"{otype} is watch-only"))
        else:
            gates.append(Gate("signal_type", "PASS", otype))

    avoid = False
    for name, rv, mx, av in (("stock_risk", stock_risk, th.max_stock_level, th.avoid_stock_level),
                             ("market_risk", market_risk, th.max_market_level,
                              th.avoid_market_level)):  # fmt: skip
        problem = ("missing" if rv is None else "; ".join(rv.problems) if not rv.usable
                   else _pit(name, rv.as_of, as_of, th.max_risk_age_days))  # fmt: skip
        if problem or rv is None or rv.level is None:
            gates.append(Gate(name, "UNKNOWN", problem or "level unavailable"))
            continue
        gates.append(Gate(name, "PASS" if rv.level <= mx else "FAIL", f"R{rv.level} vs <= R{mx}"))
        counter += [f"{name}: {x}" for x in rv.evidence]
        avoid = avoid or rv.level >= av

    blocking = False
    if valuation is not None:
        if not th.allow_unverified_valuation:
            flags.append("VALUATION_UNVERIFIED_DISABLED: Phase 6 valuation not used")
        elif not valuation.usable or _pit("valuation", valuation.as_of, as_of,
                                          th.max_valuation_age_days):  # fmt: skip
            flags.append("VALUATION_UNUSABLE: " + "; ".join(valuation.problems)
                         + (_pit("valuation", valuation.as_of, as_of,
                                 th.max_valuation_age_days) or ""))  # fmt: skip
        else:
            flags.append("UNVERIFIED_INPUTS: Phase 6 valuation used (pending independent review)")
            if valuation.valuation_status in ("OVERVALUED", "SEVERELY_OVERVALUED"):
                counter.append(f"valuation {valuation.valuation_status} (UNVERIFIED)")
                blocking = True

    results = {g.result for g in gates}
    if avoid or (signal is not None and signal.usable and signal.opportunity_type in EXIT_TYPES):
        category = "AVOID"
    elif "UNKNOWN" in results:
        category = "INSUFFICIENT_DATA"
    elif results == {"PASS"} and not blocking:
        category = "CANDIDATE"
    else:
        category = "WATCH"

    plan: tuple[Tranche, ...] = ()
    stop = None
    if category == "CANDIDATE":
        if sizing is None or sizing.status not in (Status.OK, Status.PARTIAL) or not sizing.shares:
            flags.append("SIZE_NOT_AVAILABLE: no entry plan")
        else:
            total = sizing.shares
            # R8-07: the remainder goes to the FIRST tranche; fewer than 4 shares -> one tranche
            if total < 4:
                parts = [total]
            else:
                rest = [int(total * f) for f in TRANCHES[1:]]
                parts = [total - sum(rest), *rest]
            conds = ("initial tranche at the reviewed entry",
                     "only if the stop was not hit and the momentum gate still passes",
                     "only if the stop was not hit and both risk gates still pass")  # fmt: skip
            pairs = zip(parts, conds[: len(parts)], strict=True)
            plan = tuple(Tranche(i + 1, q, c) for i, (q, c) in enumerate(pairs))
            stop = sizing.stop
            flags += [f"SIZING:{f}" for f in sizing.flags]
    return Assessment(symbol, as_of.isoformat(), category, tuple(gates), tuple(counter), plan,
                      stop, tuple(flags))  # fmt: skip
