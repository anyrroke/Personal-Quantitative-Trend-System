"""Central status mapping: a lower-layer status is kept or worsened, never improved."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime

import pytest

from pqp.backtest.types import Status as P7Status
from pqp.factors.types import FactorStatus
from pqp.intelligence.types import SignalStatus
from pqp.portfolio.types import Status as P8Status
from pqp.services.result import (
    STATUS_ORDER,
    ContractStatus,
    ServiceResult,
    Trust,
    worst_of,
    worst_trust,
)
from pqp.services.status_map import (
    STATUS_TABLE,
    VALUATION_IN_DECISIONS,
    VALUATION_TRUST,
    aggregate,
    map_status,
    map_trust,
)
from pqp.valuation.dcf_engine.model import CalcStatus
from pqp.valuation.types import PitStatus, ValuationStatus
from pqp.valuation.types import Status as P6Status

OK = ContractStatus.OK
ENTRIES = [(v, k, s) for v, table in STATUS_TABLE.items() for k, s in table.items()]
# values that genuinely mean "OK" in their own vocabulary (the only ones allowed to map to OK)
OK_LIKE = {
    ("phase5.signal", "OK"),
    ("phase5.risk", "OK"),
    ("phase5.observation", "OK"),
    ("factors.factor", "OK"),
    ("factors.safety_data", "OK"),
    ("phase6.status", "OK"),
    ("phase6.pit", "COMPLETE"),
    ("phase6.dcf_calc", "OK"),
    ("phase6.dcf_data", "PIT_COMPLETE"),
    ("phase7.status", "OK"),
    ("phase8.status", "OK"),
    ("phase6.valuation_status", "UNDERVALUED"),
    ("phase6.valuation_status", "FAIRLY_VALUED"),
    ("phase6.valuation_status", "OVERVALUED"),
    ("phase6.valuation_status", "SEVERELY_OVERVALUED"),
    ("phase8.limit", "WITHIN"),
    ("phase8.limit", "NEAR"),
    ("phase8.limit", "BREACH"),
}
NON_OK = [(v, k, s) for v, k, s in ENTRIES if (v, k) not in OK_LIKE]
NEVER_OK_WORDS = (
    "UNVERIFIED",
    "INVALID",
    "STALE",
    "INSUFFICIENT",
    "MISSING",
    "PARTIAL",
    "NOT_",
    "DEFERRED",
    "UNKNOWN",
    "UNPROVEN",
    "INCOMPLETE",
    "VIOLATION",
    "GAPPY",
    "DEGENERATE",
)


def test_every_engine_vocabulary_is_covered_completely() -> None:
    expected = {
        "phase5.signal": {s.value for s in SignalStatus},
        "factors.factor": {s.value for s in FactorStatus},
        "phase6.status": {s.value for s in P6Status},
        "phase6.valuation_status": {s.value for s in ValuationStatus},
        "phase6.pit": {s.value for s in PitStatus},
        "phase6.dcf_calc": {s.value for s in CalcStatus},
        "phase7.status": {s.value for s in P7Status},
        "phase8.status": {s.value for s in P8Status},
    }
    for vocab, values in expected.items():
        assert set(STATUS_TABLE[vocab]) == values, vocab


@pytest.mark.parametrize(("vocab", "value", "mapped"), ENTRIES)
def test_only_ok_values_map_to_ok(vocab: str, value: str, mapped: ContractStatus) -> None:
    if (vocab, value) in OK_LIKE:
        assert mapped is OK
    else:
        assert mapped is not OK, (vocab, value)
    if any(w in value for w in NEVER_OK_WORDS):
        assert mapped is not OK


@pytest.mark.parametrize(("vocab", "value", "mapped"), NON_OK)
def test_non_ok_status_survives_aggregation_with_any_number_of_ok_parts(
    vocab: str, value: str, mapped: ContractStatus
) -> None:
    for n_ok in (0, 1, 5):
        parts = [(vocab, value)] + [("phase8.status", "OK")] * n_ok
        for perm in set(itertools.permutations(parts)):
            assert aggregate(*perm) is mapped
    # wrapping into a result and worsening by OK never improves it
    r: ServiceResult[None] = ServiceResult(mapped)
    assert r.worsened(OK).status is mapped


@pytest.mark.parametrize("vocab", sorted(STATUS_TABLE))
def test_unknown_values_fail_closed(vocab: str) -> None:
    assert map_status(vocab, "SOMETHING_NEW") is ContractStatus.INVALID_INPUT
    assert map_status(vocab, "") is ContractStatus.INVALID_INPUT


def test_specific_mappings() -> None:
    assert map_status("phase5.signal", SignalStatus.UNVERIFIED_SIGNAL) is ContractStatus.PARTIAL
    assert map_status("phase5.signal", SignalStatus.STALE_DATA) is ContractStatus.STALE
    assert map_status("phase5.risk", "DEFERRED") is ContractStatus.INSUFFICIENT_DATA
    assert map_status("phase6.dcf_data", "PIT_VIOLATION") is ContractStatus.INVALID_INPUT
    assert map_status("phase7.status", P7Status.PARTIAL) is ContractStatus.PARTIAL
    assert map_status("phase8.status", P8Status.NOT_COMPARABLE) is ContractStatus.NOT_COMPARABLE


@pytest.mark.parametrize(("a", "b"), list(itertools.product(STATUS_ORDER, repeat=2)))
def test_worst_of_is_the_maximum_and_never_improves(a: ContractStatus, b: ContractStatus) -> None:
    w = worst_of(a, b)
    assert STATUS_ORDER.index(w) == max(STATUS_ORDER.index(a), STATUS_ORDER.index(b))
    assert STATUS_ORDER.index(ServiceResult(a).worsened(b).status) >= STATUS_ORDER.index(a)


def test_empty_aggregation_is_insufficient_not_ok() -> None:
    assert worst_of() is ContractStatus.INSUFFICIENT_DATA
    assert aggregate() is ContractStatus.INSUFFICIENT_DATA


@pytest.mark.parametrize("status", STATUS_ORDER)
def test_unverified_result_is_never_ok(status: ContractStatus) -> None:
    r: ServiceResult[int] = ServiceResult(status, 1, Trust.UNVERIFIED)
    assert r.status is not OK
    assert r.trust is Trust.UNVERIFIED
    assert STATUS_ORDER.index(r.status) >= STATUS_ORDER.index(status)


def test_trust_mapping() -> None:
    assert map_trust("phase5.signal", SignalStatus.UNVERIFIED_SIGNAL) is Trust.UNVERIFIED
    assert map_trust("phase5.signal", SignalStatus.OK) is Trust.VERIFIED
    assert map_trust("trust", "VERIFIED") is Trust.VERIFIED
    for other in ("UNVERIFIED", "verified", "", "MAYBE"):
        assert map_trust("trust", other) is Trust.UNVERIFIED  # fail closed
    assert worst_trust(Trust.VERIFIED, Trust.UNVERIFIED) is Trust.UNVERIFIED
    assert worst_trust() is Trust.VERIFIED


def test_valuation_is_always_unverified_and_disabled() -> None:
    assert VALUATION_TRUST is Trust.UNVERIFIED
    assert VALUATION_IN_DECISIONS == "DISABLED"
    r: ServiceResult[None] = ServiceResult(OK, None, VALUATION_TRUST)
    assert r.status is ContractStatus.PARTIAL


def test_naive_timestamps_are_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        ServiceResult(OK, as_of=datetime(2026, 1, 1))  # noqa: DTZ001
    assert ServiceResult(OK, as_of=datetime(2026, 1, 1, tzinfo=UTC)).as_of is not None
