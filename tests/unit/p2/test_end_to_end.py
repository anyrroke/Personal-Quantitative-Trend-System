"""P2-6: end-to-end on mocked HTTP - adapters -> standardization -> point-in-time store ->
unified query, plus re-import idempotence and quality reports (SYNTHETIC data, no network)."""

from datetime import UTC, date, datetime

from pqp.core.fiscal import PeriodKind
from pqp.market_data.fundamentals.normalize import standardize
from pqp.market_data.fundamentals.quality import QualityReport, fred_report, sec_report
from pqp.market_data.macro.normalize import to_versions
from pqp.market_data.pit.query import PitQuery
from pqp.market_data.pit.store import PointInTimeStore, assert_no_lookahead
from pqp.market_data.providers.base import MacroRequest
from tests.fakes.sec_fred import CIK_A
from tests.unit.p2.helpers import fred, run, sec


def load_all(store: PointInTimeStore) -> tuple[QualityReport, QualityReport]:
    s, _ = sec()
    subs, _ = run(s.fetch_submissions(CIK_A))
    facts = run(s.fetch_company_facts(CIK_A))
    std = standardize(facts.records, subs.fiscal_year_end)
    sec_stats = store.add_many(std.versions())
    f, _ = fred()
    info, _ = run(f.fetch_series_info("ZZGDP"))
    rows = run(f.fetch_vintages(MacroRequest(source_series_id="ZZGDP", vintages=True)))
    versions, issues = to_versions(rows.records, info)
    fred_stats = store.add_many(versions)
    return (
        sec_report(std, facts.unavailable, sec_stats),
        fred_report(versions, [*rows.unavailable, *issues], fred_stats),
    )


def test_unified_query_over_sec_and_fred() -> None:
    store = PointInTimeStore()
    sec_q, fred_q = load_all(store)
    q = PitQuery(store)
    as_of = datetime(2025, 11, 15, tzinfo=UTC)
    revenue = q.latest_financial(CIK_A, "revenue", PeriodKind.ANNUAL, as_of)
    gdp = q.macro("ZZGDP", as_of)
    assert revenue is not None and revenue.value == 460
    assert [d for d, _, _ in gdp] == [date(2025, 4, 1), date(2025, 7, 1)]
    assert_no_lookahead([revenue, *[v for _, _, v in gdp]], as_of)
    # lineage back to the raw source
    assert revenue.source_id == "0000999999-25-000005#us-gaap:Revenues"
    assert revenue.payload.form == "10-K" and revenue.payload.retrieved_at
    assert gdp[0][2].source_id == "ZZGDP@2025-09-25"
    assert sec_q.counts["stored"] > 0 and fred_q.counts["stored"] == 4
    assert not sec_q.clean  # the synthetic payload contains deliberate problems


def test_reimport_is_idempotent() -> None:
    store = PointInTimeStore()
    load_all(store)
    size = len(store)
    sec_q, fred_q = load_all(store)
    assert len(store) == size
    assert sec_q.counts["stored"] == 0 and sec_q.counts["store_duplicates"] > 0
    assert fred_q.counts["stored"] == 0 and fred_q.counts["store_duplicates"] == 4
