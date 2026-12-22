"""dcf-input-v1: financial facts -> ValuationInput + Bear / Base / Bull (TEST DATA only)."""

from datetime import UTC, date, datetime, timedelta

import pytest

from pqp.valuation.contract import point_in_time
from pqp.valuation.dcf_inputs import (
    ERP,
    Fact,
    MarketInputs,
    Quote,
    annual_rows,
    beta_from_closes,
    build,
    financial_sic,
    operating_wc,
    price_near,
    total_debt,
)
from pqp.valuation.report import build_report

NOW = datetime(2026, 12, 22, tzinfo=UTC)


def fy(year: int) -> tuple[date, date]:
    return date(year - 1, 1, 1), date(year - 1, 12, 31)


def facts(revenues: dict[int, float], *, margin: float = 0.2, debt: float | None = 100.0,
          stb: float | None = None, capex_pct: float = 0.05,
          da_pct: float = 0.04) -> list[Fact]:  # fmt: skip
    out: list[Fact] = []
    for year, rev in revenues.items():
        start, end = fy(year)
        pub = datetime(end.year, 2, 1, tzinfo=UTC) + timedelta(days=366)

        def flow(m: str, v: float, s: date = start, e: date = end, p: datetime = pub) -> Fact:
            return Fact(m, e, v, p, p, s, f"us-gaap:{m}")

        def inst(m: str, v: float, e: date = end, p: datetime = pub) -> Fact:
            return Fact(m, e, v, p, p, None, f"us-gaap:{m}")

        out += [flow("revenue", rev), flow("operating_income", rev * margin),
                flow("net_income", rev * margin * 0.8), flow("eps_diluted", rev * margin / 100),
                flow("operating_cash_flow", rev * (margin + da_pct)),
                flow("capex", rev * capex_pct), flow("depreciation_amortization", rev * da_pct),
                flow("pretax_income", rev * margin), flow("income_tax_expense", rev * margin * 0.2),
                flow("interest_expense", 5.0), flow("weighted_shares_diluted", 100.0),
                inst("cash_and_equivalents", 50.0), inst("current_assets", rev * 0.5),
                inst("current_liabilities", rev * 0.3),
                inst("stockholders_equity", rev)]  # fmt: skip
        if debt is not None:
            out.append(inst("long_term_debt", debt))
        if stb is not None:
            out.append(inst("short_term_borrowings", stb))
    return out


T0 = datetime(2026, 12, 21, 21, tzinfo=UTC)  # when the test inputs were "received"
MARKET = MarketInputs(
    Quote(30.0, date(2026, 12, 21), "test", T0),
    Quote(25.0, date(2025, 12, 19), "test", T0),
    Quote(0.04, date(2026, 12, 19), "test", T0),
    Quote(1.2, date(2026, 12, 21), "test", T0),
)
REV = {2023: 1000.0, 2024: 1100.0, 2025: 1210.0, 2026: 1331.0}


def test_annual_rows_take_the_restated_value_and_skip_quarters() -> None:
    rows = facts(REV)
    s, e = fy(2026)
    late = datetime(2027, 6, 1, tzinfo=UTC)
    rows += [
        Fact("revenue", e, 1400.0, late, late, s),  # restated in a later filing
        Fact("revenue", e, 300.0, late, late, date(2025, 10, 1)),
    ]  # a quarter: ignored
    table = annual_rows(rows)
    assert [end.year for end, _ in table] == [2025, 2024, 2023, 2022]
    assert table[0][1]["revenue"].value == 1400.0


def test_assumptions_follow_dcf_input_v1() -> None:
    d = build("TST", facts(REV), MARKET)
    a = {x.name: x for x in d.assumptions}
    assert a["revenue_growth_y1_2"].base == pytest.approx(0.10)
    assert a["revenue_growth_y1_2"].bear == pytest.approx(0.05)
    assert a["revenue_growth_y1_2"].bull == pytest.approx(0.15)
    assert a["operating_margin"].base == pytest.approx(0.2)
    assert a["tax_rate"].base == pytest.approx(0.2)
    assert a["terminal_growth"].base == pytest.approx(0.03)  # min(DGS10 4 %, 3 %)
    ke = 0.04 + 1.2 * ERP
    equity, debt = 30.0 * 100, 100.0
    kd = 5.0 / debt
    want = equity / (equity + debt) * ke + debt / (equity + debt) * kd * 0.8
    assert a["wacc"].base == pytest.approx(want)
    assert a["wacc"].bear == pytest.approx(want + 0.01)
    assert d.base.dcf is not None and len(d.base.dcf.revenue_growth) == 5
    assert d.base.dcf.revenue_growth[-1] == pytest.approx(0.03)  # converges to terminal growth
    assert "SHORT_TERM_BORROWINGS_NOT_REPORTED" in d.flags


