"""Step 1: input validation (synthetic test data)."""

from datetime import datetime, timedelta

import pytest

from pqp.core.enums import AssetType, Interval, PriceAdjustment
from pqp.factors.types import BarPoint, FactorInput, PriceSeries
from pqp.factors.validation import (
    FactorInputError,
    bar_problem,
    input_digest,
    validate_bars,
    validate_input,
)
from tests.unit.factors.synthetic import AS_OF, UTC_NOON

T = UTC_NOON


def bar(**kw: object) -> BarPoint:
    base: dict[str, object] = {
        "ts": T, "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5, "volume": 100.0
    }  # fmt: skip
    base.update(kw)
    return BarPoint(**base)  # type: ignore[arg-type]


@pytest.mark.parametrize(("kw", "problem"), [
    ({"close": float("nan")}, "non-finite price"),
    ({"high": float("inf")}, "non-finite price"),
    ({"low": 0.0}, "non-positive price"),
    ({"open": -1.0, "low": -2.0}, "non-positive price"),
    ({"high": 8.0, "low": 9.0, "open": 8.5, "close": 8.5}, "high below low"),
    ({"close": 12.0}, "open/close outside high-low range"),
    ({"volume": -1.0}, "invalid volume"),
    ({"volume": float("nan")}, "invalid volume"),
    ({"ts": datetime(2026, 11, 13, 12, 0)}, "naive timestamp"),  # noqa: DTZ001
])  # fmt: skip
def test_bad_bars_are_named(kw: dict[str, object], problem: str) -> None:
    assert bar_problem(bar(**kw)) == problem


def test_good_bar_and_missing_volume_are_valid() -> None:
    assert bar_problem(bar()) is None and bar_problem(bar(volume=None)) is None


def series(bars: tuple[BarPoint, ...]) -> PriceSeries:
    return PriceSeries(1, "ZZ", AssetType.STOCK, Interval.D1, PriceAdjustment.SPLIT, "t", bars)


def test_validation_drops_invalid_provisional_and_all_duplicates() -> None:
    bars = (
        bar(ts=T + timedelta(days=2)),
        bar(ts=T),
        bar(ts=T + timedelta(days=1)),
        bar(ts=T + timedelta(days=1), close=10.0),  # duplicate timestamp: both dropped
        bar(ts=T + timedelta(days=3), close=float("nan")),
        bar(ts=T + timedelta(days=4), is_final=False),
    )
    v = validate_bars(series(bars))
    assert [b.ts for b in v.bars] == [T, T + timedelta(days=2)]  # sorted ascending
    assert (v.invalid, v.duplicate, v.provisional, v.total) == (1, 2, 1, 6)


def test_naive_as_of_and_mismatched_interval_are_refused() -> None:
    with pytest.raises(FactorInputError):
        validate_input(FactorInput(as_of=datetime(2026, 11, 13), series={}))  # noqa: DTZ001
    with pytest.raises(FactorInputError):
        validate_input(FactorInput(as_of=AS_OF, series={Interval.W1: series((bar(),))}))


def test_digest_is_deterministic_and_input_sensitive() -> None:
    a = FactorInput(as_of=AS_OF, series={Interval.D1: series((bar(),))})
    b = FactorInput(as_of=AS_OF, series={Interval.D1: series((bar(),))})
    c = FactorInput(as_of=AS_OF, series={Interval.D1: series((bar(close=10.4),))})
    assert input_digest(a) == input_digest(b) != input_digest(c)
    assert input_digest(a).startswith("sha256:")
