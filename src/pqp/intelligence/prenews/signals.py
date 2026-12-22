"""Signal model. A Signal is ONE observed anomaly with its own times:
`observed_at` = market time the data describes; `known_at` = when it was available to us (a replay
may use a signal only at t >= known_at). `independence_group` groups signals that are NOT
independent evidence (e.g. NVDA relative volume and NVDA price velocity come from the same tape;
all quotes of one Kalshi event are one group) - levels count each group once."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class Family(StrEnum):
    PREDICTION_MARKET = "PREDICTION_MARKET"
    NEWS = "NEWS"
    STOCK = "STOCK"
    OPTIONS = "OPTIONS"
    CROSS_ASSET = "CROSS_ASSET"
    CORPORATE = "CORPORATE"  # official filings / press releases (verification, not anomaly)


@dataclass(frozen=True, slots=True)
class Signal:
    family: Family
    kind: str  # e.g. probability_change, relative_volume, news_cluster, official_filing
    subject: str  # ticker / market / entity
    event_key: str  # event cluster the signal belongs to (e.g. "NVDA:LEADERSHIP")
    independence_group: str
    observed_at: datetime
    known_at: datetime
    source: str
    strength: float  # robust z (or z-equivalent of a percentile); >= threshold qualifies
    value: float | None = None
    percentile: float | None = None
    baseline_n: int = 0
    reliability: float = 0.5
    persistence: int = 1
    flags: tuple[str, ...] = ()
    evidence: str = ""
    category: str | None = None  # LEADERSHIP / M&A / ... (news / corporate signals)
    official: bool = False  # a primary official source (8-K, press release) - verification
    affected: tuple[str, ...] = field(default=())