def test_engine_gives_three_fair_values_on_clean_data() -> None:
    d = build("TST", facts(REV), MARKET)
    r = build_report(point_in_time(d.input, NOW), d.bear, d.base, d.bull, ())
    s = r.scenarios
    assert s.bear.fair_value is not None and s.bull.fair_value is not None
    assert s.bear.fair_value <= s.base.fair_value <= s.bull.fair_value  # type: ignore[operator]
    assert r.valuation_score is not None


def test_a_company_that_never_reported_debt_is_debt_free_and_flagged() -> None:
    d = build("NOD", facts(REV, debt=None), MARKET)
    debt = d.input.periods[0].values["total_debt"]
    assert debt.value == 0.0 and debt.vintage == "debt-v1z: no debt tag since any filing"
    assert "DEBT_ZERO_NO_DEBT_TAG_EVER" in d.flags and d.base.dcf is not None


def test_debt_repaid_long_ago_counts_as_zero_but_a_recent_gap_does_not() -> None:
    rows = [
        f for f in facts(REV) if not (f.metric == "long_term_debt" and f.period_end.year > 2022)
    ]
    d = build("RPD", rows, MARKET)  # last debt 2022-12-31, latest year 2025-12-31: 3 years
    assert d.input.periods[0].values["total_debt"].value == 0.0
    assert "DEBT_ZERO_NOT_REPORTED_SINCE:2022-12-31" in d.flags
    gap = [
        f for f in facts(REV) if not (f.metric == "long_term_debt" and f.period_end.year == 2025)
    ]
    assert "total_debt" not in build("GAP", gap, MARKET).input.periods[0].values


def test_nothing_is_invented() -> None:
    rows = [
        f for f in facts(REV) if not (f.metric == "long_term_debt" and f.period_end.year == 2025)
    ]
    d = build("TST", rows, MarketInputs(price=MARKET.price))
    names = {x.name for x in d.assumptions}
    assert "wacc" not in names and "terminal_growth" not in names
    assert d.base.dcf is None
    assert any("Treasury" in r for r in d.reasons) and any("beta" in r for r in d.reasons)
    assert "total_debt" not in d.input.periods[0].values  # not reported -> absent, never 0


def test_growth_is_limited_and_flagged() -> None:
    d = build("TST", facts({2023: 100.0, 2024: 400.0, 2025: 1600.0, 2026: 6400.0}), MARKET)
    g = next(x for x in d.assumptions if x.name == "revenue_growth_y1_2")
    assert g.base == 0.5 and "GROWTH_LIMITED" in d.flags
    assert g.inputs["raw_cagr"] == pytest.approx(3.0)


def test_financials_and_cash_burners_are_not_applicable() -> None:
    assert financial_sic("6021") and not financial_sic("3674") and not financial_sic(None)
    bank = build("BNK", facts(REV), MARKET, sic="6021")
    assert not bank.applicable and bank.base.dcf is None
    burn = build("BRN", facts(REV, margin=-0.3, capex_pct=0.2), MARKET)
    assert not burn.applicable and any("negative" in r for r in burn.reasons)


def test_short_history_and_future_periods() -> None:
    d = build("NEW", facts({2025: 100.0, 2026: 120.0}), MARKET)
    assert "SHORT_HISTORY" in d.flags
    cut = build("TST", facts(REV), MARKET, as_of=datetime(2025, 6, 1, tzinfo=UTC))
    assert max(cut.years).year == 2024


def test_debt_rule() -> None:
    _, e = fy(2026)
    p = NOW
    ltd = Fact("long_term_debt_noncurrent", e, 80.0, p, p)
    cur = Fact("long_term_debt_current", e, 20.0, p, p)
    stb = Fact("short_term_borrowings", e, 5.0, p, p)
    assert total_debt({"long_term_debt_noncurrent": ltd, "long_term_debt_current": cur,
                       "short_term_borrowings": stb})[0] == 105.0  # fmt: skip
    v, _, flags = total_debt({"long_term_debt_noncurrent": ltd})
    assert v == 80.0 and "DEBT_CURRENT_PORTION_NOT_REPORTED" in flags
    assert total_debt({})[0] is None


