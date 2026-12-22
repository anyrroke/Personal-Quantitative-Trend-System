"""Quality status for adjusted-close rows (SPLIT_DIVIDEND), inherited safely from the
primary bar (same instrument, source, interval, bar_start_ts; basis SPLIT).

Rules (approved in Phase 3B-R1):
* no primary bar                 -> UNCHECKED (never VALID)
* adjusted close missing         -> INVALID
* primary INVALID / SUSPECT / UNCHECKED -> same status (inherited)
* primary VALID                  -> VALID only if the adjustment checks pass:
    - factor = adj_close / close is in (0, 1 + tol]
    - the factor never decreases going forward in time
    - every factor increase coincides with a dividend-type corporate action whose ex-date
      falls between the previous bar and the end of this bar's period
  otherwise SUSPECT with the reason recorded.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from pqp.calendar import ExchangeCalendar
from pqp.core.enums import CorporateActionType, Interval, QualityStatus
from pqp.core.models import Bar, CorporateAction

FACTOR_TOLERANCE = Decimal("0.0001")  # relative; Yahoo floats are rounded to ~1e-6
DIVIDEND_TYPES = frozenset(
    {
        CorporateActionType.CASH_DIVIDEND,
        CorporateActionType.STOCK_DIVIDEND,
        CorporateActionType.SPINOFF,
    }
)
SCORES: Mapping[QualityStatus, int | None] = {
    QualityStatus.VALID: 100,
    QualityStatus.SUSPECT: 50,
    QualityStatus.INVALID: 0,
    QualityStatus.UNCHECKED: None,
}


@dataclass(frozen=True, slots=True)
class PrimaryState:
    close: Decimal | None
    status: QualityStatus


@dataclass
class AdjustedDecision:
    bar_start_ts: datetime
    status: QualityStatus
    reasons: list[str] = field(default_factory=list)
    primary_status: QualityStatus | None = None
    factor: Decimal | None = None

    @property
    def score(self) -> int | None:
        return SCORES[self.status]


def _period_end(interval: Interval, day: date) -> date:
    if interval is Interval.W1:
        return day - timedelta(days=day.weekday()) + timedelta(days=6)
    if interval is Interval.MO1:
        return (day.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    return day


def adjusted_statuses(
    primary: Mapping[datetime, PrimaryState],
    adjusted: Sequence[Bar],
    actions: Sequence[CorporateAction],
    interval: Interval,
    calendar: ExchangeCalendar,
) -> dict[datetime, AdjustedDecision]:
    dividend_days = sorted({a.ex_date for a in actions if a.action_type in DIVIDEND_TYPES})
    decisions: dict[datetime, AdjustedDecision] = {}
    prev_factor: Decimal | None = None
    prev_day: date | None = None
    for row in sorted(adjusted, key=lambda b: b.bar_start_ts):
        ts = row.bar_start_ts
        p = primary.get(ts)
        if p is None:
            decisions[ts] = AdjustedDecision(ts, QualityStatus.UNCHECKED, ["no primary bar"])
            continue
        d = AdjustedDecision(ts, QualityStatus.VALID, primary_status=p.status)
        decisions[ts] = d
        if row.close is None:
            d.status, d.reasons = QualityStatus.INVALID, ["adjusted close missing"]
            continue
        factor = row.close / p.close if p.close and p.close > 0 else None
        d.factor = factor
        day = calendar.local_date(ts)
        if p.status is not QualityStatus.VALID:
            d.status, d.reasons = p.status, [f"inherited {p.status.value} from primary bar"]
        elif factor is None:
            d.status, d.reasons = QualityStatus.UNCHECKED, ["primary close unusable for factor"]
        elif factor <= 0 or factor > 1 + FACTOR_TOLERANCE:
            d.status, d.reasons = (
                QualityStatus.SUSPECT,
                [f"adjustment factor {factor:.6f} outside (0, 1]"],
            )
        elif prev_factor is not None and factor < prev_factor * (1 - FACTOR_TOLERANCE):
            d.status = QualityStatus.SUSPECT
            d.reasons = [f"adjustment factor decreased {prev_factor:.6f} -> {factor:.6f}"]
        elif prev_factor is not None and factor > prev_factor * (1 + FACTOR_TOLERANCE):
            end = _period_end(interval, day)
            explained = any(
                (prev_day is None or prev_day < ex) and ex <= end for ex in dividend_days
            )
            if not explained:
                d.status = QualityStatus.SUSPECT
                d.reasons = [
                    f"adjustment factor rose {prev_factor:.6f} -> {factor:.6f} "
                    "without a dividend ex-date in the period"
                ]
        # The next row is compared against this factor unless it looks corrupt (out of range
        # or a decrease). An unexplained *rise* is flagged on its own bar but adopted as the new
        # level, so one missing dividend record cannot make all later rows SUSPECT.
        corrupt = (
            factor is None
            or not 0 < factor <= 1 + FACTOR_TOLERANCE
            or (prev_factor is not None and factor < prev_factor * (1 - FACTOR_TOLERANCE))
        )
        if not corrupt:
            prev_factor, prev_day = factor, day
    return decisions
