"""Phase 6 data contract and point-in-time rules (SYNTHETIC TEST DATA only)."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from pqp.core.enums import AssetType
from pqp.market_data.pit.store import PitVersion, PointInTimeStore
from pqp.valuation.contract import (
    REAL_PIT_VALIDATION,
    Datum,
    FinancialPeriod,
    ValuationInput,
    datum_from_pit,
    point_in_time,
)
from pqp.valuation.types import PitStatus
from tests.unit.phase6.fixtures import AS_OF, FY, NORMAL, Co, d, history, published


def with_values(co: Co, i: int, **vals: Datum) -> ValuationInput:
    inp = co.input()
    periods = list(inp.periods)
    periods[i] = FinancialPeriod(periods[i].period_end, {**periods[i].values, **vals},
                                 periods[i].label)  # fmt: skip
    return replace(inp, periods=periods)


def test_complete_view_uses_latest_and_prior_year() -> None:
    v = NORMAL.view()
    assert v.pit_status is PitStatus.COMPLETE and v.current_period == "FY2025"
    assert v.previous_period == "FY2024" and v.older["revenue"].value == 1000.0
    assert v.growth("revenue") == pytest.approx(0.10)
    assert v.real_pit_validation == REAL_PIT_VALIDATION and "NOT_PERFORMED" in REAL_PIT_VALIDATION


def test_future_data_is_excluded() -> None:
    late = Datum(999.0, FY[2], AS_OF + timedelta(days=1), AS_OF + timedelta(days=1), source="x")
    v = point_in_time(with_values(NORMAL, 2, cash=late), AS_OF)
    assert v.cur("cash") is None
    assert any(e.field == "cash" and e.reason == "FUTURE" for e in v.excluded)
    assert v.net_debt() is None  # never zero-filled


def test_known_at_missing_marks_incomplete() -> None:
    v = point_in_time(with_values(NORMAL, 2, cash=d(300.0, FY[2], known=False)), AS_OF)
    assert v.cur("cash") == 300.0 and v.pit_status is PitStatus.INCOMPLETE


def test_no_timestamp_excluded_historically_unproven_currently() -> None:
    bare = d(300.0, FY[2], known=False, published_ts=False)
    inp = with_values(NORMAL, 2, cash=bare)
    hist = point_in_time(inp, AS_OF, "HISTORICAL")
    assert hist.cur("cash") is None
    assert any(e.reason == "NO_TIMESTAMP" for e in hist.excluded)
    cur = point_in_time(inp, AS_OF, "CURRENT")
    assert cur.cur("cash") == 300.0 and cur.pit_status is PitStatus.UNPROVEN


def test_quality_invalid_excluded_suspect_flagged() -> None:
    inp = with_values(NORMAL, 2, cash=d(300.0, FY[2], quality="INVALID"),
                      total_debt=d(200.0, FY[2], quality="SUSPECT"))  # fmt: skip
    v = point_in_time(inp, AS_OF)
    assert v.cur("cash") is None and v.cur("total_debt") == 200.0
    assert "SUSPECT_DATA:total_debt" in v.flags
    with pytest.raises(ValueError):
        Datum(1.0, quality="GOOD")


def test_historical_as_of_never_uses_later_filings_or_prices() -> None:
    as_of = datetime(2025, 3, 1, 22, 0, tzinfo=UTC)  # FY2024 published 2025-02-14, FY2025 not yet
    v = point_in_time(NORMAL.input(AS_OF), as_of)
    assert v.current_period == "FY2024" and v.cur("revenue") == 1100.0
    assert v.mkt("price") is None  # today's price is future data at that as_of
    assert any(e.field == "market:price" and e.reason == "FUTURE" for e in v.excluded)


def test_filing_not_yet_published_is_skipped() -> None:
    as_of = published(FY[2]) - timedelta(hours=1)
    v = point_in_time(NORMAL.input(AS_OF), as_of)
    assert v.current_period == "FY2024"


def test_stale_flags() -> None:
    v = point_in_time(NORMAL.input(AS_OF), AS_OF + timedelta(days=400))
    assert "STALE_FINANCIALS" in v.flags and "STALE_PRICE" in v.flags


def test_derived_values_need_all_components() -> None:
    v = point_in_time(with_values(NORMAL, 2, total_debt=Datum(None, FY[2])), AS_OF)
    assert v.net_debt() is None and v.enterprise_value() is None
    assert NORMAL.view().net_debt() == pytest.approx(-100.0)
    assert NORMAL.view().enterprise_value() == pytest.approx(40.0 * 100 - 100.0)


def test_index_or_etf_not_applicable() -> None:
    v = replace(NORMAL, asset_type=AssetType.ETF).view()
    assert v.applicable is False and "NO_COMPANY_FINANCIALS:ETF" in v.flags


def test_naive_timestamps_rejected() -> None:
    with pytest.raises(ValueError):
        Datum(1.0, published_at=datetime(2026, 1, 1))  # noqa: DTZ001 - deliberately naive
    with pytest.raises(ValueError):
        point_in_time(NORMAL.input(), datetime(2026, 1, 1))  # noqa: DTZ001 - deliberately naive


def test_multiple_history_filtered_point_in_time() -> None:
    co = replace(NORMAL, history=history("pe", [20.0] * 30))
    v = co.view(AS_OF - timedelta(days=200))
    assert all(h.observation_date <= (AS_OF - timedelta(days=200)).date()
               for h in v.multiple_history)  # fmt: skip
    assert len(v.multiple_history) < 30


def test_adapter_from_p2_pit_value() -> None:
    store = PointInTimeStore()
    pub = datetime(2026, 2, 14, 21, 0, tzinfo=UTC)
    key = ("sec", "ZZVAL", "revenue", (2025,))
    store.add(PitVersion(*key, Decimal("1210"), pub, pub + timedelta(hours=1), "sec-edgar",
                         vintage_date=date(2026, 2, 14)))  # fmt: skip
    pv = store.as_of(key, AS_OF)
    assert pv is not None
    datum = datum_from_pit(pv, FY[2])
    assert datum.value == 1210.0 and datum.published_at == pub
    assert datum.known_at == pub + timedelta(hours=1) and datum.source == "sec-edgar"
    assert datum.vintage == "2026-02-14"


def test_adapter_refuses_p2_conflicts() -> None:
    store = PointInTimeStore()
    pub = datetime(2026, 2, 14, 21, 0, tzinfo=UTC)
    key = ("sec", "ZZVAL", "revenue", (2025,))
    store.add(PitVersion(*key, Decimal("1210"), pub, pub + timedelta(hours=1), "source-a"))
    store.add(PitVersion(*key, Decimal("1300"), pub, pub + timedelta(hours=1), "source-b"))
    conflict = store.as_of(key, AS_OF)
    assert conflict is not None and conflict.value is None
    with pytest.raises(ValueError, match="not a resolved PitValue"):
        datum_from_pit(conflict, FY[2])


def test_contract_derived_metrics() -> None:
    from tests.unit.phase6.fixtures import HIGH_DILUTION

    v = NORMAL.view()
    assert v.margin("gross_profit") == pytest.approx(0.6)
    assert v.margin("operating") == pytest.approx(0.2)
    assert v.margin("operating", previous=True) == pytest.approx(0.2)
    assert v.ebitda() == pytest.approx(1210 * 0.24) and v.fcf() == pytest.approx(1210 * 0.15)
    assert v.growth_previous("revenue") == pytest.approx(0.10)
    dv = HIGH_DILUTION.view()
    assert dv.dilution() == pytest.approx(145 / 121 - 1)
    assert dv.share_growth() == pytest.approx(145 / 125 - 1)
    assert set(v.current) >= {"revenue", "working_capital", "tax_rate", "book_equity"}
