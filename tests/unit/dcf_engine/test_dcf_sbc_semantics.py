"""Phase 6 review 2026-12-04: SBC policy x annual_dilution semantics (SYNTHETIC TEST DATA).
The engine cannot verify what the dilution path contains; the risky combinations are flagged
and no value changes because of a flag."""

from __future__ import annotations

import pytest

from pqp.valuation.dcf_engine.model import SBCPolicy
from pqp.valuation.dcf_engine.valuation import value_scenario
from tests.unit.dcf_engine.fixtures import BASE, scenario

E, D = SBCPolicy.EXPENSED_IN_EBIT, SBCPolicy.DILUTION_IN_SHARE_COUNT


@pytest.mark.parametrize(
    ("policy", "dilution", "flag"),
    [(E, 0.015, "SBC_DOUBLE_COUNT_UNVERIFIED"), (D, 0.0, "SBC_NOT_MODELLED"),
     (E, 0.0, None), (D, 0.015, None)],
)  # fmt: skip
def test_sbc_policy_dilution_combinations_are_flagged(
    policy: SBCPolicy, dilution: float, flag: str | None
) -> None:
    v = value_scenario(BASE, scenario(dilution=dilution, policy=policy))
    sbc = [f for f in v.flags if f.startswith("SBC_")]
    assert sbc == ([] if flag is None else [sbc[0]]) and (flag is None or sbc[0].startswith(flag))


def test_flag_never_changes_values() -> None:
    a = value_scenario(BASE, scenario(dilution=0.015, policy=E))
    b = value_scenario(BASE, scenario(dilution=0.015, policy=D))
    assert a.gordon is not None and b.gordon is not None
    assert a.gordon.intrinsic_value_per_share == b.gordon.intrinsic_value_per_share
    assert a.shares_diluted == b.shares_diluted


def test_synthetic_single_count_values_match_independent_computation() -> None:
    """Same synthetic company as evidence/phase6_sbc_dual_policy_check.py: SBC 3% of revenue,
    margin 17% after / 20% before SBC; SBC settled by +1.5% shares a year."""
    exp = value_scenario(BASE, scenario(margin=0.17, steady_margin=0.17, dilution=0.0, policy=E))
    dil = value_scenario(BASE, scenario(margin=0.20, steady_margin=0.20, dilution=0.015, policy=D))
    assert exp.gordon is not None and dil.gordon is not None
    assert exp.gordon.intrinsic_value_per_share == pytest.approx(26.186277, abs=1e-6)
    assert dil.gordon.intrinsic_value_per_share == pytest.approx(27.801828, abs=1e-6)
    assert dil.shares_diluted == pytest.approx(100 * 1.015**10)
    assert exp.shares_diluted == BASE.shares_outstanding
