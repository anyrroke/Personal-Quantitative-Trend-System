"""Phase 6 bubble & overvaluation detection (SYNTHETIC TEST DATA only).

Two-sided by design: high multiples are weighed against supporting evidence.
"""

from dataclasses import replace

import pytest

from pqp.core.enums import AssetType
from pqp.valuation.bubble import BubbleResult, SupportEvidence, bubble_analysis, overvaluation
from pqp.valuation.relative import peer_valuation
from pqp.valuation.scenarios import evaluate_set, margin_of_safety
from pqp.valuation.types import Status
from tests.unit.phase6.fixtures import NORMAL, Co, history, peers, scenarios

RICH = 300.0  # price giving PS ~ 25 on the default revenue


def comp(r: BubbleResult, name: str) -> float | None:
    return next(c.value for c in r.components if c.name == name)


def test_high_growth_high_valuation_is_tempered_by_support() -> None:
    fast = Co(revenue=(1000.0, 1400.0, 1960.0), op_margin=(0.25, 0.28, 0.30),
              ocf_pct=(0.25, 0.28, 0.32), price=RICH * 1.62, price_1y_ago=RICH * 1.3)  # fmt: skip
    slow = Co(revenue=(1000.0, 1010.0, 1020.0), op_margin=(0.08, 0.07, 0.06),
              ocf_pct=(0.10, 0.09, 0.08), price=RICH * 0.84, price_1y_ago=RICH * 0.5)  # fmt: skip
    bf, bs = bubble_analysis(fast.view()), bubble_analysis(slow.view())
    assert bf.status is bs.status is Status.OK
    assert bf.support > 0.5 > bs.support
    assert bf.bubble_risk_score < bs.bubble_risk_score  # type: ignore[operator]
    assert bs.band in ("HIGH", "EXTREME") and bf.band in ("LOW", "ELEVATED")
    assert any("high_growth" in c for c in bf.counter_evidence)


def test_high_pe_alone_is_not_a_bubble() -> None:
    quality = Co(revenue=(1000.0, 1300.0, 1690.0), op_margin=(0.30, 0.32, 0.35),
                 ocf_pct=(0.30, 0.33, 0.36), price=200.0, price_1y_ago=150.0)  # fmt: skip
    b = bubble_analysis(quality.view())
    assert comp(b, "pe_extreme") is not None and comp(b, "pe_extreme") > 0  # type: ignore[operator]
    assert b.band in ("LOW", "ELEVATED")


def test_rich_valuation_with_improving_fcf_has_counter_evidence() -> None:
    co = Co(revenue=(1000.0, 1150.0, 1320.0), ocf_pct=(0.08, 0.15, 0.25), price=RICH)
    b = bubble_analysis(co.view())
    assert comp(b, "fcf_improving") == 1.0 or comp(b, "fcf_improving") > 0.5  # type: ignore[operator]
    assert any("fcf_improving" in c for c in b.counter_evidence)
    assert "free cash flow stops improving" in b.invalidation_conditions


def test_multiple_expansion_with_stagnant_revenue() -> None:
    co = Co(revenue=(1000.0, 1000.0, 1000.0), price=RICH, price_1y_ago=RICH / 3)
    b = bubble_analysis(co.view())
    assert comp(b, "multiple_expansion") == 1.0
    assert comp(b, "valuation_vs_growth") == 1.0
    assert comp(b, "price_vs_fundamentals") == 1.0
    assert any("multiple stops expanding" in i for i in b.invalidation_conditions)


def test_price_diverging_from_improving_fundamentals() -> None:
    co = Co(revenue=(1000.0, 1100.0, 1210.0), price=100.0, price_1y_ago=40.0)
    b = bubble_analysis(co.view())
    assert comp(b, "price_vs_fundamentals") == pytest.approx(1.0)
    calm = bubble_analysis(replace(co, price_1y_ago=95.0).view())
    assert comp(calm, "price_vs_fundamentals") == 0.0


def test_missing_history_reported_not_assumed() -> None:
    b = bubble_analysis(NORMAL.view())
    assert comp(b, "historical_percentile") is None
    assert any(f.startswith("HISTORY_MISSING") for f in b.flags)
    rich_hist = replace(NORMAL, history=history("ps", [1.0 + 0.05 * i for i in range(30)]))
    b2 = bubble_analysis(rich_hist.view())
    assert comp(b2, "historical_percentile") == 1.0