def test_operating_working_capital_leaves_cash_and_debt_out() -> None:
    _, e = fy(2026)
    p = NOW
    row = {m: Fact(m, e, v, p, p) for m, v in (("current_assets", 1000.0),
           ("cash_and_equivalents", 300.0), ("short_term_investments", 200.0),
           ("current_liabilities", 400.0), ("long_term_debt_current", 50.0))}  # fmt: skip
    assert operating_wc(row) == (1000 - 300 - 200) - (400 - 50)
    del row["cash_and_equivalents"]
    assert operating_wc(row) is None


def test_beta_and_price_helpers() -> None:
    days = [date(2025, 1, 1) + timedelta(days=i) for i in range(400)]
    mkt = [(d, 100 * (1.001**i) * (1 + 0.01 * ((i % 7) - 3))) for i, d in enumerate(days)]
    stock = [(d, c * 2 - 100) for d, c in mkt]  # moves twice as much as the market around 100
    b = beta_from_closes(stock, mkt)
    assert b is not None and b > 1.5
    assert beta_from_closes(stock[:50], mkt) is None  # too short -> None, not a guess
    assert price_near(mkt, date(2025, 1, 10)) == mkt[9]
    assert price_near(mkt, date(2024, 1, 1)) is None


def test_da_v1_sums_depreciation_and_amortization_when_no_combined_tag() -> None:
    """MSFT files Depreciation and AmortizationOfIntangibleAssets, no combined D&A tag."""
    fs = [f for f in facts({2024: 1000.0, 2025: 1100.0, 2026: 1210.0})
          if f.metric != "depreciation_amortization"]  # fmt: skip
    end = max(f.period_end for f in fs)
    start = min(f.period_start for f in fs if f.period_end == end and f.period_start)
    pub = max(f.published_at for f in fs)
    fs += [Fact("depreciation", end, 30.0, pub, pub, start, "us-gaap:Depreciation"),
           Fact("amortization_intangibles", end, 8.0, pub, pub, start,
                "us-gaap:AmortizationOfIntangibleAssets")]  # fmt: skip
    rows = dict(annual_rows(fs))
    da = rows[end]["depreciation_amortization"]
    assert da.value == 38.0 and da.tag.startswith("derived:da-v1")
    older = sorted(rows)[0]
    assert "depreciation_amortization" not in rows[older]  # nothing reported -> nothing derived


def test_v1_1_capex_converges_to_da_so_a_capex_heavy_company_gets_all_scenarios() -> None:
    """MU-like: capex 33 % of revenue vs D&A 20 %, positive FCF. v1 kept 33 % forever (terminal
    FCF <= 0, NOT_MEANINGFUL); v1.1 ends at D&A x (1 + terminal growth)."""
    from dataclasses import replace

    from pqp.valuation.dcf import run_dcf
    from pqp.valuation.types import Status

    d = build("CPX", facts(REV, margin=0.15, capex_pct=0.33, da_pct=0.20), MARKET)
    assert d.version == "dcf-input-v1.1"
    base = d.base.dcf
    assert base is not None and base.capex_path is not None
    tg = base.terminal_growth
    assert base.capex_path[0] == pytest.approx(0.33, abs=1e-3)
    assert base.capex_path[-1] == pytest.approx(0.20 * (1 + tg), abs=1e-3)
    view = point_in_time(d.input, NOW)
    assert run_dcf(view, base).status is Status.OK
    assert run_dcf(view, replace(base, capex_path=None)).status is Status.NOT_MEANINGFUL  # v1
    view_a = {a.name: a for a in d.assumptions}["capex_terminal_pct_revenue"]
    assert view_a.base == pytest.approx(0.20 * (1 + tg), abs=1e-3)


def test_cash_v1_adds_short_term_investments_for_net_debt() -> None:
    fs = facts(REV)
    end = max(f.period_end for f in fs)
    pub = max(f.published_at for f in fs)
    fs.append(Fact("short_term_investments", end, 40.0, pub, pub, None,
                   "us-gaap:DebtSecuritiesCurrent"))  # fmt: skip
    d = build("TST", fs, MARKET)
    cash = d.input.periods[0].values["cash"]
    assert cash.value == 90.0 and cash.vintage == "cash-v1: cash + ST investments"
    assert d.input.periods[1].values["cash"].value == 50.0  # no ST investments that year
