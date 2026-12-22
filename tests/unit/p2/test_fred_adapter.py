"""P2-2: FRED adapter on SYNTHETIC mock responses (no network)."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from pqp.core.enums import ProviderState
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.providers.base import MacroRequest
from pqp.market_data.providers.errors import DataFormatError
from pqp.market_data.providers.fred import parse_observations, vintage_publication
from tests.contracts.provider_contract import assert_health_contract, assert_lineage
from tests.fakes.sec_fred import Router
from tests.unit.p2.helpers import FAKE_KEY, RETRIEVED, fred, run


def test_series_metadata() -> None:
    p, _ = fred()
    info, raw = run(p.fetch_series_info("ZZGDP"))
    assert (info.frequency_short, info.units, info.seasonal_adjustment_short) == (
        "Q", "Billions of Dollars", "SAAR")  # fmt: skip
    assert raw.request_params["api_key"] == "***"


def test_vintage_dates() -> None:
    p, _ = fred()
    dates, _ = run(p.fetch_vintage_dates("ZZGDP"))
    assert dates[0] == date(2025, 7, 30) and len(dates) == 4


def test_all_vintages_with_realtime_periods_and_pagination() -> None:
    p, router = fred(Router(page_limit=2))
    result = run(p.fetch_vintages(MacroRequest(source_series_id="ZZGDP", vintages=True)))
    rows = result.records
    assert len(rows) == 4 and len(result.batches) == 2  # two pages
    q2 = [r for r in rows if r.observation_date == date(2025, 4, 1)]
    assert [r.value for r in q2] == [Decimal("100.0"), Decimal("101.0"), Decimal("102.0")]
    assert q2[0].realtime_end == date(2025, 8, 27) and q2[-1].realtime_end is None
    first = router.requests[0].url.params
    assert (first["realtime_start"], first["realtime_end"]) == ("1776-07-04", "9999-12-31")
    assert_lineage(p, result)  # type: ignore[arg-type]


def test_missing_bad_and_duplicate_values() -> None:
    p, _ = fred()
    result = run(p.fetch_vintages(MacroRequest(source_series_id="ZZRATE", vintages=True)))
    by_date = {r.observation_date: r for r in result.records}
    assert by_date[date(2025, 7, 4)].value is None and by_date[date(2025, 7, 4)].raw_value == "."
    assert date(2025, 7, 7) not in by_date  # 'bad' skipped, not zero
    assert any("non-numeric" in u for u in result.unavailable)
    assert any("duplicate" in u for u in result.unavailable)


def test_vintage_publication_is_end_of_day_in_st_louis() -> None:
    assert vintage_publication(date(2025, 7, 30)) == datetime(2025, 7, 31, 5, 0, tzinfo=UTC)
    assert vintage_publication(date(2025, 12, 1)) == datetime(2025, 12, 2, 6, 0, tzinfo=UTC)


def test_fetch_macro_contract_mapping() -> None:
    p, _ = fred()
    result = run(p.fetch_macro(MacroRequest(source_series_id="ZZGDP", vintages=True)))
    obs = result.records
    assert {o.vintage_date for o in obs} == {date(2025, 7, 30), date(2025, 8, 28),
                                             date(2025, 9, 25), date(2025, 10, 30)}  # fmt: skip
    assert all(o.knowledge_time == RETRIEVED for o in obs)


def test_key_is_never_exposed() -> None:
    p, router = fred()
    run(p.fetch_vintages(MacroRequest(source_series_id="ZZPAY")))
    assert router.requests[0].url.params["api_key"] == FAKE_KEY  # sent to the server only
    result = run(p.fetch_vintages(MacroRequest(source_series_id="ZZPAY")))
    assert FAKE_KEY not in str(result.model_dump())


def test_missing_key_sends_nothing() -> None:
    p, router = fred(key=None)
    with pytest.raises(MissingCredentialsError, match="FRED_API_KEY"):
        run(p.fetch_series_info("ZZGDP"))
    health = run(p.verify())
    assert health.state is ProviderState.MISSING_CREDENTIALS and router.requests == []
    assert_health_contract(p, health)


def test_schema_errors() -> None:
    with pytest.raises(DataFormatError):
        parse_observations("X", {"nope": []}, RETRIEVED)
    p, _ = fred()
    with pytest.raises(DataFormatError):
        run(p.fetch_series_info("UNKNOWN"))  # mock answers 400
