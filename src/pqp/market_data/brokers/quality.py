"""Quote / bar quality for broker feeds (Phase 3C, rules `broker-quality-v1`).

* Bars reuse the platform's bar checks (pqp.market_data.quality.bar_checks.check_bars):
  missing OHLC, high < low, open/close outside the range, negative volume, duplicates,
  out-of-order and off-session timestamps, completeness against the exchange calendar.
* Quotes are checked here: crossed book, non-positive prices, a future event time (clock or
  time-zone error), latency against what the declared feed type implies, and timestamps
  that were not delivered by the vendor at all.
* Nothing is modified or dropped: every finding carries the raw (vendor) value, the
  normalized value, the provider, the rule, the detection time and a reason when one can be
  given. Callers decide what to do with SUSPECT / INVALID data.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from pqp.calendar import get_calendar
from pqp.core.asset_profiles import profile_for
from pqp.core.enums import AssetType, CheckType, Severity
from pqp.market_data.providers.base import (
    MARKET_CALENDARS,
    BarSeries,
    FeedType,
    QuoteObservation,
    TimestampBasis,
)
from pqp.market_data.quality.bar_checks import BarQualityResult, check_bars
from pqp.market_data.quality.base import DEFAULT_THRESHOLDS, CheckContext, QualityIssue

RULE_VERSION = "broker-quality-v1"
DELAYED_MIN = timedelta(minutes=10)  # vendors document 15-20 minute delays
DELAYED_MAX = timedelta(minutes=25)
REALTIME_STALE = timedelta(seconds=60)  # a "real-time" quote older than this is suspicious


class Freshness(StrEnum):
    FRESH = "FRESH"  # latency consistent with the declared feed type
    STALE = "STALE"  # older than the feed type allows (market may simply be quiet / closed)
    LOOKS_DELAYED = "LOOKS_DELAYED"  # unknown / real-time label but a 10-25 min lag
    FUTURE = "FUTURE"  # event time after receipt: clock or time-zone error
    UNKNOWN = "UNKNOWN"  # no vendor event time (TimestampBasis.RECEIVED)


@dataclass(frozen=True, slots=True)
class LatencyAssessment:
    freshness: Freshness
    latency: timedelta | None
    reason: str


def assess_latency(obs: QuoteObservation, asset_type: AssetType = AssetType.STOCK,
                   frozen_ok: bool = False) -> LatencyAssessment:  # fmt: skip
    """Classify a quote's latency against its feed type. Frozen data is old by definition
    (the market is closed) and is only judged when `frozen_ok` is False."""
    latency = obs.latency
    if latency is None:
        return LatencyAssessment(Freshness.UNKNOWN, None, "vendor gave no event time")
    th = DEFAULT_THRESHOLDS[asset_type]
    if latency < -timedelta(seconds=th.max_future_skew_s):
        reason = "event time later than receipt: clock / time-zone error"
        return LatencyAssessment(Freshness.FUTURE, latency, reason)
    feed = obs.feed
    if feed in (FeedType.FROZEN, FeedType.DELAYED_FROZEN):
        return LatencyAssessment(Freshness.FRESH if frozen_ok else Freshness.STALE, latency,
                                 "frozen value (last value of a closed session)")  # fmt: skip
    if feed is FeedType.DELAYED:
        if latency <= DELAYED_MAX:
            return LatencyAssessment(Freshness.FRESH, latency, "within the documented delay")
        return LatencyAssessment(Freshness.STALE, latency, "older than a delayed feed allows")
    if DELAYED_MIN <= latency <= DELAYED_MAX:
        return LatencyAssessment(Freshness.LOOKS_DELAYED, latency,
                                 f"{feed.value} feed but a {latency} lag: probably delayed "
                                 "data (entitlement?)")  # fmt: skip
    limit = timedelta(seconds=th.max_quote_latency_s) if feed is FeedType.REALTIME else (
        REALTIME_STALE)  # fmt: skip
    if latency <= limit:
        return LatencyAssessment(Freshness.FRESH, latency, "within the real-time tolerance")
    reason = "older than real time (quiet or closed market, or a stale feed)"
    return LatencyAssessment(Freshness.STALE, latency, reason)


def _issue(obs: QuoteObservation, check: CheckType, severity: Severity, message: str,
           detected_at: datetime, **details: object) -> QualityIssue:  # fmt: skip
    q = obs.quote
    return QualityIssue(
        check_type=check, severity=severity, message=message, source=q.source,
        instrument_id=q.instrument_id, affected_from=q.source_ts, affected_to=q.source_ts,
        record_ref={"vendor_symbol": obs.vendor_symbol, "source_ts": q.source_ts.isoformat()},
        details={"rule_version": RULE_VERSION, "detected_at": detected_at.isoformat(),
                 "feed": obs.feed.value, "timestamp_basis": obs.timestamp_basis.value,
                 "vendor_fields": {k: str(v) for k, v in obs.vendor_fields.items()},
                 **{k: (str(v) if v is not None else None) for k, v in details.items()}},
    )  # fmt: skip


def check_quote(obs: QuoteObservation, detected_at: datetime,
                asset_type: AssetType = AssetType.STOCK) -> list[QualityIssue]:  # fmt: skip
    q, out = obs.quote, []
    prices = {"last": q.last_price, "bid": q.bid, "ask": q.ask, "open": q.open, "high": q.high,
              "low": q.low}  # fmt: skip
    for name, value in prices.items():
        if value is not None and value <= 0:
            out.append(_issue(obs, CheckType.PRICE_ANOMALY, Severity.ERROR,
                              f"non-positive {name} price", detected_at, field=name,
                              normalized_value=value))  # fmt: skip
    if q.bid is not None and q.ask is not None and q.bid > q.ask:
        out.append(_issue(obs, CheckType.PRICE_ANOMALY, Severity.WARNING,
                          "crossed book (bid > ask)", detected_at, bid=q.bid,
                          ask=q.ask))  # fmt: skip
    if q.high is not None and q.low is not None and q.high < q.low:
        out.append(_issue(obs, CheckType.PRICE_ANOMALY, Severity.ERROR, "high < low",
                          detected_at, high=q.high, low=q.low))  # fmt: skip
    if q.last_price is not None and q.high is not None and q.low is not None and not (
            q.low <= q.last_price <= q.high):  # fmt: skip
        out.append(_issue(obs, CheckType.PRICE_ANOMALY, Severity.WARNING,
                          "last price outside the day's high/low", detected_at,
                          last=q.last_price, high=q.high, low=q.low))  # fmt: skip
    if obs.timestamp_basis is TimestampBasis.RECEIVED:
        out.append(_issue(obs, CheckType.TIMESTAMP, Severity.INFO,
                          "no vendor event time: receipt time used, latency unknown",
                          detected_at))  # fmt: skip
    elif obs.timestamp_basis is TimestampBasis.VENDOR_NAIVE_ASSUMED_UTC:
        out.append(_issue(obs, CheckType.TIMESTAMP, Severity.WARNING,
                          "zone-less vendor time read as UTC (unverified convention)",
                          detected_at))  # fmt: skip
    assessment = assess_latency(obs, asset_type)
    if assessment.freshness in (Freshness.FUTURE, Freshness.LOOKS_DELAYED, Freshness.STALE):
        severity = Severity.ERROR if assessment.freshness is Freshness.FUTURE else Severity.WARNING
        check = CheckType.TIMESTAMP if assessment.freshness is Freshness.FUTURE else (
            CheckType.LATENCY)  # fmt: skip
        out.append(_issue(obs, check, severity, assessment.reason, detected_at,
                          freshness=assessment.freshness.value,
                          latency_s=assessment.latency.total_seconds()
                          if assessment.latency is not None else None))  # fmt: skip
    return out


def check_series(series: BarSeries, asset_type: AssetType, market: str = "US",
                 window: tuple[datetime, datetime] | None = None,
                 extended_hours: bool = False, now: datetime | None = None,
                 ) -> BarQualityResult:  # fmt: skip
    """The platform bar checks on one provider's series (never mixed with another source)."""
    code = MARKET_CALENDARS.get(market.upper())
    if code is None:
        raise ValueError(f"no calendar for market {market!r}: bar checks need one")
    ctx = CheckContext(instrument_id=series.instrument_id, profile=profile_for(asset_type),
                       thresholds=DEFAULT_THRESHOLDS[asset_type], interval=series.interval,
                       extra={"broker_rule_version": RULE_VERSION,
                              "bar_time_rule": series.bar_time_rule,
                              "timestamp_basis": series.timestamp_basis.value})  # fmt: skip
    result = check_bars(list(series.bars), ctx, get_calendar(code), source=series.source,
                        window=window, extended_hours=extended_hours, now=now)  # fmt: skip
    # delivery order: the platform checks sort silently (right for stored rows); a feed that
    # sends bars backwards is a vendor-side signal worth recording (nothing is reordered).
    for prev, cur in zip(series.bars, series.bars[1:], strict=False):
        if cur.bar_start_ts < prev.bar_start_ts:
            result.add(QualityIssue(
                check_type=CheckType.TIMESTAMP, severity=Severity.WARNING,
                message="bars delivered out of chronological order", source=series.source,
                instrument_id=series.instrument_id, interval=series.interval,
                affected_from=cur.bar_start_ts, affected_to=prev.bar_start_ts,
                details={"rule_version": RULE_VERSION, "previous": prev.bar_start_ts.isoformat(),
                         "current": cur.bar_start_ts.isoformat()}), cur.bar_start_ts)  # fmt: skip
    return result


