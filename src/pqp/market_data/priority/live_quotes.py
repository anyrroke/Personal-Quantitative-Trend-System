"""Curated (best-value) live quote per instrument across providers (Phase 3E-R1, 2026-12-13).

The consolidation step that `resolver.py` defers to: every provider's latest observation is
kept as it is; this module only SELECTS one per instrument, says why, and says why each other
source was not selected. Nothing is overwritten or merged.

Eligibility (a source that fails any of these is never selected, with the reason recorded):
  quality VALID (SUSPECT / INVALID / UNCHECKED excluded); a last price; provider health not
  UNAVAILABLE; received within `max_age`; freshness not STALE / FUTURE (assess_latency).
Ranking of the eligible sources (first difference decides):
  1. feed type: REALTIME > DELAYED > UNKNOWN > frozen (UNKNOWN is never treated as real time);
  2. a vendor event time (VENDOR_AWARE / VENDOR_NAIVE_ASSUMED_UTC) over receipt time only;
  3. provider health: HEALTHY > UNKNOWN > DEGRADED;
  4. configured source priority (`resolve_sources` over PriorityRule rows; unlisted last);
  5. newer event time / receipt.
Conflicts: every alternative's last price is compared with the selected one; a relative
difference above `divergence` raises a PRICE_DIVERGENCE finding (feed types or time bases
that make the comparison meaningless are reported NOT_COMPARABLE instead). No eligible
source -> no curated quote (INSUFFICIENT_DATA) with every source's exclusion reason."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from pqp.core.enums import AssetType, DataCategory, QualityStatus
from pqp.market_data.brokers.quality import Freshness, assess_latency
from pqp.market_data.priority.resolver import PriorityRule, resolve_sources
from pqp.market_data.providers.base import FeedType, QuoteObservation, TimestampBasis

RULE_VERSION = "live-quote-curation-v1"
FEED_RANK = {FeedType.REALTIME: 0, FeedType.DELAYED: 1, FeedType.UNKNOWN: 2,
             FeedType.HISTORICAL: 3, FeedType.FROZEN: 4, FeedType.DELAYED_FROZEN: 5}  # fmt: skip
HEALTH_RANK = {"HEALTHY": 0, "UNKNOWN": 1, "DEGRADED": 2}
EVENT_TIME_BASES = (TimestampBasis.VENDOR_AWARE, TimestampBasis.VENDOR_NAIVE_ASSUMED_UTC)


@dataclass(frozen=True)
class Candidate:
    """One provider's latest observation of one instrument."""

    provider: str
    instrument_id: int
    symbol: str  # that provider's vendor symbol
    observation: QuoteObservation
    quality: QualityStatus
    event_time: datetime | None
    received_at: datetime
    health: str = "UNKNOWN"  # HealthStatus value of the provider


@dataclass
class Alternative:
    provider: str
    symbol: str
    last: Decimal | None
    feed: str
    timestamp_basis: str
    quality: str
    freshness: str
    health: str
    event_time: datetime | None
    received_at: datetime
    eligible: bool
    reason: str  # why it was not selected (exclusion or lower rank)
    difference_pct: Decimal | None = None
    comparison: str = "NOT_COMPARED"  # AGREES / PRICE_DIVERGENCE / NOT_COMPARABLE


@dataclass
class CuratedQuote:
    instrument_id: int
    status: str  # CURATED / INSUFFICIENT_DATA
    selected: Alternative | None
    selection_reason: str
    alternatives: list[Alternative] = field(default_factory=list)
    findings: list[str] = field(default_factory=list)
    rule_version: str = RULE_VERSION


def _rank_reason(sel: Alternative, other: Alternative, order: Sequence[str]) -> str:
    if FEED_RANK.get(FeedType(other.feed), 9) != FEED_RANK.get(FeedType(sel.feed), 9):
        return f"feed {other.feed} ranks below {sel.feed}"
    if (other.event_time is None) != (sel.event_time is None):
        return "no vendor event time (receipt time only)"
    if HEALTH_RANK.get(other.health, 9) != HEALTH_RANK.get(sel.health, 9):
        return f"provider health {other.health} below {sel.health}"
    if _prio(other.provider, order) != _prio(sel.provider, order):
        return "lower configured source priority"
    return "older observation"


def _prio(provider: str, order: Sequence[str]) -> int:
    return order.index(provider) if provider in order else len(order)


def _exclusion(c: Candidate, now: datetime, max_age: timedelta,
               fresh: Freshness) -> str | None:  # fmt: skip
    q = c.observation.quote
    if c.quality is not QualityStatus.VALID:
        return f"quality {c.quality.value}"
    if q.last_price is None:
        return "no last price"
    if c.health == "UNAVAILABLE":
        return "provider UNAVAILABLE"
    if now - c.received_at > max_age:
        age, limit = int((now - c.received_at).total_seconds()), int(max_age.total_seconds())
        return f"received {age} s ago (> {limit} s)"
    if fresh in (Freshness.STALE, Freshness.FUTURE):
        return f"freshness {fresh.value}"
    return None


