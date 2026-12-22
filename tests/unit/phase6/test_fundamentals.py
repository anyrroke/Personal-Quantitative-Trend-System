"""fundamentals-v1: value anchors + trend from SEC facts (TEST DATA only)."""

from datetime import UTC, date, datetime

import pytest

from pqp.core.financial_inputs import Fact, MarketInputs, Quote
from pqp.valuation.fundamentals import build
from tests.unit.phase6.test_dcf_inputs import facts

T0 = datetime(2026, 12, 21, 21, tzinfo=UTC)
PRICE = MarketInputs(price=Quote(20.0, date(2026, 12, 21), "test", T0))
REV = {2024: 1000.0, 2025: 1100.0, 2026: 1210.0}


def with_liabilities(fs: list[Fact], value: float = 500.0) -> list[Fact]:
    last = max(f.period_end for f in fs)
    pub = max(f.published_at for f in fs)
    return [*fs, Fact("total_liabilities", last, value, pub, pub, None, "us-gaap:Liabilities")]


def test_anchors_trend_and_implied_growth() -> None:
    f = build(with_liabilities(facts(REV)), PRICE, wacc=0.10, tax_rate=0.20)
    a = {x.name: x for x in f.anchors}
    assert f.shares == 100.0 and "SHARES_FROM_WEIGHTED_DILUTED" in f.flags
    assert a["ncav"].per_share == pytest.approx((605.0 - 500.0) / 100)
    assert a["book"].per_share == pytest.approx(12.10)
    assert a["tangible_book"].per_share == pytest.approx(12.10)
    assert "GOODWILL_INTANGIBLES_NOT_REPORTED" in f.flags
    epv = ((242.0 + 220.0 + 200.0) / 3 * 0.8 / 0.10 + 50.0 - 100.0) / 100
    assert a["epv"].per_share == pytest.approx(epv)
    assert f.growth_premium == pytest.approx(20.0 - epv)
    ev, fcf = 2000.0 + 100.0 - 50.0, 1210.0 * 0.19
    assert f.implied_growth == pytest.approx((ev * 0.10 - fcf) / (ev + fcf))
    t = f.trend[0]
    assert t["period_end"] == "2025-12-31" and t["revenue_growth"] == pytest.approx(0.1)
    assert t["operating_margin"] == pytest.approx(0.2) and t["fcf_margin"] == pytest.approx(0.19)
    assert t["roe"] == pytest.approx(round(1210 * 0.16 / ((1210 + 1100) / 2), 4))
    assert len(f.trend) == 3 and f.trend[-1]["revenue_growth"] is None  # no year before


def test_missing_inputs_leave_the_anchor_empty_with_a_reason() -> None:
    f = build(facts(REV, debt=None), PRICE, wacc=None, tax_rate=0.2)
    a = {x.name: x for x in f.anchors}
    assert a["ncav"].per_share is None and "total liabilities" in (a["ncav"].reason or "")
    assert a["epv"].per_share is None and a["epv"].reason
    assert f.growth_premium is None and f.implied_growth is None
    assert "IMPLIED_GROWTH_INPUTS_MISSING" in f.flags


def test_cover_page_shares_win_and_no_filings_is_flagged() -> None:
    pub = datetime(2026, 11, 1, tzinfo=UTC)
    cover = Fact("shares_outstanding", date(2026, 10, 15), 200.0, pub, pub, None, "dei")
    m = MarketInputs(price=PRICE.price, shares_outstanding=cover)
    f = build(facts(REV), m, wacc=0.1, tax_rate=0.2)
    assert f.shares == 200.0 and f.shares_source == "cover page (dei)"
    assert build([], m, wacc=0.1, tax_rate=0.2).flags == ("NO_ANNUAL_FILINGS",)


def test_negative_fcf_gives_no_implied_growth() -> None:
    f = build(facts(REV, capex_pct=0.5), PRICE, wacc=0.1, tax_rate=0.2)
    assert f.implied_growth is None and "IMPLIED_GROWTH_NEGATIVE_FCF" in f.flags


def test_debt_free_rule_is_shared_with_dcf_inputs() -> None:
    """PLTR: no debt tag for 2+ years -> total debt 0 (flagged), so EPV and implied growth exist."""
    f = build(with_liabilities(facts(REV, debt=None)), PRICE, wacc=0.10, tax_rate=0.20)
    assert "DEBT_ZERO_NO_DEBT_TAG_EVER" in f.flags
    assert {a.name: a for a in f.anchors}["epv"].per_share is not None
    assert f.implied_growth is not None
