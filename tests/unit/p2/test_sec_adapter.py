"""P2-1: SEC EDGAR adapter on SYNTHETIC mock responses (no network)."""

from datetime import UTC, date, datetime

import httpx
import pytest

from pqp.core.enums import AssetType, ProviderState, StatementType, VerificationStatus
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.providers.base import FilingsRequest, StatementsRequest, SymbolRef
from pqp.market_data.providers.errors import (
    DataFormatError,
    PermissionDeniedError,
    ProviderUnavailableError,
    RateLimitedError,
    SymbolNotFoundError,
)
from pqp.market_data.providers.sec_edgar import (
    cik10,
    parse_company_facts,
    parse_submissions,
    publication_time,
)
from tests.contracts.provider_contract import assert_health_contract, assert_lineage
from tests.fakes.sec_fred import CIK_A, Q1, Router, company_facts_a, submissions_a
from tests.unit.p2.helpers import FAKE_AGENT, RETRIEVED, run, sec


def ref(cik: str = CIK_A) -> SymbolRef:
    return SymbolRef(instrument_id=7, vendor_symbol=cik, asset_type=AssetType.STOCK,
                     verification=VerificationStatus.UNVERIFIED)  # fmt: skip


def test_cik_normalisation() -> None:
    assert cik10(320193) == cik10("CIK320193") == "0000320193"
    for bad in ("12345678901", "ABC", ""):
        with pytest.raises(ValueError):
            cik10(bad)


def test_publication_time_is_conservative() -> None:
    accepted, published = publication_time("2025-02-05T16:05:00.000Z", date(2025, 2, 5))
    assert accepted == published == datetime(2025, 2, 5, 21, 5, tzinfo=UTC)  # the later reading
    _, date_only = publication_time(None, date(2026, 2, 4))
    assert date_only == datetime(2026, 2, 5, 5, 0, tzinfo=UTC)  # end of the ET day
    with pytest.raises(DataFormatError):
        publication_time("yesterday", date(2026, 1, 1))


def test_submissions_parse_and_schema_checks() -> None:
    s = parse_submissions(submissions_a())
    assert s.cik == CIK_A and s.fiscal_year_end == "0930" and len(s.filings) == 7
    assert s.extra_files == ("CIK0000999999-submissions-001.json",)
    bad = submissions_a()
    bad["filings"]["recent"]["form"] = bad["filings"]["recent"]["form"][:-1]
    with pytest.raises(DataFormatError, match="different lengths"):
        parse_submissions(bad)
    with pytest.raises(DataFormatError):
        parse_submissions({"cik": 1})


def test_company_facts_parse_keeps_lineage_and_reports_problems() -> None:
    sub = parse_submissions(submissions_a())
    acc = {f.accession_no: f.accepted_raw for f in sub.filings}
    parsed = parse_company_facts(company_facts_a(), acc, RETRIEVED)
    assert parsed.duplicates == 1
    assert any("OperatingIncomeLoss" in i for i in parsed.issues)  # non-numeric 'abc'
    q1 = [f for f in parsed.facts if f.accession_no == Q1 and f.tag == "Revenues"]
    f = next(
        x for x in q1 if x.period_start == date(2024, 10, 1) and x.period_end == date(2024, 12, 31)
    )
    assert (f.taxonomy, f.unit, f.form, f.fiscal_period) == ("us-gaap", "USD", "10-Q", "Q1")
    assert f.accepted_at_raw == "2025-02-05T16:05:00.000Z" and f.knowledge_time == RETRIEVED
    shares = next(x for x in parsed.facts if x.taxonomy == "dei")
    assert shares.period_start is None  # instant fact


def test_fetch_filings_10k_10q_8k_and_amendments_with_pagination() -> None:
    p, router = sec()
    result = run(p.fetch_filings(FilingsRequest(symbol=ref())))
    forms = [f.form_type for f in result.records]
    assert forms.count("10-Q") == 4 and forms.count("10-K") == 2 and "8-K" in forms
    assert "10-K/A" in forms  # amendment kept as its own filing
    old = next(f for f in result.records if f.accession_no.endswith("24-000010"))  # from page 2
    assert old.form_type == "10-K"
    eight_k = next(f for f in result.records if f.form_type == "8-K")
    assert eight_k.details["items"] == "2.02,9.01"
    amended = next(f for f in result.records if f.form_type == "10-K/A")
    assert amended.details["is_amendment"] is True
    only_10k = run(p.fetch_filings(FilingsRequest(symbol=ref(), form_types=("10-K",))))
    assert {f.form_type for f in only_10k.records} == {"10-K", "10-K/A"}
    assert_lineage(p, result)  # type: ignore[arg-type]
    assert all(r.headers["user-agent"] == FAKE_AGENT for r in router.requests)


