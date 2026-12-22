"""Signal confidence & data quality (Phase 5-G, `confidence-v1`).

Five components, reported separately (0..1 each) and never hidden behind one number:
1. completeness - share of the signal's required inputs that were available;
2. timeliness   - how fresh the newest data is relative to the signal's horizon;
3. source trust - feed type known, timestamps vendor-provided, mapping verified;
4. consistency  - agreement of the evidence (multi-period resonance, momentum agreement A,
                  regime alignment);
5. model        - capped while the model is UNVALIDATED (no historical calibration yet).

Status (worst applicable wins): INSUFFICIENT_DATA > STALE_DATA > NOT_COMPARABLE >
UNVERIFIED_SIGNAL. `OK` is unreachable until the model is validated (Phase 7). Unknown feed
types, unknown latency and non-comparable sources are never counted as confirming evidence.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from pqp.intelligence.types import DataContext, SignalStatus

VERSION = "confidence-v1"
UNVALIDATED_MODEL_CAP = 0.5  # model confidence while no backtest validation exists
MIN_COMPLETENESS = 0.6
FEED_TRUST = {"REALTIME": 1.0, "HISTORICAL": 0.9, "DELAYED": 0.7, "FROZEN": 0.5,
              "DELAYED_FROZEN": 0.4, "UNKNOWN": 0.3}  # fmt: skip


@dataclass(frozen=True, slots=True)
class SignalConfidence:
    completeness: float
    timeliness: float
    source_trust: float
    consistency: float
    model: float
    status: SignalStatus
    reasons: tuple[str, ...]
    version: str = VERSION

    @property
    def overall(self) -> float:
        """Geometric-style floor: the weakest component dominates (for display only)."""
        return min(self.completeness, self.timeliness, self.source_trust, self.consistency,
                   self.model)  # fmt: skip


def assess(now: datetime, ctx: DataContext, *, required: int, available: int,
           horizon: timedelta, consistency: float, model_confidence: float,
           model_validated: bool = False) -> SignalConfidence:  # fmt: skip
    reasons: list[str] = []
    completeness = available / required if required else 0.0
    if ctx.data_as_of is None:
        timeliness, age = 0.0, None
        reasons.append("data time unknown")
    else:
        age = now - ctx.data_as_of
        if age < timedelta(0):  # R5-07: data dated after `now` is a PIT / clock violation
            reasons.append(f"data time {ctx.data_as_of.isoformat()} after now: PIT violation")
            timeliness = 0.0
        else:
            timeliness = max(0.0, min(1.0, 1 - (age / horizon - 1))) if age > horizon else 1.0
    trust = FEED_TRUST.get(ctx.feed, 0.3)
    if ctx.timestamp_basis in ("RECEIVED", "UNKNOWN"):
        trust *= 0.7
        reasons.append("event time not vendor-provided: latency unknown")
    if ctx.timestamp_basis == "VENDOR_NAIVE_ASSUMED_UTC":
        trust *= 0.85
        reasons.append("vendor time zone assumed")
    if not ctx.mapping_verified:
        trust *= 0.8
        reasons.append("symbol mapping not verified")
    if ctx.feed == "UNKNOWN":
        reasons.append("feed type unknown (not treated as real time)")
    model = min(model_confidence, 1.0 if model_validated else UNVALIDATED_MODEL_CAP)
    if not model_validated:
        reasons.append("model UNVALIDATED: no historical calibration (Phase 7)")
    if completeness < MIN_COMPLETENESS:
        status = SignalStatus.INSUFFICIENT_DATA
        reasons.append(f"completeness {completeness:.0%} < {MIN_COMPLETENESS:.0%}")
    elif age is not None and age < timedelta(0):
        status = SignalStatus.INSUFFICIENT_DATA
    elif age is None or age > 2 * horizon:
        status = SignalStatus.STALE_DATA
        reasons.append(f"data age {age} beyond 2x horizon {horizon}")
    elif ctx.cross_source == "NOT_COMPARABLE":
        status = SignalStatus.NOT_COMPARABLE
        reasons.append("sources not comparable (feed / basis / currency differ)")
    elif not model_validated:
        status = SignalStatus.UNVERIFIED_SIGNAL
    else:
        status = SignalStatus.OK
    if ctx.cross_source == "DIVERGE":
        consistency *= 0.7
        reasons.append("sources diverge beyond tolerance")
    return SignalConfidence(round(completeness, 4), round(timeliness, 4), round(trust, 4),
                            round(max(0.0, min(1.0, consistency)), 4), round(model, 4), status,
                            tuple(reasons))  # fmt: skip
