"""Shared helpers: time to expiry, premium, liquidity filter, lognormal probability."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime

from pqp.options_intel.contracts import OptionContract

SECONDS_PER_YEAR = 365.0 * 86400.0
CLOSE_HOUR_UTC = 21  # 16:00 New York in winter; one hour early in summer (accepted, ACT/365)


@dataclass(frozen=True)
class Liquidity:
    """Design section 2: OI >= 100, volume >= 10, bid/ask spread <= 10 % of the mid."""

    min_open_interest: float = 100.0
    min_volume: float = 10.0
    max_spread_of_mid: float = 0.10


DEFAULT_LIQUIDITY = Liquidity()


def years_to(expiry: date, now: datetime) -> float:
    close = datetime(expiry.year, expiry.month, expiry.day, CLOSE_HOUR_UTC, tzinfo=UTC)
    return (close - now).total_seconds() / SECONDS_PER_YEAR


def days_to(expiry: date, now: datetime) -> float:
    return years_to(expiry, now) * 365.0


def premium(c: OptionContract) -> float | None:
    """Mid when the quote is two-sided, otherwise None (a last trade can be hours old)."""
    return c.mid


def illiquid_reasons(c: OptionContract, rule: Liquidity = DEFAULT_LIQUIDITY) -> list[str]:
    out = []
    if c.open_interest is None or c.open_interest < rule.min_open_interest:
        out.append("LOW_OPEN_INTEREST")
    if c.volume is None or c.volume < rule.min_volume:
        out.append("LOW_VOLUME")
    mid = c.mid
    if mid is None or c.ask is None or c.bid is None:
        out.append("NO_TWO_SIDED_QUOTE")
    elif mid <= 0 or (c.ask - c.bid) / mid > rule.max_spread_of_mid:
        out.append("WIDE_SPREAD")
    return out


def ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def prob_above(s: float, level: float, t: float, sigma: float, drift: float) -> float | None:
    """P(S_T > level) for a lognormal price with annual drift `drift` and volatility `sigma`."""
    if not (s > 0 and level > 0 and t > 0 and sigma > 0):
        return None
    vt = sigma * math.sqrt(t)
    return ncdf((math.log(s / level) + (drift - 0.5 * sigma * sigma) * t) / vt)


def finite(v: float | None) -> bool:
    return v is not None and math.isfinite(v)
