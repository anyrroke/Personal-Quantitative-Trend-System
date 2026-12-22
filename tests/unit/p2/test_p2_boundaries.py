"""P2 boundary cases found in the R1 self-review and fixed in the P2 phase (SYNTHETIC data).

* known_at must also hide LATER observations of an already known record (audit view leak);
* DST: end-of-day publication rules on the switch days, and the repeated hour when DST ends
  (the later reading of an ambiguous acceptance time is the conservative one).
"""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from pqp.market_data.pit.store import PitVersion, PointInTimeStore
from pqp.market_data.providers.fred import vintage_publication
from pqp.market_data.providers.sec_edgar import publication_time

KEY = ("x", "e", "f", (date(2025, 1, 1),))
PUB = datetime(2025, 1, 2, tzinfo=UTC)


def t(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


def test_known_at_hides_later_observations_of_a_known_record() -> None:
    s = PointInTimeStore()
    s.add_many([PitVersion(*KEY, Decimal("460"), PUB, t(2025, 1, 3), "S"),
                PitVersion(*KEY, Decimal("460.0"), PUB, t(2025, 3, 1), "S")])  # fmt: skip
    (early,) = s.records(KEY, t(2025, 1, 10))
    assert early.raw_values == ("460",) and len(early.observations) == 1
    (late,) = s.records(KEY, t(2025, 3, 1))
    assert late.raw_values == ("460", "460.0")
    (full,) = s.records(KEY)
    assert full.raw_values == ("460", "460.0") and early.record_id == full.record_id
    assert s.records(KEY, t(2025, 1, 2)) == []  # not known yet at all


@pytest.mark.parametrize(("filed", "expected"), [
    (date(2025, 3, 8), t(2025, 3, 9, 5)),    # next midnight still EST (UTC-5)
    (date(2025, 3, 9), t(2025, 3, 10, 4)),   # spring-forward day: next midnight is EDT
    (date(2025, 11, 1), t(2025, 11, 2, 4)),  # next midnight still EDT (UTC-4)
    (date(2025, 11, 2), t(2025, 11, 3, 5)),  # fall-back day: next midnight is EST
])  # fmt: skip
def test_sec_filing_date_end_of_day_across_dst(filed: date, expected: datetime) -> None:
    accepted, published = publication_time(None, filed)
    assert accepted is None and published == expected


def test_sec_ambiguous_acceptance_hour_takes_the_later_reading() -> None:
    accepted, published = publication_time("2025-11-02T01:30:00.000Z", date(2025, 11, 2))
    # 01:30 happens twice in New York that night: 05:30Z (EDT) and 06:30Z (EST) -> later one
    assert accepted == published == t(2025, 11, 2, 6, 30)
    normal, _ = publication_time("2025-11-03T16:05:00.000Z", date(2025, 11, 3))
    assert normal == t(2025, 11, 3, 21, 5)  # EST: 16:05 ET is later than 16:05Z


@pytest.mark.parametrize(("vintage", "expected"), [
    (date(2025, 3, 8), t(2025, 3, 9, 6)),    # CST (UTC-6)
    (date(2025, 3, 9), t(2025, 3, 10, 5)),   # CDT (UTC-5)
    (date(2025, 11, 1), t(2025, 11, 2, 5)),
    (date(2025, 11, 2), t(2025, 11, 3, 6)),
])  # fmt: skip
def test_fred_vintage_end_of_day_across_dst(vintage: date, expected: datetime) -> None:
    assert vintage_publication(vintage) == expected
