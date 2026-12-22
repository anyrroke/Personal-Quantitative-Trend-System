"""Phase 5-A factor catalog consistency and parameter validation (SYNTHETIC scenarios).

Parameter validation here means: behaviour is sensible and stable on designed scenarios and
under small perturbations. It is NOT historical calibration (all parameters stay UNVALIDATED).
"""

from dataclasses import replace

import pytest

from pqp.core.enums import Interval
from pqp.factors.entry_safety import SUB_NAMES
from pqp.factors.momentum import FAMILY_FACTORS
from pqp.factors.params import ENTRY_SAFETY_V1, MOMENTUM_V1
from pqp.intelligence import catalog
from pqp.intelligence.mtf import analyse as mtf_analyse
from pqp.intelligence.regime import analyse
from pqp.intelligence.risk import RiskLevel, market_risk, stock_risk
from tests.unit.phase5.market_synthetic import build
from tests.unit.phase5.series_helpers import AS_OF, daily, zigzag


def test_catalog_consistent_with_code() -> None:
    assert catalog.check() == []


def test_catalog_covers_every_factor_and_subscore() -> None:
    names = catalog.by_name()
    for fs in FAMILY_FACTORS.values():
        for f in fs:
            assert f in names and names[f].status == "IMPLEMENTED"
    for s in SUB_NAMES:
        assert f"safety.{s}" in names


def test_catalog_marks_missing_and_deferred_honestly() -> None:
    names = catalog.by_name()
    assert names["options.momentum"].status == "MISSING"
    assert names["opportunity.valuation"].status == "MISSING"
    assert names["risk.portfolio"].status == "DEFERRED"
    assert all(e.calibration == "UNVALIDATED" for e in catalog.CATALOG)


def test_catalog_risk_components_match_code() -> None:
    s = market_risk(analyse(build("BULL").inp))
    produced = {(c.kind.lower(), c.name) for c in s.components}
    listed = {(e.family.split(".")[1], e.name.split(".")[2]) for e in catalog.CATALOG
              if e.name.startswith("risk.market.")}  # fmt: skip
    assert produced == listed
    d = daily(zigzag(300, 100, 0.002))
    st, _, _ = stock_risk("ZZSYN", AS_OF, mtf_analyse({Interval.D1: d}, AS_OF), d)
    produced_s = {(c.kind.lower(), c.name) for c in st.components}
    listed_s = {(e.family.split(".")[1], e.name.split(".")[2]) for e in catalog.CATALOG
                if e.name.startswith("risk.stock.")}  # fmt: skip
    assert produced_s == listed_s


def test_check_detects_drift() -> None:
    original = catalog.CATALOG
    try:
        catalog.CATALOG = original[1:]  # drop one momentum factor
        assert catalog.check()
    finally:
        catalog.CATALOG = original
    assert catalog.check() == []


def test_weights_sum_to_100() -> None:
    assert sum(ENTRY_SAFETY_V1.weights.values()) == 100.0
    assert sum(MOMENTUM_V1.family_weights.values()) == 100.0


# ---- parameter sensitivity ---------------------------------------------------------------------


@pytest.mark.parametrize("scale", [0.95, 1.0, 1.05])
@pytest.mark.parametrize("scenario,expect", [("BULL", (RiskLevel.R0,)),
                                             ("BEAR", (RiskLevel.R3, RiskLevel.R4))])  # fmt: skip
def test_market_level_robust_to_vix_perturbation(
    scale: float, scenario: str, expect: tuple[RiskLevel, ...]
) -> None:
    m = build(scenario).inp
    assert m.vix is not None
    vix = replace(m.vix, bars=tuple(replace(b, open=b.open * scale, high=b.high * scale,
                                            low=b.low * scale, close=b.close * scale)
                                    for b in m.vix.bars))  # fmt: skip
    assert market_risk(analyse(replace(m, vix=vix))).level in expect


@pytest.mark.parametrize("shift", [-0.2, 0.0, 0.2])
def test_market_level_robust_to_rate_level_shift(shift: float) -> None:
    m = build("BULL").inp
    rates = {k: [(d, x + shift) for d, x in v] if k != "DXY" else list(v)
             for k, v in m.rates.items()}  # fmt: skip
    assert market_risk(analyse(replace(m, rates=rates))).level is RiskLevel.R0
