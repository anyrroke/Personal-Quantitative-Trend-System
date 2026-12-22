"""WP8-1 portfolio contract and point-in-time snapshot (SYNTHETIC TEST DATA)."""

import math
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from pqp.portfolio.contract import (
    Holding,
    InstrumentData,
    PortfolioInput,
    PricePoint,
    known_points,
    snapshot,
)
from pqp.portfolio.types import Status, Trust
from tests.unit.phase8.fixtures import AS_OF, SRC, inst, known, portfolio, weekdays


def test_snapshot_values_weights_and_pnl() -> None:
    days = weekdays(3)
    mkt = {1: inst(1, [100.0, 101.0, 102.0]), 2: inst(2, [50.0, 49.0, 48.0])}
    holdings = (Holding(1, "ZZA", 10.0, 90.0, "TECH"), Holding(2, "ZZB", 20.0, None, "TECH"))
    inp = PortfolioInput(AS_OF, "USD", 1000.0, holdings, mkt)
    s = snapshot(inp)
    assert s.status is Status.OK and s.errors == ()
    a, b = s.positions
    assert a.market_value == pytest.approx(1020.0) and b.market_value == pytest.approx(960.0)
    assert s.total_value == pytest.approx(1000.0 + 1020.0 + 960.0)
    assert a.weight == pytest.approx(1020.0 / 2980.0) and s.cash_weight == pytest.approx(
        1000 / 2980
    )
    assert a.unrealized_pnl == pytest.approx((102.0 - 90.0) * 10) and b.unrealized_pnl is None
    assert a.price_session == days[-1]
    assert dict(s.sectors) == pytest.approx({"TECH": 1980.0 / 2980.0})


def test_only_prices_known_by_as_of_are_used() -> None:
    days = weekdays(3)
    pts = (
        PricePoint(days[0], 100.0, known(days[0]), is_final=True),
        PricePoint(days[1], 110.0, known(days[1]), is_final=True),
        PricePoint(days[2], 999.0, AS_OF + timedelta(minutes=1), is_final=True),
    )
    d = InstrumentData(1, pts, "SPLIT_DIVIDEND", SRC)
    s = snapshot(PortfolioInput(AS_OF, "USD", 0.0, (Holding(1, "ZZA", 1.0),), {1: d}))
    assert s.positions[0].price == 110.0  # the future-known value is not used
    future_session = PricePoint(date(2026, 12, 5), 5.0, AS_OF - timedelta(days=1), is_final=True)
    d2 = replace(d, prices=(*pts[:2], future_session))
    assert [p.close for p in known_points(d2, AS_OF)] == [100.0, 110.0]


def test_later_revision_is_used_only_once_known() -> None:
    day = weekdays(1)[0]
    orig = PricePoint(day, 100.0, known(day), is_final=True)
    rev = PricePoint(
        day, 105.0, AS_OF + timedelta(days=2), is_final=True
    )  # correction published later
    d = InstrumentData(1, (orig, rev), "SPLIT_DIVIDEND", SRC)
    assert snapshot(PortfolioInput(AS_OF, "USD", 0.0, (Holding(1, "Z", 1.0),), {1: d})
                    ).positions[0].price == 100.0  # fmt: skip
    later = AS_OF + timedelta(days=3)
    assert known_points(d, later)[0].close == 105.0


def test_missing_price_is_unknown_not_zero() -> None:
    inp = portfolio(n_inst=3)
    mkt = dict(inp.market)
    del mkt[2]
    s = snapshot(replace(inp, market=mkt))
    p2 = s.positions[1]
    assert p2.market_value is None and p2.weight is None and p2.status is Status.INSUFFICIENT_DATA
    assert "NO_MARKET_DATA" in p2.flags
    assert s.total_value is None and s.status is Status.INSUFFICIENT_DATA
    assert s.unvalued == ("ZZP2",) and all(p.weight is None for p in s.positions)


