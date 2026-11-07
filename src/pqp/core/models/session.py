"""Market session model shared by the calendar, quality checks and (later) the UI."""

from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True, slots=True)
class TradingSession:
    """One exchange trading day in UTC. Pre/post are None when the venue has no extended hours."""

    session_date: date
    pre_open: datetime | None
    regular_open: datetime
    regular_close: datetime
    post_close: datetime | None
    is_early_close: bool

    @property
    def extended_open(self) -> datetime:
        return self.pre_open or self.regular_open

    @property
    def extended_close(self) -> datetime:
        return self.post_close or self.regular_close
