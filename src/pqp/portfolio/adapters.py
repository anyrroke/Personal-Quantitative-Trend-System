"""Structured adapters reading Phase 5 / 6 / 7 outputs as plain data (WP8-7, `adapters-v1`).

pqp.portfolio never imports pqp.intelligence, pqp.valuation or pqp.backtest (architecture test):
objects are read by attribute / key name, every value is validated, and anything missing,
non-finite, not timezone-aware or in an unusable status is reported as unusable with a reason -
never silently turned into a normal input.

* Phase 5 `Opportunity` -> SignalView; `RiskScore` -> RiskView (level None = INSUFFICIENT_DATA,
  never R0).
* Phase 6 `backtest_record()` mapping -> ValuationView: ALWAYS trust UNVERIFIED (Phase 6 has not
  passed its independent review) and usable only if status OK, pit_status COMPLETE, finite score
  and an aware as_of; consumers keep it DISABLED unless explicitly enabled.
* Phase 7 `BacktestResult` -> CurveView: usable only if status OK with a positive finite equity
  curve; a result built on UNVERIFIED inputs is unusable unless explicitly allowed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from itertools import pairwise

from pqp.portfolio.types import Trust, finite

VERSION = "adapters-v1"
USABLE_SIGNAL_STATUSES = frozenset({"OK", "UNVERIFIED_SIGNAL"})  # R8-03: allowlist, fail closed
# RR-01: only entry-type Phase 5 opportunities can become candidates; *_WATCH types stay watch-
# only and an EXIT_RISK_WARNING is evidence against entering; an unknown type fails closed
ENTRY_TYPES = frozenset({"TREND_BREAKOUT", "TREND_PULLBACK", "MOMENTUM_ACCELERATION"})
WATCH_TYPES = frozenset({"OVERSOLD_REBOUND_WATCH", "VOLATILITY_SQUEEZE_WATCH"})
EXIT_TYPES = frozenset({"EXIT_RISK_WARNING"})
# RR-02: Phase 7 warnings that make the equity curve itself unreliable (fail closed)
UNRELIABLE_CURVE_WARNINGS = ("CORPORATE_ACTION_NOT_APPLIED", "PIT_INCOMPLETE:",
                             "PIT_INCOMPLETE_ACTIONS")  # fmt: skip
VALUATION_STATUSES = frozenset({"UNDERVALUED", "FAIRLY_VALUED", "OVERVALUED",
                                "SEVERELY_OVERVALUED"})  # fmt: skip


def _value(x: object) -> object:
    v = getattr(x, "value", x)  # enums -> their value
    return v


def _aware(x: object) -> datetime | None:
    return x if isinstance(x, datetime) and x.utcoffset() is not None else None


def _score(x: object) -> float | None:
    return float(x) if finite(x) else None  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True)
class SignalView:
    symbol: str
    generated_at: datetime | None
    expires_at: datetime | None
    momentum_score: float | None
    entry_safety_score: float | None
    signal_status: str
    market_risk: str | None
    risk_evidence: tuple[str, ...]
    invalidation: tuple[str, ...]
    usable: bool
    problems: tuple[str, ...]
    opportunity_type: str = ""
    source: str = "phase5-opportunity"


def from_phase5_opportunity(obj: object) -> SignalView:
    problems: list[str] = []
    gen, exp = _aware(getattr(obj, "generated_at", None)), _aware(getattr(obj, "expires_at", None))
    if gen is None:
        problems.append("generated_at missing or not timezone-aware")
    if exp is None:  # R8-04: a signal without an expiry would never go stale
        problems.append("expires_at missing or not timezone-aware")
    mom_raw, saf_raw = (
        getattr(obj, "momentum_score", None),
        getattr(obj, "entry_safety_score", None),
    )
    mom, saf = _score(mom_raw), _score(saf_raw)
    for name, raw, v in (("momentum_score", mom_raw, mom), ("entry_safety_score", saf_raw, saf)):
        if raw is None:
            problems.append(f"{name} missing")
        elif v is None:
            problems.append(f"{name} not a finite number ({raw!r})")
    status = str(_value(getattr(obj, "status", "UNKNOWN")))
    if status not in USABLE_SIGNAL_STATUSES:
        problems.append(f"signal status {status}")
    otype = str(_value(getattr(obj, "type", "")))
    if otype not in ENTRY_TYPES | WATCH_TYPES | EXIT_TYPES:
        problems.append(f"opportunity type {otype!r} not recognised")
    inval = tuple(str(getattr(c, "description", c)) for c in getattr(obj, "invalidation", ()) or ())
    return SignalView(str(getattr(obj, "symbol", "")), gen, exp, mom, saf, status,
                      getattr(obj, "market_risk", None),
                      tuple(str(x) for x in getattr(obj, "risk_evidence", ()) or ()), inval,
                      not problems, tuple(problems), otype)  # fmt: skip


@dataclass(frozen=True, slots=True)
class RiskView:
    scope: str
    subject: str
    as_of: datetime | None
    level: int | None  # 0..4; None = INSUFFICIENT_DATA (never R0)
    status: str
    evidence: tuple[str, ...]
    usable: bool
    problems: tuple[str, ...]


def from_phase5_risk(obj: object) -> RiskView:
    problems: list[str] = []
    as_of = _aware(getattr(obj, "as_of", None))
    if as_of is None:
        problems.append("as_of missing or not timezone-aware")
    raw = getattr(obj, "level", None)
    level = int(raw) if isinstance(raw, int) and not isinstance(raw, bool) else None
    if level is None or not 0 <= level <= 4:
        problems.append(f"risk level unavailable ({raw!r}): INSUFFICIENT_DATA, not R0")
        level = None
    status = str(getattr(obj, "status", "UNKNOWN"))
    if status != "OK":
        problems.append(f"risk status {status}")
    return RiskView(str(getattr(obj, "scope", "")), str(getattr(obj, "subject", "")), as_of,
                    level, status, tuple(str(x) for x in getattr(obj, "risk_evidence", ()) or ()),
                    not problems, tuple(problems))  # fmt: skip


@dataclass(frozen=True, slots=True)
class ValuationView:
    symbol: str
    as_of: datetime | None
    valuation_status: str
    valuation_score: float | None
    trust: Trust
    usable: bool
    problems: tuple[str, ...]


def from_phase6_record(rec: Mapping[str, object]) -> ValuationView:
    problems: list[str] = []
    try:
        as_of: datetime | None = datetime.fromisoformat(str(rec.get("as_of")))
    except ValueError:
        as_of = None
    if as_of is None or as_of.utcoffset() is None:
        problems.append("as_of missing, invalid or not timezone-aware")
        as_of = None
    if rec.get("status") != "OK":
        problems.append(f"valuation status {rec.get('status')}")
    if rec.get("valuation_status") not in VALUATION_STATUSES:  # R8-09
        problems.append(f"valuation_status {rec.get('valuation_status')!r} not recognised")
    if rec.get("pit_status") != "COMPLETE":
        problems.append(f"pit_status {rec.get('pit_status')} is not COMPLETE")
    raw = rec.get("valuation_score")
    score = _score(raw)
    if score is None:
        problems.append(f"valuation_score missing or not finite ({raw!r})")
    return ValuationView(str(rec.get("symbol", "")), as_of, str(rec.get("valuation_status")),
                         score, Trust.UNVERIFIED, not problems, tuple(problems))  # fmt: skip


@dataclass(frozen=True, slots=True)
class CurveView:
    sessions: tuple[date, ...]
    equity: tuple[float, ...]
    status: str
    warnings: tuple[str, ...]
    unverified_inputs_used: bool
    usable: bool
    problems: tuple[str, ...]


def from_phase7_result(obj: object, allow_unverified: bool = False) -> CurveView:
    problems: list[str] = []
    status = str(_value(getattr(obj, "status", "UNKNOWN")))
    if status != "OK":
        problems.append(f"back-test status {status}")
    sessions = tuple(getattr(obj, "sessions", ()) or ())
    equity: Sequence[object] = tuple(getattr(obj, "equity", ()) or ())
    if len(sessions) != len(equity) or len(equity) < 2:
        problems.append("sessions / equity missing or of different length")
    # R8-08: sessions must be real dates in strictly increasing order
    if not all(isinstance(s, date) and not isinstance(s, datetime) for s in sessions) or any(
            b <= a for a, b in pairwise(sessions)):  # fmt: skip
        problems.append("sessions must be dates in strictly increasing order")
    if not all(finite(x) and x > 0 for x in equity):  # type: ignore[operator]
        problems.append("equity curve contains non-positive or non-finite values")
    raw_flag = getattr(obj, "unverified_inputs_used", None)
    if not isinstance(raw_flag, bool):  # R8-08: a missing flag is not "verified"
        problems.append("unverified_inputs_used missing or not a bool")
    unverified = raw_flag is not False
    if unverified and not allow_unverified:
        problems.append("back-test used UNVERIFIED inputs (e.g. Phase 6 valuation)")
    warnings = tuple(str(w) for w in getattr(obj, "warnings", ()) or ())
    problems += [f"back-test warning makes the curve unreliable: {w}" for w in warnings
                 if w.startswith(UNRELIABLE_CURVE_WARNINGS)]  # fmt: skip
    eq = tuple(float(x) for x in equity) if not problems else ()  # type: ignore[arg-type]
    return CurveView(sessions, eq, status, warnings, unverified, not problems, tuple(problems))
