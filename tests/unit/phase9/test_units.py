"""Contract units (api-contract.md section 1): `*_pct` fields are PERCENT, other ratios fractions.
Regression for a front-end / back-end mismatch found in integration (2026-12-03)."""

from datetime import UTC, date, datetime

import pytest

from pqp.services.bars import LastClose


def test_change_pct_is_in_percent() -> None:
    c = LastClose(102.5, 100.0, date(2026, 11, 30), datetime(2026, 11, 30, 21, tzinfo=UTC))
    assert c.change_pct == pytest.approx(2.5)  # 2.5 %, not 0.025


@pytest.mark.parametrize("prev", [None, 0.0, -1.0])
def test_change_pct_without_a_valid_previous_close_is_unknown(prev: float | None) -> None:
    c = LastClose(102.5, prev, date(2026, 11, 30), datetime(2026, 11, 30, 21, tzinfo=UTC))
    assert c.change_pct is None
