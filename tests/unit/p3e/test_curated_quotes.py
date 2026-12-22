"""Curated live quote selection across providers (Phase 3E-R1, 2026-12-13): eligibility,
ranking, reasons, divergence findings, no selection when nothing qualifies. SYNTHETIC
observations; no network."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from pqp.core.enums import QualityStatus
from pqp.core.models import Quote
from pqp.market_data.priority.live_quotes import Candidate, as_json, curate, load_rules
from pqp.market_data.providers.base import (
    Entitlement,
    FeedType,
    QuoteObservation,
    TimestampBasis,
)

NOW = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
AWARE, RECEIVED = TimestampBasis.VENDOR_AWARE, TimestampBasis.RECEIVED
RULES = load_rules([{"source": "longbridge", "priority": 1}, {"source": "ibkr", "priority": 2},
                    {"source": "yahoo_market", "priority": 3}])  # fmt: skip


def cand(provider: str, last: str | None = "100", feed: FeedType = FeedType.REALTIME,
         basis: TimestampBasis = AWARE, lag_s: float = 1.0, quality: QualityStatus =
         QualityStatus.VALID, health: str = "HEALTHY", age_s: float = 0.0,
         iid: int = 1) -> Candidate:  # fmt: skip
    received = NOW - timedelta(seconds=age_s)
    event = received - timedelta(seconds=lag_s)
    q = Quote(source=provider, source_ts=event, received_at=received, instrument_id=iid,
              last_price=Decimal(last) if last else None)  # fmt: skip
    obs = QuoteObservation(q, "AAPL", "USD", None, feed, Entitlement.UNKNOWN, basis)
    return Candidate(provider, iid, "AAPL", obs, quality,
                     None if basis is RECEIVED else event, received, health)  # fmt: skip


def one(*cands: Candidate, **kw: Any) -> Any:
    return curate(cands, NOW, rules=RULES, **kw)[1]


def test_realtime_with_event_time_beats_receipt_time_only_source() -> None:
    c = one(cand("yahoo_market", "100.02", FeedType.UNKNOWN, RECEIVED),
            cand("longbridge", "100.00"))  # fmt: skip
    assert c.status == "CURATED" and c.selected.provider == "longbridge"
    (yahoo,) = [a for a in c.alternatives if a.provider == "yahoo_market"]
    assert yahoo.eligible and yahoo.reason == "feed UNKNOWN ranks below REALTIME"
    assert "vendor event time" in c.selection_reason


def test_unknown_feed_is_never_promoted_and_receipt_time_is_never_an_event_time() -> None:
    c = one(cand("yahoo_market", "100", FeedType.UNKNOWN, RECEIVED))
    assert c.selected.feed == "UNKNOWN" and c.selected.event_time is None
    assert "receipt time only" in c.selection_reason


def test_delayed_ranks_below_realtime_and_is_not_compared_as_a_divergence() -> None:
    c = one(cand("ibkr", "101.50", FeedType.DELAYED, lag_s=900), cand("longbridge", "100"))
    assert c.selected.provider == "longbridge"
    (ib,) = [a for a in c.alternatives if a.provider == "ibkr"]
    assert ib.comparison == "NOT_COMPARABLE" and c.findings == []


def test_health_then_priority_break_ties_between_equal_feeds() -> None:
    degraded = one(cand("longbridge", health="DEGRADED"), cand("ibkr"))
    assert degraded.selected.provider == "ibkr"
    assert degraded.alternatives[1].reason == "provider health DEGRADED below HEALTHY"
    tie = one(cand("ibkr"), cand("longbridge"))
    assert tie.selected.provider == "longbridge"
    assert [a.reason for a in tie.alternatives if a.provider == "ibkr"] == [
        "lower configured source priority"
    ]


def test_ineligible_sources_are_excluded_with_their_reason() -> None:
    c = one(cand("longbridge", quality=QualityStatus.SUSPECT),
            cand("ibkr", health="UNAVAILABLE"),
            cand("yahoo_market", age_s=900),  # snapshot too old
            cand("other", last=None))  # fmt: skip
    assert c.status == "INSUFFICIENT_DATA" and c.selected is None
    reasons = {a.provider: a.reason for a in c.alternatives}
    assert reasons["longbridge"] == "quality SUSPECT"
    assert reasons["ibkr"] == "provider UNAVAILABLE"
    assert reasons["yahoo_market"].startswith("received 900 s ago")
    assert reasons["other"] == "no last price"


def test_stale_or_future_quotes_are_not_selected() -> None:
    c = one(cand("longbridge", lag_s=-600), cand("ibkr", "100.10"))  # event time 10 min ahead
    assert c.selected.provider == "ibkr"
    assert [a.reason for a in c.alternatives if a.provider == "longbridge"] == ["freshness FUTURE"]


def test_price_divergence_is_a_finding_and_both_observations_are_kept() -> None:
    c = one(cand("longbridge", "100.00"), cand("ibkr", "101.00"))
    assert c.selected.last == Decimal("100.00")
    (ib,) = [a for a in c.alternatives if a.provider == "ibkr"]
    assert ib.last == Decimal("101.00") and ib.comparison == "PRICE_DIVERGENCE"
    assert ib.difference_pct == Decimal("1.0000") and len(c.findings) == 1
    agree = one(cand("longbridge", "100.00"), cand("ibkr", "100.20"))
    assert agree.findings == [] and agree.alternatives[1].comparison == "AGREES"


def test_instruments_are_curated_independently_and_json_names_every_source() -> None:
    out = curate([cand("longbridge", iid=1), cand("yahoo_market", "50", FeedType.UNKNOWN,
                                                   RECEIVED, iid=2)], NOW, rules=RULES)  # fmt: skip
    assert out[1].selected.provider == "longbridge"
    assert out[2].selected.provider == "yahoo_market"
    j = as_json(out[1])
    assert j["selected"]["provider"] == "longbridge" and j["alternatives"] == []
    assert j["rule_version"] == "live-quote-curation-v1"


def test_hub_curates_across_running_providers_and_reports_why() -> None:
    """IBKR (DELAYED, vendor time) beats Yahoo (UNKNOWN feed, receipt time); both kept."""
    import asyncio

    from pqp.market_data.live import HubConfig, LiveDataHub, QuoteFeed
    from pqp.services.live import LiveDataService
    from pqp.services.result import ContractStatus
    from tests.fakes.streams import Clock, FakeSource
    from tests.unit.p3d.helpers import ref, until

    clock = Clock(NOW)
    yahoo = FakeSource("yahoo_market", clock, feed=FeedType.UNKNOWN)
    ib = FakeSource("ibkr", clock, feed=FeedType.DELAYED)
    r = ref("AAPL", 1)
    hub = LiveDataHub(HubConfig(watchlist=[r], quote_interval_s=0.05, quote_priority=RULES),
                      quotes=yahoo,  # type: ignore[arg-type]
                      quote_feeds=[QuoteFeed(ib, [r], snapshot_interval_s=0.05)],  # type: ignore[arg-type]
                      clock=clock)  # fmt: skip

    async def go() -> dict[str, Any]:
        await hub.start()
        await until(lambda: len({q["source"] for q in hub.quotes()}) == 2)
        out = hub.curated_quotes()
        await hub.stop()
        return out

    v = asyncio.run(go())
    (row,) = v["quotes"]
    assert row["status"] == "CURATED" and row["selected"]["provider"] == "ibkr"
    assert row["alternatives"][0]["provider"] == "yahoo_market"
    assert row["alternatives"][0]["reason"] == "feed UNKNOWN ranks below DELAYED"
    res = LiveDataService(hub, clock).curated_quotes()
    assert res.status is ContractStatus.PARTIAL and "CURATED_SELECTION" in res.flags


def test_with_equal_feeds_a_vendor_event_time_beats_receipt_time() -> None:
    c = one(cand("yahoo_market", "100", FeedType.UNKNOWN, RECEIVED),
            cand("other", "100.01", FeedType.UNKNOWN, AWARE))  # fmt: skip
    assert c.selected.provider == "other"  # not in the priority list, still preferred
    (y,) = [a for a in c.alternatives if a.provider == "yahoo_market"]
    assert y.reason == "no vendor event time (receipt time only)"