def test_growth_deceleration_margin_and_fcf_deterioration() -> None:
    co = Co(revenue=(1000.0, 1500.0, 1560.0), op_margin=(0.25, 0.25, 0.12),
            ocf_pct=(0.30, 0.30, 0.04), price=RICH)  # fmt: skip
    b = bubble_analysis(co.view())
    assert comp(b, "growth_deceleration") > 0.9  # type: ignore[operator]
    assert comp(b, "margin_deterioration") == 1.0
    assert comp(b, "fcf_deterioration") == 1.0


def test_dilution_and_leverage() -> None:
    co = Co(shares=(100.0, 100.0, 112.0), diluted=(100.0, 100.0, 115.0), debt=5000.0, cash=0.0)
    b = bubble_analysis(co.view())
    assert comp(b, "dilution") == 1.0 and comp(b, "leverage") == 1.0


def test_qualitative_support_weighted_by_evidence_type() -> None:
    fact = SupportEvidence("LONG_TERM_CONTRACTS", 1.0, "CONFIRMED_FACT", "10-year contract")
    rumour = SupportEvidence("MOAT", 1.0, "MEDIA_REPORT", "said to be unbeatable")
    assert comp(bubble_analysis(NORMAL.view(), [fact]), "qualitative") == 1.0
    assert comp(bubble_analysis(NORMAL.view(), [rumour]), "qualitative") == pytest.approx(0.4)
    with pytest.raises(ValueError):
        SupportEvidence("HYPE", 1.0, "CONFIRMED_FACT", "x")
    with pytest.raises(ValueError):
        SupportEvidence("MOAT", 1.5, "CONFIRMED_FACT", "x")


def test_insufficient_coverage() -> None:
    v = NORMAL.view()
    bare = replace(v, current={"revenue": v.current["revenue"]}, previous={}, older={},
                   market={})  # fmt: skip
    b = bubble_analysis(bare)
    assert b.status is Status.INSUFFICIENT_DATA and b.bubble_risk_score is None
    assert b.coverage < 0.5


def test_not_applicable_for_index() -> None:
    assert bubble_analysis(replace(NORMAL, asset_type=AssetType.INDEX).view()).status is (
        Status.NOT_APPLICABLE)  # fmt: skip


def test_overvaluation_is_separate_from_bubble() -> None:
    v = replace(NORMAL, price=80.0).view()
    s = evaluate_set(v, *scenarios())
    ov = overvaluation(margin_of_safety(80.0, s), peer_valuation(v, peers()))
    assert ov.status is Status.OK and ov.score is not None and ov.score > 30
    assert ov.premium_to_base is not None and ov.premium_to_base > 0
    b = bubble_analysis(v)
    assert b.bubble_risk_score != ov.score


def test_no_support_data_is_flagged() -> None:
    v = NORMAL.view()
    no_sup = replace(v, current={k: x for k, x in v.current.items()
                                 if k not in ("revenue", "operating_income", "ebit",
                                              "free_cash_flow", "operating_cash_flow")},
                     previous={}, older={})  # fmt: skip
    b = bubble_analysis(no_sup)
    assert any(f.startswith("NO_SUPPORT_DATA") for f in b.flags) and b.support == 0.0
    assert all(c.value is None for c in b.components if c.side == "SUPPORT")


def test_counter_evidence_actually_reduces_bubble_risk() -> None:
    """Same company, same risk components: confirmed supporting evidence must lower the score
    (two-sided analysis), following score = 100 * raw * (1 - 0.5 * support)."""
    rich = replace(NORMAL, price=RICH, price_1y_ago=RICH / 2)
    plain = bubble_analysis(rich.view())
    fact = SupportEvidence("REVENUE_VISIBILITY", 1.0, "CONFIRMED_FACT", "multi-year backlog")
    backed = bubble_analysis(rich.view(), [fact])
    assert plain.raw_risk == backed.raw_risk and backed.support > plain.support
    assert backed.bubble_risk_score < plain.bubble_risk_score  # type: ignore[operator]
    for b in (plain, backed):
        assert b.raw_risk is not None
        assert b.bubble_risk_score == pytest.approx(100 * b.raw_risk * (1 - 0.5 * b.support),
                                                    abs=0.01)  # fmt: skip
