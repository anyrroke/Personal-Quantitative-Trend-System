"""Phase 6 review 2026-12-02: V-21e (overflowed method dispersion) and V-21f (unchecked
agreement factor) - both would let a non-finite value sit in an OK result (SYNTHETIC data)."""

import math

import pytest

from pqp.valuation.report import build_report, model_agreement
from pqp.valuation.scenarios import evaluate, evaluate_set
from pqp.valuation.types import NON_FINITE, Status, finite
from tests.unit.phase6.fixtures import NORMAL, scenarios


def test_v21e_overflowed_dispersion_is_not_assessable_not_inf() -> None:
    a = model_agreement({"a": 1e-300, "b": 1e-300, "c": 1.7e308}, 10.0)
    assert a.dispersion is None and a.agreement == 0.0 and a.disagreement is True
    assert a.note.startswith(NON_FINITE)


def test_v21e_normal_dispersion_unchanged() -> None:
    a = model_agreement({"a": 90.0, "b": 100.0, "c": 110.0}, 100.0)
    assert a.dispersion == pytest.approx(0.2) and a.agreement == pytest.approx(0.8)
    assert a.disagreement is False and a.direction_conflict is True


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf, -0.1, 1.5])
def test_v21f_agreement_factor_is_validated(bad: float) -> None:
    v = NORMAL.view()
    with pytest.raises(ValueError, match="agreement"):
        evaluate(v, scenarios()[1], bad)
    with pytest.raises(ValueError, match="agreement"):
        evaluate_set(v, *scenarios(), agreement=bad)


def test_v21f_valid_agreement_and_report_stay_finite() -> None:
    r = evaluate(NORMAL.view(), scenarios()[1], 0.5)
    assert r.status is Status.OK and r.confidence <= 0.5 and finite(r.confidence)
    rep = build_report(NORMAL.view(), *scenarios())
    assert rep.status is Status.OK and finite(rep.agreement.agreement)
