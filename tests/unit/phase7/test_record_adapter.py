"""Phase 7 reproducibility record and the Phase 6 valuation adapter (SYNTHETIC TEST DATA)."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from pqp.backtest.adapters import phase6_valuation_signals
from pqp.backtest.costs import CostModel
from pqp.backtest.engine import run_backtest
from pqp.backtest.record import LIMITATIONS, build_record
from pqp.backtest.types import PHASE6_REVIEW_STATUS, Trust
from pqp.backtest.validation import WalkForwardConfig, walk_forward
from tests.unit.phase7.fixtures import ZERO_COST, cfg, momentum_spec, sessions, world

RUN_AT = datetime(2026, 11, 22, 3, 0, tzinfo=UTC)
DAYS = sessions()


def test_record_contains_everything_needed_to_reproduce() -> None:
    spec, costs, c = momentum_spec(), CostModel(), cfg()
    w = world(n=4)
    r = run_backtest(spec, w, costs, c)
    wf = walk_forward(lambda p: momentum_spec(top=int(str(p["top"]))), [{"top": 1}, {"top": 2}], w,
                      costs, DAYS[0], DAYS[-1], WalkForwardConfig(200, 100, None, 153))  # fmt: skip
    rec = build_record(r, spec, costs, c, RUN_AT, "src-sha256:abc", wf, {"note": "x"})
    assert rec["strategy"]["fingerprint"] == spec.fingerprint()  # type: ignore[index]
    assert rec["strategy"]["snapshot"]["params"] == {"threshold": "-1.0", "top": "2"}  # type: ignore[index]
    assert rec["data"]["fingerprint"] == w.fingerprint()  # type: ignore[index]
    assert rec["run_as_of"] == RUN_AT.isoformat() and rec["code_version"] == "src-sha256:abc"
    assert rec["cost_model"]["slippage_bps"] == 5.0  # type: ignore[index]
    assert rec["execution"]["fill"] == "NEXT_OPEN"  # type: ignore[index]
    secs = rec["sections"]
    assert isinstance(secs, dict)
    assert set(secs) == {"1_historical_in_sample", "2_out_of_sample",
                         "3_statistical_significance", "4_data_completeness", "5_stability",
                         "6_future_uncertainty"}  # fmt: skip
    assert secs["4_data_completeness"]["pit_complete_share"] == 1.0
    assert "do not guarantee or predict" in secs["6_future_uncertainty"]
    assert rec["limitations"] == list(LIMITATIONS) and rec["calibration"] == "UNVALIDATED"


def test_record_is_deterministic_and_default_code_version() -> None:
    spec, c = momentum_spec(), cfg(DAYS[0], DAYS[200])
    a = build_record(run_backtest(spec, world(n=3), ZERO_COST, c), spec, ZERO_COST, c, RUN_AT)
    b = build_record(run_backtest(spec, world(n=3), ZERO_COST, c), spec, ZERO_COST, c, RUN_AT)
    assert a == b and str(a["code_version"]).startswith("pqp ")
    with pytest.raises(ValueError):
        naive = datetime(2026, 1, 1)  # noqa: DTZ001 - deliberately naive
        build_record(run_backtest(spec, world(n=3), ZERO_COST, c), spec, ZERO_COST, c, naive)


def test_strategy_fingerprint_tracks_any_change() -> None:
    s = momentum_spec()
    assert s.fingerprint() == momentum_spec().fingerprint()
    assert s.fingerprint() != replace(s, version="1.1").fingerprint()
    assert s.fingerprint() != momentum_spec(threshold=0.1).fingerprint()


def phase6_record(**kw: object) -> dict[str, object]:
    base: dict[str, object] = {
        "symbol": "ZZVAL", "as_of": "2025-03-01T22:00:00+00:00", "mode": "HISTORICAL",
        "version": "valuation-v1", "pit_status": "COMPLETE", "valuation_score": 62.0,
        "valuation_confidence": 0.5, "bubble_risk_score": 12.0, "overvaluation_score": None,
        "fundamentals_quality": 70.0,
    }  # fmt: skip
    base.update(kw)
    return base


def test_phase6_adapter_marks_everything_unverified() -> None:
    res = phase6_valuation_signals([phase6_record()], {"ZZVAL": 7})
    assert res.review_status == PHASE6_REVIEW_STATUS
    assert {s.name for s in res.signals} == {"valuation.valuation_score",
                                            "valuation.valuation_confidence",
                                            "valuation.bubble_risk_score",
                                            "valuation.fundamentals_quality"}  # fmt: skip
    for s in res.signals:
        assert s.trust is Trust.UNVERIFIED and s.source.startswith("phase6-valuation")
        assert s.instrument_id == 7 and s.known_at == datetime(2025, 3, 1, 22, tzinfo=UTC)


@pytest.mark.parametrize("bad,reason", [
    ({"mode": "CURRENT"}, "HISTORICAL"), ({"pit_status": "INCOMPLETE"}, "not COMPLETE"),
    ({"pit_status": "UNPROVEN"}, "not COMPLETE"), ({"symbol": "NOPE"}, "unknown symbol"),
    ({"as_of": "2025-03-01T22:00:00"}, "timezone"),
    ({"as_of": "garbage"}, "invalid as_of")])  # fmt: skip
def test_phase6_adapter_keeps_pit_standard(bad: dict[str, object], reason: str) -> None:
    res = phase6_valuation_signals([phase6_record(**bad)], {"ZZVAL": 7})
    assert not res.signals and reason in res.rejected[0][1]


def test_phase6_adapter_accepts_real_phase6_record_shape() -> None:
    """Interface check against the actual Phase 6 `backtest_record` output (Phase 6 itself is
    pending its second independent review, so its values only enter as UNVERIFIED)."""
    from pqp.valuation.report import backtest_record, build_report
    from tests.unit.phase6.fixtures import NORMAL, scenarios

    rec = backtest_record(build_report(NORMAL.view(), *scenarios()))
    res = phase6_valuation_signals([rec], {"ZZVAL": 1})
    assert res.signals and all(s.trust is Trust.UNVERIFIED for s in res.signals)
