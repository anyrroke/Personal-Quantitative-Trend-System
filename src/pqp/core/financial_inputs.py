"""Inputs fetched for a valuation (financial facts and market quotes) as plain data.

Shared by the runtime (which fetches them) and the valuation engine (which reads them), so
neither has to import the other (phase9 layering). No I/O here."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from itertools import pairwise


@dataclass(frozen=True, slots=True)
class Fact:
    """One reported value (one filing, one metric, one period)."""

    metric: str
    period_end: date
    value: float
    published_at: datetime
    known_at: datetime | None = None
    period_start: date | None = None  # None = instant (balance sheet)
    tag: str = ""


@dataclass(frozen=True, slots=True)
class Quote:
    value: float
    on: date
    source: str
    received_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class MarketInputs:
    price: Quote | None = None
    price_1y_ago: Quote | None = None
    risk_free: Quote | None = None  # DGS10 as a fraction (0.0415)
    beta: Quote | None = None
    shares_outstanding: Fact | None = None  # cover page (dei), latest


@dataclass(frozen=True, slots=True)
class Consensus:
    """Analyst consensus as published by one source (street-v1 input; never our own forecast).
    "current" / "next" = the source's 0y / +1y fiscal years; year_ago = the year before 0y."""

    source: str
    received_at: datetime
    target_mean: float | None = None
    target_median: float | None = None
    target_low: float | None = None
    target_high: float | None = None
    analysts: int | None = None
    eps_current: float | None = None
    eps_next: float | None = None
    eps_year_ago: float | None = None
    eps_analysts: int | None = None
    revenue_current: float | None = None
    revenue_next: float | None = None
    revenue_year_ago: float | None = None
    recommendations: tuple[tuple[str, int], ...] = ()
    forward_pe: float | None = None
    trailing_pe: float | None = None
    ev_to_ebitda: float | None = None


@dataclass(frozen=True, slots=True)
class FinancialsBundle:
    """Everything fetched for one symbol (runtime fills it; services and engines read it)."""

    symbol: str
    fetched_at: datetime
    facts: tuple[Fact, ...] = ()
    market: MarketInputs = field(default_factory=MarketInputs)
    name: str | None = None
    cik: str | None = None
    sic: str | None = None
    sic_description: str | None = None
    sources: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()  # why something is missing (fetch errors, not an SEC filer ...)
    # crosscheck-v1: the same figures from independent sources (never used as values)
    price_checks: tuple[Quote, ...] = ()  # last close from other price sources
    crosscheck_facts: tuple[Fact, ...] = ()  # e.g. Alpha Vantage annual revenue / net income
    # street-v1 inputs
    consensus: Consensus | None = None
    sector_pe: Quote | None = None  # trailing P/E of the sector ETF (sector-map-v1)
    market_pe: Quote | None = None  # trailing P/E of SPY


def beta_from_closes(stock: Sequence[tuple[date, float]], market: Sequence[tuple[date, float]],
                     step: int = 5, min_points: int = 40) -> float | None:  # fmt: skip
    """OLS beta of non-overlapping `step`-session returns on shared dates (None if too short)."""
    m = dict(market)
    both = [(d, c, m[d]) for d, c in sorted(stock) if d in m and c > 0 and m[d] > 0]
    pts = both[::step]
    rs = [(b[1] / a[1] - 1, b[2] / a[2] - 1) for a, b in pairwise(pts)]
    if len(rs) < min_points:
        return None
    mx = sum(x for _, x in rs) / len(rs)
    my = sum(y for y, _ in rs) / len(rs)
    var = sum((x - mx) ** 2 for _, x in rs)
    if var == 0:
        return None
    return sum((x - mx) * (y - my) for y, x in rs) / var


def price_near(bars: Sequence[tuple[date, float]], target: date, tolerance: int = 7
               ) -> tuple[date, float] | None:  # fmt: skip
    """The last close on or before `target`, if no older than `tolerance` days."""
    best = None
    for d, c in bars:
        if d <= target and (best is None or d > best[0]):
            best = (d, c)
    return best if best is not None and (target - best[0]) <= timedelta(days=tolerance) else None


__all__ = [
    "Consensus",
    "Fact",
    "FinancialsBundle",
    "MarketInputs",
    "Quote",
    "beta_from_closes",
    "price_near",
]
