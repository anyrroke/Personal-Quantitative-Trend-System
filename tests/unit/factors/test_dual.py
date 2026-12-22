"""Step 6: dual score and quadrants (synthetic test data)."""

from dataclasses import fields, replace

import pytest

from pqp.core.enums import AssetType, Interval
from pqp.factors import evaluate, quadrant
from pqp.factors.dual import NO_ADVICE
from pqp.factors.types import ConfidenceLevel, DualScore, MomentumResult, Quadrant, SafetyResult
from tests.unit.factors.synthetic import AS_OF, instrument_series, make_input


@pytest.fixture(scope="module")
def dual() -> DualScore:
    inst = instrument_series(drift=0.003, vol=0.008)
    market = instrument_series(drift=0.0004, seed=77, symbol="ZZMKT", asset_type=AssetType.ETF)
    return evaluate(make_input(inst, AS_OF, market=market))


def with_scores(
    d: DualScore, m: float | None, s: float | None
) -> tuple[MomentumResult, SafetyResult]:
    ml = ConfidenceLevel.HIGH if m is not None else ConfidenceLevel.INSUFFICIENT
    sl = ConfidenceLevel.HIGH if s is not None else ConfidenceLevel.INSUFFICIENT
    return (replace(d.momentum, score=m, confidence_level=ml),
            replace(d.entry_safety, score=s, confidence_level=sl))  # fmt: skip


@pytest.mark.parametrize(("m", "s", "expected"), [
    (60.0, 60.0, Quadrant.HIGH_MOMENTUM_HIGH_SAFETY),
    (60.0, 40.0, Quadrant.HIGH_MOMENTUM_LOW_SAFETY),
    (40.0, 60.0, Quadrant.LOW_MOMENTUM_HIGH_SAFETY),
    (40.0, 40.0, Quadrant.LOW_MOMENTUM_LOW_SAFETY),
    (59.99, 80.0, Quadrant.MIXED),
    (80.0, 40.01, Quadrant.MIXED),
    (40.01, 59.99, Quadrant.MIXED),
    (None, 70.0, Quadrant.INSUFFICIENT_DATA),
    (70.0, None, Quadrant.INSUFFICIENT_DATA),
    (None, None, Quadrant.INSUFFICIENT_DATA),
])  # fmt: skip
def test_quadrant_boundaries(dual: DualScore, m: float | None, s: float | None,
                             expected: Quadrant) -> None:  # fmt: skip
    assert quadrant(*with_scores(dual, m, s)) is expected


def test_dual_output_is_independent_and_carries_traceability(dual: DualScore) -> None:
    assert dual.momentum.score is not None and dual.entry_safety.score is not None
    assert NO_ADVICE in dual.notes
    names = {f.name for f in fields(DualScore)}
    assert not names & {"buy", "sell", "position", "recommendation", "combined", "average"}
    assert dual.calendar.package == "pandas-market-calendars" and dual.calendar.version
    assert len(dual.calendar.sessions_sha256) == 64 and dual.input_digest.startswith("sha256:")
    assert dual.momentum.calibration == dual.entry_safety.calibration == "UNVALIDATED"


def test_dual_is_deterministic(dual: DualScore) -> None:
    inst = instrument_series(drift=0.003, vol=0.008)
    market = instrument_series(drift=0.0004, seed=77, symbol="ZZMKT", asset_type=AssetType.ETF)
    assert evaluate(make_input(inst, AS_OF, market=market)) == dual


def test_safety_ignores_momentum_only_inputs() -> None:
    """Intraday series feed Momentum only; Entry Safety is unchanged without them (except the
    optional 1h RSI component)."""
    inst = instrument_series(drift=0.003, vol=0.008)
    no_fast = {k: v for k, v in inst.items() if k not in (Interval.M5, Interval.M15)}
    a = evaluate(make_input(inst, AS_OF)).entry_safety
    b = evaluate(make_input(no_fast, AS_OF)).entry_safety
    assert a == b
