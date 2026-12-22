"""P2-1/3/4: standardization, derivations and point-in-time behaviour (SYNTHETIC data)."""

import random
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from pqp.core.financial_metrics import METRICS, tag_index
from pqp.core.fiscal import PeriodKind, classify_duration, fiscal_position
from pqp.market_data.fundamentals.normalize import DATASET, standardize
from pqp.market_data.pit.query import PitQuery
from pqp.market_data.pit.store import (
    LookaheadError,
    PitVersion,
    PointInTimeStore,
    assert_no_lookahead,
)
from pqp.market_data.providers.sec_edgar import parse_company_facts, parse_submissions
from tests.fakes.sec_fred import CIK_A, company_facts_a, company_facts_b, submissions_a
from tests.unit.p2.helpers import RETRIEVED


def t(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


@pytest.fixture(scope="module")
def std():  # type: ignore[no-untyped-def]
    sub = parse_submissions(submissions_a(), [])
    acc = {f.accession_no: f.accepted_raw for f in sub.filings}
    acc["0000999999-24-000010"] = "2024-11-15T16:30:00.000Z"  # from the paginated page
    acc.pop("0000999999-26-000002", None)
    facts = parse_company_facts(company_facts_a(), acc, RETRIEVED).facts
    return standardize(facts, "0930")


@pytest.fixture(scope="module")
def q(std) -> PitQuery:  # type: ignore[no-untyped-def]
    store = PointInTimeStore()
    store.add_many(std.versions())
    return PitQuery(store)


# ---- fiscal calendar ----------------------------------------------------------------------------


def test_fiscal_positions_for_different_year_ends() -> None:
    sep = (9, 30)
    assert fiscal_position(date(2024, 12, 31), sep).fiscal_year == 2025
    assert fiscal_position(date(2024, 12, 31), sep).quarter == 1
    assert fiscal_position(date(2025, 9, 30), sep).quarter == 4
    assert fiscal_position(date(2025, 3, 31), (12, 31)).quarter == 1  # calendar-year company
    assert fiscal_position(date(2024, 9, 28), sep).fiscal_year == 2024  # 52/53-week year end
    assert fiscal_position(date(2025, 2, 28), (2, 29)).year_end == date(2025, 2, 28)


def test_duration_classes() -> None:
    assert classify_duration(None, date(2025, 1, 1)) is PeriodKind.INSTANT
    assert classify_duration(date(2024, 10, 1), date(2024, 12, 31)) is PeriodKind.QUARTER
    assert classify_duration(date(2024, 10, 1), date(2025, 3, 31)) is PeriodKind.HALF_YEAR
    assert classify_duration(date(2024, 10, 1), date(2025, 6, 30)) is PeriodKind.NINE_MONTHS
    assert classify_duration(date(2023, 10, 1), date(2024, 9, 28)) is PeriodKind.ANNUAL
    assert classify_duration(date(2024, 10, 1), date(2024, 11, 30)) is PeriodKind.OTHER


def test_metric_map_is_unambiguous() -> None:
    index = tag_index()
    assert index[("us-gaap", "Revenues")] == ("revenue", 0)
    assert ("us-gaap", "ProfitLoss") not in index  # includes minority interest: not net income
    assert all(m.candidates for m in METRICS.values())


# ---- standardization -----------------------------------------------------------------------------


def test_standardization_rules(std) -> None:  # type: ignore[no-untyped-def]
    c = std.counts
    assert (c["conflict"], c["nonstandard_period"], c["unit_mismatch"], c["negative_shares"]) == (
        1, 1, 1, 1)  # fmt: skip
    q1 = next(f for f in std.facts if f.metric == "revenue" and f.period_end == date(2024, 12, 31)
              and f.kind is PeriodKind.QUARTER)  # fmt: skip
    assert q1.tag == "Revenues" and q1.value == 100
    assert q1.alternates == ("RevenueFromContractWithCustomerExcludingAssessedTax",)
    assert (q1.fiscal_year, q1.fiscal_quarter, q1.currency) == (2025, 1, "USD")
    assert not [f for f in std.facts if f.metric == "gross_profit"]  # conflicting: excluded
    assert not [f for f in std.facts if f.metric == "eps_diluted"]  # wrong unit: excluded
    eps = next(f for f in std.facts if f.metric == "eps_basic")
    assert eps.unit == "USD/shares" and eps.currency == "USD"
    assert all(f.transform_version == "sec-standardize-v1" for f in std.facts)


def test_fiscal_year_differences_are_not_calendar_labels() -> None:
    a = standardize(parse_company_facts(company_facts_a(), {}, RETRIEVED).facts, "0930")
    b = standardize(parse_company_facts(company_facts_b(), {}, RETRIEVED).facts, "1231")
    qa = next(f for f in a.facts if f.metric == "revenue" and f.fiscal_quarter == 1
              and f.fiscal_year == 2025)  # fmt: skip
    qb = next(f for f in b.facts if f.metric == "revenue")
    assert (qb.fiscal_year, qb.fiscal_quarter) == (2025, 1)
    assert qa.period_end == date(2024, 12, 31) and qb.period_end == date(2025, 3, 31)


def test_unknown_fiscal_year_end_omits_labels() -> None:
    s = standardize(parse_company_facts(company_facts_b(), {}, RETRIEVED).facts, None)
    assert all(f.fiscal_year is None for f in s.facts) and s.issues


# ---- point in time: SEC ---------------------------------------------------------------


def rev_annual(q: PitQuery, as_of: datetime, end: date) -> Decimal | None:
    v = q.store.as_of(
        (DATASET, CIK_A, "revenue", ("ANNUAL", date(end.year - 1, 10, 1), end)), as_of
    )
    return None if v is None else v.value


def test_report_invisible_before_publication(q: PitQuery) -> None:
    before = t(2025, 2, 5, 18, 0)  # 'Z' read as UTC would be 16:05; ET reading 21:05 is used
    after = t(2025, 2, 5, 21, 6)
    assert [v.period[2] for v in q.financials(CIK_A, "revenue", PeriodKind.QUARTER, before)] == []
    rows = q.financials(CIK_A, "revenue", PeriodKind.QUARTER, after)
    assert [(v.period[2], v.value) for v in rows] == [(date(2024, 12, 31), 100)]


def test_restatement_and_amendment_versions(q: PitQuery) -> None:
    fy24 = date(2024, 9, 30)
    assert rev_annual(q, t(2025, 1, 1), fy24) == 400
    assert rev_annual(q, t(2025, 12, 1), fy24) == 405  # restated comparative in the FY25 10-K
    fy25 = date(2025, 9, 30)
    assert rev_annual(q, t(2025, 11, 14, 21, 0), fy25) is None  # accepted 22:00Z (ET reading)
    assert rev_annual(q, t(2025, 11, 15), fy25) == 460
    assert rev_annual(q, t(2026, 1, 21), fy25) == 470  # 10-K/A
    hist = q.history((DATASET, CIK_A, "revenue", ("ANNUAL", date(2024, 10, 1), fy25)))
    assert [h.version.value for h in hist] == [460, 470]
    assert hist[0].valid_to == hist[1].valid_from and hist[1].valid_to is None


def test_quarters_ttm_and_ytd_as_of(q: PitQuery) -> None:
    mid = t(2025, 8, 6)
    qs = q.quarters(CIK_A, "revenue", mid)
    assert [(d.period_end, d.value, d.formula.split(":")[0]) for d in qs] == [
        (date(2024, 12, 31), 100, "reported"), (date(2025, 3, 31), 110, "reported"),
        (date(2025, 6, 30), 120, "quarter-v1")]  # fmt: skip
    assert q.ttm(CIK_A, "revenue", mid).reason == "only 3 quarters known"
    after_10k = q.ttm(CIK_A, "revenue", t(2025, 11, 15))
    assert after_10k.value == 460 and after_10k.period_end == date(2025, 9, 30)
    after_amend = q.ttm(CIK_A, "revenue", t(2026, 1, 21))
    assert after_amend.value == 470  # Q4 = 470 - 330 once the amendment is public
    ytd = q.ytd(CIK_A, "revenue", mid)
    assert ytd is not None and (ytd.kind, ytd.value) == ("NINE_MONTHS", 330)
    assert q.ttm(CIK_A, "eps_basic", mid).reason == "eps_basic is not additive"


def test_derived_metrics_follow_their_rules(q: PitQuery) -> None:
    fy = ("ANNUAL", date(2024, 10, 1), date(2025, 9, 30))
    inst = ("INSTANT", None, date(2025, 9, 30))
    fcf = q.derived(CIK_A, "free_cash_flow", fy, t(2025, 11, 15))
    assert fcf.value == 150 and fcf.formula.startswith("fcf-v1")
    assert not q.derived(CIK_A, "free_cash_flow", fy, t(2025, 11, 1)).available
    assert q.derived(CIK_A, "long_term_debt_total", inst, t(2025, 11, 15)).value == 320
    debt = q.derived(CIK_A, "total_debt", inst, t(2025, 11, 15))
    assert debt.value is None and "never assumed zero" in (debt.reason or "")
    assert q.derived(CIK_A, "dilution_shares", fy, t(2025, 11, 15)).value == 20


def test_date_only_publication_and_missing_acceptance(q: PitQuery) -> None:
    key = (DATASET, CIK_A, "revenue", ("QUARTER", date(2025, 10, 1), date(2025, 12, 31)))
    assert q.store.as_of(key, t(2026, 2, 4, 23, 0)) is None  # filing day not over in New York
    v = q.store.as_of(key, t(2026, 2, 5, 6, 0))
    assert v is not None and v.accepted_at is None and v.value == 125


def test_timezone_boundary_and_naive_rejection(q: PitQuery) -> None:
    instant = t(2025, 2, 5, 21, 6)
    tokyo = instant.astimezone(ZoneInfo("Asia/Tokyo"))
    a = q.financials(CIK_A, "revenue", PeriodKind.QUARTER, instant)
    b = q.financials(CIK_A, "revenue", PeriodKind.QUARTER, tokyo)
    assert a == b
    with pytest.raises(ValueError, match="timezone-aware"):
        q.financials(CIK_A, "revenue", PeriodKind.QUARTER, datetime(2025, 3, 1))  # noqa: DTZ001


def test_unknown_publication_is_never_visible() -> None:
    store = PointInTimeStore()
    v = PitVersion("x", "e", "f", (1,), Decimal(1), None, RETRIEVED, "s")
    stats = store.add_many([v, v])
    assert (stats.added, stats.duplicates, stats.unknown_publication) == (1, 1, 1)
    assert store.as_of(v.key, datetime.max.replace(tzinfo=UTC)) is None
    with pytest.raises(LookaheadError):
        assert_no_lookahead([v], t(2030, 1, 1))


def test_no_future_data_leaks_anywhere(q: PitQuery) -> None:
    rng = random.Random(7)
    start = t(2024, 11, 1)
    for _ in range(200):
        as_of = start + timedelta(hours=rng.randint(0, 24 * 500))
        for kind in PeriodKind:
            assert_no_lookahead(q.financials(CIK_A, "revenue", kind, as_of), as_of)
        for d in q.quarters(CIK_A, "revenue", as_of):
            assert d.published_at is not None and d.published_at <= as_of
        ttm = q.ttm(CIK_A, "revenue", as_of)
        assert ttm.published_at is None or ttm.published_at <= as_of