def test_fetch_statements_uses_fiscal_calendar_and_excludes_ytd() -> None:
    p, _ = sec()
    result = run(p.fetch_statements(StatementsRequest(symbol=ref())))
    revenue = [f for f in result.records if f.metric == "revenue"]
    q1 = next(f for f in revenue if f.period_end == date(2024, 12, 31))
    assert (q1.fiscal_year, q1.fiscal_period.value) == (2025, "Q1")  # FYE September
    assert q1.vendor_metric == "us-gaap:Revenues"  # priority tag, not the alternate
    fy = [f for f in revenue if f.fiscal_period.value == "FY"]
    assert {f.value for f in fy} >= {460, 470}  # original and amendment both present
    assert all(f.period_end != date(2025, 3, 31) or f.period_start != date(2024, 10, 1)
               for f in revenue)  # H1 year-to-date not reported as a quarter  # fmt: skip
    assert {f.statement for f in result.records} <= {StatementType.INCOME, StatementType.BALANCE,
                                                     StatementType.CASHFLOW,
                                                     StatementType.OTHER}  # fmt: skip


def test_missing_user_agent_sends_nothing() -> None:
    p, router = sec(agent=None)
    with pytest.raises(MissingCredentialsError, match="SEC_USER_AGENT"):
        run(p.fetch_filings(FilingsRequest(symbol=ref())))
    health = run(p.verify())
    assert health.state is ProviderState.MISSING_CREDENTIALS and router.requests == []
    assert_health_contract(p, health)


@pytest.mark.parametrize(("status", "error"), [
    (403, PermissionDeniedError), (404, SymbolNotFoundError), (429, RateLimitedError),
    (503, ProviderUnavailableError), (302, DataFormatError),
])  # fmt: skip
def test_http_errors_are_translated(status: int, error: type[Exception]) -> None:
    p, _ = sec(Router(override=lambda r: httpx.Response(status, json={})))
    with pytest.raises(error):
        run(p.fetch_submissions(CIK_A))


def test_not_json_is_a_format_error() -> None:
    p, _ = sec(Router(override=lambda r: httpx.Response(200, text="<html>")))
    with pytest.raises(DataFormatError, match="not JSON"):
        run(p.fetch_submissions(CIK_A))


def test_ticker_map_is_a_snapshot_keyed_by_cik() -> None:
    p, _ = sec()
    rows, raw = run(p.fetch_ticker_map())
    assert {(r.cik, r.ticker) for r in rows} == {(CIK_A, "ZZSYN"), ("0000999998", "ZZCAL")}
    assert all(r.source_ts == raw.received_at for r in rows)  # valid as of retrieval only


def test_verify_with_agent_uses_real_calls_only() -> None:
    p, router = sec()  # mocked transport: verify() needs CIK 0000320193 which the mock lacks
    health = run(p.verify())
    assert health.state is not ProviderState.OK and router.requests
    assert_health_contract(p, health)


def test_one_filing_list_fetch_serves_a_whole_valuation() -> None:
    """Large filers page through many submissions files: concurrent and repeated requests for
    the same CIK share one fetch when reuse is on (valuation loader); ingestion keeps it off."""
    import asyncio
    from datetime import timedelta

    from pqp.market_data.providers.sec_edgar import SecEdgarProvider
    from tests.unit.p2.helpers import settings

    router = Router()
    p = SecEdgarProvider(settings(agent=FAKE_AGENT), transport=httpx.MockTransport(router),
                         clock=lambda: RETRIEVED,
                         reuse_submissions=timedelta(minutes=10))  # fmt: skip

    async def go() -> None:
        await asyncio.gather(p.fetch_submissions(CIK_A), p.fetch_submissions(CIK_A),
                             p.fetch_statements(StatementsRequest(symbol=ref())))  # fmt: skip

    run(go())
    subs = [r for r in router.requests if "/submissions/" in str(r.url)]
    assert len(subs) == 2  # the first page + its one extra file, once