def curate(candidates: Iterable[Candidate], now: datetime, *,
           rules: Sequence[PriorityRule] = (), asset_type: AssetType = AssetType.STOCK,
           max_age: timedelta = timedelta(minutes=5),
           divergence: Decimal = Decimal("0.005")) -> dict[int, CuratedQuote]:  # fmt: skip
    by_instrument: dict[int, list[Candidate]] = {}
    for c in candidates:
        by_instrument.setdefault(c.instrument_id, []).append(c)
    out: dict[int, CuratedQuote] = {}
    for iid, cands in sorted(by_instrument.items()):
        order = resolve_sources(rules, DataCategory.QUOTE, asset_type=asset_type,
                                instrument_id=iid)  # fmt: skip
        alts = []
        for c in cands:
            fresh = assess_latency(c.observation, asset_type).freshness
            why = _exclusion(c, now, max_age, fresh)
            et = c.event_time if c.observation.timestamp_basis in EVENT_TIME_BASES else None
            alts.append(Alternative(
                provider=c.provider, symbol=c.symbol, last=c.observation.quote.last_price,
                feed=c.observation.feed.value,
                timestamp_basis=c.observation.timestamp_basis.value, quality=c.quality.value,
                freshness=fresh.value, health=c.health, event_time=et,
                received_at=c.received_at, eligible=why is None, reason=why or ""))  # fmt: skip
        eligible = [a for a in alts if a.eligible]
        if not eligible:
            out[iid] = CuratedQuote(iid, "INSUFFICIENT_DATA", None,
                                    "no source meets the quality rules", alts)  # fmt: skip
            continue
        eligible.sort(key=lambda a: (
            FEED_RANK.get(FeedType(a.feed), 9), a.event_time is None,
            HEALTH_RANK.get(a.health, 9), _prio(a.provider, order),
            -(a.event_time or a.received_at).timestamp()))  # fmt: skip
        sel = eligible[0]
        sel.reason = "selected"
        reason = (f"{sel.provider}: feed {sel.feed}, "
                  f"{'vendor event time' if sel.event_time else 'receipt time only'}, "
                  f"health {sel.health}, quality {sel.quality}"
                  + (f", priority #{order.index(sel.provider) + 1}" if sel.provider in order
                     else ""))  # fmt: skip
        findings = []
        for a in alts:
            if a is sel:
                continue
            if a.eligible:
                a.reason = _rank_reason(sel, a, order)
            _compare(sel, a, divergence)
            if a.comparison == "PRICE_DIVERGENCE":
                findings.append(f"PRICE_DIVERGENCE {a.provider} vs {sel.provider}: "
                                f"{a.difference_pct}%")  # fmt: skip
        alts.sort(key=lambda a: (a is not sel, not a.eligible, a.provider))
        out[iid] = CuratedQuote(iid, "CURATED", sel, reason, alts, findings)
    return out


def _compare(sel: Alternative, a: Alternative, tol: Decimal) -> None:
    if sel.last is None or a.last is None or sel.last == 0:
        a.comparison = "NOT_COMPARED"
        return
    a.difference_pct = round((a.last - sel.last) / sel.last * 100, 4)
    frozen = {FeedType.FROZEN.value, FeedType.DELAYED_FROZEN.value}
    if (a.feed in frozen) != (sel.feed in frozen) or (
            FeedType.DELAYED.value in (a.feed, sel.feed) and a.feed != sel.feed):  # fmt: skip
        a.comparison = "NOT_COMPARABLE"  # a delayed / frozen value may differ legitimately
        return
    a.comparison = "PRICE_DIVERGENCE" if abs(a.difference_pct) > tol * 100 else "AGREES"


def load_rules(entries: Iterable[Mapping[str, Any]]) -> list[PriorityRule]:
    """PriorityRule rows from a configuration list (config/quote_priority.yaml)."""
    return [PriorityRule(data_category=DataCategory.QUOTE, source=str(e["source"]),
                         priority=int(e["priority"]),
                         asset_type=AssetType(e["asset_type"]) if e.get("asset_type") else None)
            for e in entries]  # fmt: skip


def as_json(c: CuratedQuote) -> dict[str, Any]:
    def alt(a: Alternative) -> dict[str, Any]:
        return {"provider": a.provider, "symbol": a.symbol,
                "last": None if a.last is None else float(a.last), "feed": a.feed,
                "timestamp_basis": a.timestamp_basis, "quality": a.quality,
                "freshness": a.freshness, "health": a.health,
                "event_time": a.event_time.isoformat() if a.event_time else None,
                "received_at": a.received_at.isoformat(), "eligible": a.eligible,
                "reason": a.reason, "comparison": a.comparison,
                "difference_pct": (None if a.difference_pct is None
                                   else float(a.difference_pct))}  # fmt: skip

    return {"instrument_id": c.instrument_id, "status": c.status,
            "selected": alt(c.selected) if c.selected else None,
            "selection_reason": c.selection_reason,
            "alternatives": [alt(a) for a in c.alternatives if a is not c.selected],
            "findings": c.findings, "rule_version": c.rule_version}  # fmt: skip
