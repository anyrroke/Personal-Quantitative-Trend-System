"""Fiscal calendars and period classification (pure date arithmetic).

A company's fiscal year is identified by the calendar year in which it ENDS (e.g. a fiscal
year ending 2024-09-28 is FY2024). 52/53-week years end within a few days of the nominal
month-day, hence the tolerance. Never compare companies by calendar year labels.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum

FYE_TOLERANCE_DAYS = 10  # 52/53-week fiscal years drift a few days around the nominal date


class PeriodKind(StrEnum):
    INSTANT = "INSTANT"
    QUARTER = "QUARTER"  # ~3 months
    HALF_YEAR = "HALF_YEAR"  # ~6 months year-to-date
    NINE_MONTHS = "NINE_MONTHS"  # ~9 months year-to-date
    ANNUAL = "ANNUAL"  # ~12 months
    OTHER = "OTHER"  # anything else: never mixed with the standard kinds


# inclusive day ranges (end - start + 1); generous for 13/14-week quarters and 53-week years
_RANGES = (
    (PeriodKind.QUARTER, 80, 100),
    (PeriodKind.HALF_YEAR, 170, 200),
    (PeriodKind.NINE_MONTHS, 260, 290),
    (PeriodKind.ANNUAL, 350, 380),
)


def classify_duration(start: date | None, end: date) -> PeriodKind:
    if start is None:
        return PeriodKind.INSTANT
    days = (end - start).days + 1
    for kind, lo, hi in _RANGES:
        if lo <= days <= hi:
            return kind
    return PeriodKind.OTHER


def parse_fye(mmdd: str | None) -> tuple[int, int] | None:
    """SEC `fiscalYearEnd` 'MMDD' -> (month, day); None if absent or malformed."""
    if not mmdd or len(mmdd) != 4 or not mmdd.isdigit():
        return None
    month, day = int(mmdd[:2]), int(mmdd[2:])
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    return month, day


def _fye_in(year: int, fye: tuple[int, int]) -> date:
    month, day = fye
    for d in range(day, 27, -1):  # clip 29/30/31 to the month's last day
        try:
            return date(year, month, d)
        except ValueError:
            continue
    return date(year, month, 28)


@dataclass(frozen=True, slots=True)
class FiscalPosition:
    fiscal_year: int
    quarter: int  # 1..4: which fiscal quarter the date closes (4 = fiscal year end)
    year_start: date
    year_end: date


def fiscal_position(period_end: date, fye: tuple[int, int]) -> FiscalPosition:
    """Fiscal year and quarter that `period_end` closes, for a fiscal year end (month, day)."""
    for year in (period_end.year - 1, period_end.year, period_end.year + 1):
        end = _fye_in(year, fye)
        if end >= period_end - timedelta(days=FYE_TOLERANCE_DAYS):
            start = _fye_in(year - 1, fye) + timedelta(days=1)
            elapsed = (period_end - start).days + 1
            quarter = min(4, max(1, round(elapsed / 91.31)))
            return FiscalPosition(year, quarter, start, end)
    raise ValueError(f"no fiscal year found for {period_end} with year end {fye}")
