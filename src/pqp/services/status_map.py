"""THE single mapping from every Phase 5-8 status vocabulary to the API contract statuses.

Rules (tested exhaustively in tests/unit/phase9/test_status_map.py):
* a lower-layer status is kept or WORSENED, never improved: only a value that already means
  "OK" maps to OK; UNVERIFIED / STALE / INSUFFICIENT_DATA / INVALID_INPUT never become OK;
* an unknown vocabulary value fails closed (INVALID_INPUT), it is never treated as OK;
* trust is separate from status: a value marked UNVERIFIED maps to trust UNVERIFIED, and an
  UNVERIFIED result is at best PARTIAL (`ServiceResult` enforces it);
* Phase 6 valuation is ALWAYS trust UNVERIFIED and is never used in decisions
  (`VALUATION_IN_DECISIONS = DISABLED`; no API parameter can change that).
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from types import MappingProxyType

from pqp.services.result import ContractStatus, Trust, worst_of

OK = ContractStatus.OK
PARTIAL = ContractStatus.PARTIAL
STALE = ContractStatus.STALE
INSUFFICIENT = ContractStatus.INSUFFICIENT_DATA
NOT_COMPARABLE = ContractStatus.NOT_COMPARABLE
INVALID = ContractStatus.INVALID_INPUT

VALUATION_TRUST = Trust.UNVERIFIED  # Phase 6 is pending its second independent review
VALUATION_IN_DECISIONS = "DISABLED"  # fixed: not a parameter, not configurable via the API


def _t(m: Mapping[str, ContractStatus]) -> Mapping[str, ContractStatus]:
    return MappingProxyType(dict(m))


STATUS_TABLE: Mapping[str, Mapping[str, ContractStatus]] = MappingProxyType(
    {
        # Phase 5 intelligence: SignalStatus (opportunities)
        "phase5.signal": _t(
            {
                "OK": OK,
                "UNVERIFIED_SIGNAL": PARTIAL,
                "NOT_COMPARABLE": NOT_COMPARABLE,
                "STALE_DATA": STALE,
                "INSUFFICIENT_DATA": INSUFFICIENT,
            }
        ),
        # Phase 5 RiskScore.status (market / stock / portfolio stub)
        "phase5.risk": _t({"OK": OK, "INSUFFICIENT_DATA": INSUFFICIENT, "DEFERRED": INSUFFICIENT}),
        # Phase 5 regime Observation.status and MTF PeriodPattern.status
        "phase5.observation": _t(
            {
                "OK": OK,
                "MISSING": INSUFFICIENT,
                "STALE": STALE,
                "INSUFFICIENT_HISTORY": INSUFFICIENT,
            }
        ),
        # P1 factor library: FactorStatus of a single factor
        "factors.factor": _t(
            {
                "OK": OK,
                "NOT_APPLICABLE": PARTIAL,
                "MISSING": INSUFFICIENT,
                "STALE": STALE,
                "INSUFFICIENT_HISTORY": INSUFFICIENT,
                "BASIS_INVALID": INVALID,
                "GAPPY": PARTIAL,
                "DEGENERATE": PARTIAL,
            }
        ),
        # P1 factor library: SafetyResult.data_status (R5-06)
        "factors.safety_data": _t(
            {"OK": OK, "STALE": STALE, "INSUFFICIENT_DATA": INSUFFICIENT, "INVALID_INPUT": INVALID}
        ),
        # Phase 6 valuation Status
        "phase6.status": _t(
            {
                "OK": OK,
                "MISSING": INSUFFICIENT,
                "NOT_APPLICABLE": NOT_COMPARABLE,
                "NOT_COMPARABLE": NOT_COMPARABLE,
                "INVALID_INPUT": INVALID,
                "INSUFFICIENT_DATA": INSUFFICIENT,
                "NOT_MEANINGFUL": INVALID,
            }
        ),
        # Phase 6 ValuationStatus (the verdict itself is data; only INSUFFICIENT_DATA is a status)
        "phase6.valuation_status": _t(
            {
                "UNDERVALUED": OK,
                "FAIRLY_VALUED": OK,
                "OVERVALUED": OK,
                "SEVERELY_OVERVALUED": OK,
                "INSUFFICIENT_DATA": INSUFFICIENT,
            }
        ),
        # Phase 6 PitStatus
        "phase6.pit": _t({"COMPLETE": OK, "INCOMPLETE": PARTIAL, "UNPROVEN": PARTIAL}),
        # Phase 6 DCF engine CalcStatus and data_status
        "phase6.dcf_calc": _t(
            {
                "OK": OK,
                "PARTIAL": PARTIAL,
                "MISSING": INSUFFICIENT,
                "NOT_MEANINGFUL": INVALID,
                "INVALID_INPUT": INVALID,
            }
        ),
        "phase6.dcf_data": _t(
            {
                "PIT_COMPLETE": OK,
                "PIT_UNPROVEN": PARTIAL,
                "PIT_VIOLATION": INVALID,
                "DATA_INVALID": INVALID,
            }
        ),
        # Phase 7 back-test Status
        "phase7.status": _t(
            {
                "OK": OK,
                "PARTIAL": PARTIAL,
                "INSUFFICIENT_DATA": INSUFFICIENT,
                "INVALID_INPUT": INVALID,
            }
        ),
        # Phase 8 portfolio Status
        "phase8.status": _t(
            {
                "OK": OK,
                "PARTIAL": PARTIAL,
                "INSUFFICIENT_DATA": INSUFFICIENT,
                "NOT_COMPARABLE": NOT_COMPARABLE,
                "INVALID_INPUT": INVALID,
            }
        ),
        # Phase 8 LimitCheck.status (a BREACH is a finding, not a data problem; UNKNOWN is missing)
        "phase8.limit": _t({"WITHIN": OK, "NEAR": OK, "BREACH": OK, "UNKNOWN": INSUFFICIENT}),
    }
)

# values that also make the result UNVERIFIED (trust), whatever their status mapping
UNVERIFIED_VALUES: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "phase5.signal": frozenset({"UNVERIFIED_SIGNAL"}),
        "trust": frozenset({"UNVERIFIED"}),
    }
)


def _text(value: object) -> str:
    return str(value.value) if isinstance(value, Enum) else str(value)


def map_status(vocabulary: str, value: object) -> ContractStatus:
    """Contract status of one lower-layer status value. Unknown values fail closed."""
    table = STATUS_TABLE[vocabulary]  # an unknown vocabulary is a programming error
    return table.get(_text(value), INVALID)


def map_trust(vocabulary: str, value: object) -> Trust:
    """Trust implied by a lower-layer value. For the 'trust' vocabulary anything other than
    exactly VERIFIED is UNVERIFIED (fail closed)."""
    text = _text(value)
    if vocabulary == "trust":
        return Trust.VERIFIED if text == "VERIFIED" else Trust.UNVERIFIED
    return (
        Trust.UNVERIFIED
        if text in UNVERIFIED_VALUES.get(vocabulary, frozenset())
        else (Trust.VERIFIED)
    )


def aggregate(*pairs: tuple[str, object]) -> ContractStatus:
    """Worst contract status of several (vocabulary, value) pairs."""
    return worst_of(*(map_status(v, x) for v, x in pairs)) if pairs else INSUFFICIENT