def check_quotes(observations: Sequence[QuoteObservation], detected_at: datetime,
                 asset_type: AssetType = AssetType.STOCK) -> list[QualityIssue]:  # fmt: skip
    return [i for o in observations for i in check_quote(o, detected_at, asset_type)]


class FrozenPriceDetector:
    """Frozen-price check (Phase 3D WP3D-4): the SAME last / bid / ask delivered `repeats`
    times in a row while the vendor event time keeps advancing means the feed is repeating a
    stale value even though it is labelled current. Per (source, instrument); in memory.
    Undated quotes (TimestampBasis.RECEIVED) cannot show an advancing event time: ignored."""

    def __init__(self, repeats: int = 5) -> None:
        if repeats < 2:
            raise ValueError("repeats must be >= 2")
        self.repeats = repeats
        self._runs: dict[tuple[str, int], tuple[tuple[object, ...], datetime, int]] = {}

    def observe(self, obs: QuoteObservation) -> bool:
        """True while the instrument's price is frozen (after `repeats` identical quotes)."""
        if obs.timestamp_basis is TimestampBasis.RECEIVED or obs.quote.last_price is None:
            return False
        key = (obs.quote.source, obs.quote.instrument_id)
        prices = (obs.quote.last_price, obs.quote.bid, obs.quote.ask)
        prev = self._runs.get(key)
        if prev is not None and prev[0] == prices and obs.quote.source_ts > prev[1]:
            count = prev[2] + 1
        elif prev is not None and prev[0] == prices and obs.quote.source_ts == prev[1]:
            return prev[2] >= self.repeats  # the same quote again: a duplicate, not a repeat
        else:
            count = 1
        self._runs[key] = (prices, obs.quote.source_ts, count)
        return count >= self.repeats
