"""crosscheck-v1 and street-v1 (TEST DATA only)."""

from datetime import UTC, date, datetime

import pytest

from pqp.core.financial_inputs import Consensus, Fact, Quote
from pqp.services.live_valuation import entry_for
from pqp.valuation.contract import point_in_time
from pqp.valuation.crosscheck import check
from pqp.valuation.dcf_inputs import build
from pqp.valuation.street import build as street
from tests.unit.phase6.test_dcf_inputs import MARKET, NOW, REV, facts

DAY = MARKET.price.on if MARKET.price else date(2026, 12, 21)
T = datetime(2026, 12, 21, 21, tzinfo=UTC)


def latest(metric: str, fs: list[Fact]) -> Fact:
    rows = [f for f in fs if f.metric == metric and f.period_start]
    return max(rows, key=lambda f: f.period_end)


def av(fs: list[Fact], revenue_factor: float = 1.0) -> list[Fact]:
    r, n = latest("revenue", fs), latest("net_income", fs)
    return [Fact("revenue", r.period_end, r.value * revenue_factor, T, T, None,
                 "alpha_vantage:totalRevenue"),
            Fact("net_income", n.period_end, n.value, T, T, None,
                 "alpha_vantage:netIncome")]  # fmt: skip


def test_matching_sources_pass_and_a_2pct_gap_blocks() -> None:
    fs = facts(REV)
    assert MARKET.price is not None
    same = [Quote(MARKET.price.value * 1.005, DAY, "yahoo:daily close", T)]
    ok = check(fs, MARKET.price, same, av(fs))
    assert not ok.blocking and {i.status for i in ok.items} == {"OK"} and len(ok.items) == 3
    bad = check(fs, MARKET.price, same, av(fs, 1.03))
    assert bad.blocking and "CROSSCHECK_DISAGREE:revenue FY2025-12-31" in bad.flags
    assert "3.0% > 2%" in bad.reasons[0]
    far = [Quote(MARKET.price.value * 1.1, DAY, "yahoo:daily close", T)]
    assert check(fs, MARKET.price, far, av(fs)).blocking


def test_other_sessions_and_missing_sources_are_not_checked_not_failed() -> None:
    fs = facts(REV)
    other_day = [Quote(1.0, date(2026, 12, 1), "yahoo:daily close", T)]
    c = check(fs, MARKET.price, other_day, [])
    assert not c.blocking and {i.status for i in c.items} == {"NOT_CHECKED"}


def test_a_disagreement_withholds_the_valuation() -> None:
    from pqp.core.financial_inputs import FinancialsBundle

    fs = facts(REV)
    b = FinancialsBundle("TST", T, tuple(fs), MARKET, crosscheck_facts=tuple(av(fs, 1.05)))
    e = entry_for(b, T)
    assert e.case is None and e.check is not None and e.check.blocking
    good = entry_for(FinancialsBundle("TST", T, tuple(fs), MARKET,
                                      crosscheck_facts=tuple(av(fs))), T)  # fmt: skip
    assert good.case is not None


def test_street_methods_median_and_verdict() -> None:
    fs = facts(REV)
    d = build("TST", fs, MARKET)
    view = point_in_time(d.input, NOW)
    base_rev = view.cur("revenue")
    assert base_rev is not None
    c = Consensus("yahoo", T, target_mean=40.0, target_median=42.0, target_low=30.0,
                  target_high=60.0, analysts=12, eps_current=2.0, eps_next=2.5,
                  eps_year_ago=1.8, revenue_current=base_rev * 1.2,
                  revenue_next=base_rev * 1.2 * 1.1, revenue_year_ago=base_rev)  # fmt: skip
    s = street(20.0, c, Quote(25.0, DAY, "yahoo:XLK.trailingPE", T),
               Quote(20.0, DAY, "yahoo:SPY.trailingPE", T), d, view, 15.0)  # fmt: skip
    m = {x.name: x for x in s.methods}
    assert m["analyst_target"].value == 42.0 and m["analyst_target"].confidence == "HIGH"
    assert m["forward_pe_sector"].value == pytest.approx(62.5)
    assert m["forward_pe_market"].value == pytest.approx(50.0)
    assert m["consensus_dcf"].value is not None
    assert m["consensus_dcf"].inputs["growth_y1"] == pytest.approx(0.2)
    vals = sorted(v for x in s.methods if (v := x.value) is not None)
    assert s.central == pytest.approx(vals[len(vals) // 2])
    assert s.verdict == "UNDERVALUED" and s.indicators["forward_pe"] == pytest.approx(8.0)


def test_street_refuses_what_it_cannot_support() -> None:
    d = build("TST", facts(REV), MARKET)
    view = point_in_time(d.input, NOW)
    c = Consensus("yahoo", T, eps_next=-1.0, revenue_current=2000.0, revenue_next=2200.0,
                  revenue_year_ago=999.0)  # base year does not match SEC  # fmt: skip
    s = street(20.0, c, None, None, d, view, None)
    m = {x.name: x for x in s.methods}
    assert m["forward_pe_market"].reason == "next-year consensus EPS <= 0"
    assert "base year" in (m["consensus_dcf"].reason or "")
    assert s.verdict == "INSUFFICIENT_DATA" and "STREET_FEWER_THAN_2_METHODS" in s.flags
    assert "NO_ANALYST_CONSENSUS" in street(20.0, None, None, None, d, view, 10.0).flags