def test_other_currency_is_not_comparable() -> None:
    inp = portfolio(n_inst=2)
    mkt = dict(inp.market)
    mkt[2] = replace(mkt[2], currency="EUR")
    s = snapshot(replace(inp, market=mkt))
    assert s.positions[1].status is Status.NOT_COMPARABLE and s.total_value is None
    assert s.status is Status.NOT_COMPARABLE


def test_stale_and_unverified_data_are_flagged() -> None:
    days = weekdays(30)
    stale = InstrumentData(
        1,
        (PricePoint(days[0], 100.0, known(days[0]), is_final=True),),
        "X",
        SRC,
        trust=Trust.UNVERIFIED,
    )
    s = snapshot(PortfolioInput(AS_OF, "USD", 0.0, (Holding(1, "Z", 1.0),), {1: stale}))
    assert any(f.startswith("STALE_PRICE") for f in s.positions[0].flags)
    assert "UNVERIFIED_MARKET_DATA" in s.positions[0].flags


@pytest.mark.parametrize(
    ("change", "needle"),
    [
        ({"cash": -1.0}, "cash: -1.0 below"),
        ({"cash": math.nan}, "cash: not a finite number"),
        ({"as_of": datetime(2026, 11, 30, 22)}, "timezone-aware"),  # noqa: DTZ001
        ({"base_currency": ""}, "base_currency: MISSING"),
    ],
)
def test_invalid_portfolio_fields(change: dict[str, object], needle: str) -> None:
    s = snapshot(replace(portfolio(n_inst=1), **change))  # type: ignore[arg-type]
    assert s.status is Status.INVALID_INPUT and any(needle in e for e in s.errors)
    assert s.positions == () and s.total_value is None


@pytest.mark.parametrize("qty", [0.0, -10.0, math.inf, math.nan])
def test_invalid_quantity_and_duplicate_holdings(qty: float) -> None:
    inp = portfolio(n_inst=1)
    bad = replace(inp, holdings=(replace(inp.holdings[0], quantity=qty),))
    assert snapshot(bad).status is Status.INVALID_INPUT
    dup = replace(inp, holdings=(inp.holdings[0], inp.holdings[0]))
    assert any("duplicate instrument_id" in e for e in snapshot(dup).errors)


@pytest.mark.parametrize(
    "pt",
    [
        PricePoint(
            date(2026, 11, 2), math.nan, datetime(2026, 11, 2, 21, tzinfo=UTC), is_final=True
        ),
        PricePoint(date(2026, 11, 2), -1.0, datetime(2026, 11, 2, 21, tzinfo=UTC), is_final=True),
        PricePoint(date(2026, 11, 2), 10.0, datetime(2026, 11, 2, 21), is_final=True),  # noqa: DTZ001
        PricePoint(
            datetime(2026, 11, 2, tzinfo=UTC),
            10.0,
            datetime(2026, 11, 2, 21, tzinfo=UTC),
            is_final=True,
        ),
        PricePoint(
            date(2026, 11, 2), 10.0, datetime(2026, 11, 2, 21, tzinfo=UTC), 9.0, 8.0, is_final=True
        ),
        PricePoint(
            date(2026, 11, 2),
            10.0,
            datetime(2026, 11, 2, 21, tzinfo=UTC),
            volume=-5.0,
            is_final=True,
        ),
    ],
)
def test_invalid_price_points_are_reported(pt: PricePoint) -> None:
    d = InstrumentData(1, (pt,), "X", SRC)
    s = snapshot(PortfolioInput(AS_OF, "USD", 0.0, (Holding(1, "Z", 1.0),), {1: d}))
    assert s.status is Status.INVALID_INPUT and any("market[1].prices[0]" in e for e in s.errors)


def test_overflowing_value_is_invalid_not_inf() -> None:
    day = weekdays(1)[0]
    d = InstrumentData(1, (PricePoint(day, 1e308, known(day), is_final=True),), "X", SRC)
    s = snapshot(PortfolioInput(AS_OF, "USD", 0.0, (Holding(1, "Z", 1e10),), {1: d}))
    assert s.status is Status.INVALID_INPUT and any("not finite" in e for e in s.errors)


def test_snapshot_is_deterministic() -> None:
    assert snapshot(portfolio()) == snapshot(portfolio())
