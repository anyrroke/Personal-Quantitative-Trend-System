"""Phase 3C-6/7: timestamps & latency, OHLCV quality, three-source cross-validation
(SYNTHETIC data; nothing is persisted)."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from pqp.core.enums import AssetType, CheckType, Interval, PriceAdjustment, Severity
from pqp.core.models import Bar, Quote
from pqp.market_data.brokers import crosscheck as xc
from pqp.market_data.brokers.quality import Freshness, assess_latency, check_quote, check_series
from pqp.market_data.brokers.router import MarketDataRouter
from pqp.market_data.providers.base import (
    BarSeries,
    Entitlement,
    FeedType,
    QuoteObservation,
    TimestampBasis,
)
from tests.fakes.brokers import utc
from tests.unit.p3c.helpers import NOW, run
from tests.unit.p3c.test_contract_routing import SYMBOLS, three_sources

AWARE = TimestampBasis.VENDOR_AWARE
ONE_SECOND = timedelta(seconds=1)


def obs(source: str = "ibkr", last: str = "100", feed: FeedType = FeedType.REALTIME,
        lag: timedelta = ONE_SECOND, currency: str = "USD",
        basis: TimestampBasis = AWARE, **q: Any) -> QuoteObservation:  # fmt: skip
    quote = Quote(source=source, source_ts=NOW - lag, received_at=NOW, instrument_id=1,
                  last_price=Decimal(last), **q)  # fmt: skip
    return QuoteObservation(quote, "X", currency, "NASDAQ", feed, Entitlement.UNKNOWN, basis,
                            {"raw_last": last})  # fmt: skip


# ---- latency / timestamps -----------------------------------------------------------------


@pytest.mark.parametrize(("feed", "lag", "expected"), [
    (FeedType.REALTIME, timedelta(seconds=2), Freshness.FRESH),
    (FeedType.REALTIME, timedelta(minutes=15), Freshness.LOOKS_DELAYED),
    (FeedType.REALTIME, timedelta(hours=2), Freshness.STALE),
    (FeedType.DELAYED, timedelta(minutes=15), Freshness.FRESH),
    (FeedType.DELAYED, timedelta(hours=1), Freshness.STALE),
    (FeedType.UNKNOWN, timedelta(minutes=16), Freshness.LOOKS_DELAYED),
    (FeedType.FROZEN, timedelta(hours=16), Freshness.STALE),
    (FeedType.REALTIME, -timedelta(minutes=5), Freshness.FUTURE),  # time-zone / clock error
])  # fmt: skip
def test_latency_classification(feed: FeedType, lag: timedelta, expected: Freshness) -> None:
    assert assess_latency(obs(feed=feed, lag=lag)).freshness is expected


def test_frozen_ok_and_unknown_event_time() -> None:
    assert assess_latency(obs(feed=FeedType.FROZEN, lag=timedelta(hours=16)),
                          frozen_ok=True).freshness is Freshness.FRESH  # fmt: skip
    received = obs(basis=TimestampBasis.RECEIVED)
    assert assess_latency(received).freshness is Freshness.UNKNOWN


def test_receive_time_is_never_reported_as_latency_zero() -> None:
    o = obs(basis=TimestampBasis.RECEIVED, lag=timedelta(0))
    assert o.latency is None
    issues = check_quote(o, NOW)
    assert any(i.check_type is CheckType.TIMESTAMP and i.severity is Severity.INFO for i in issues)


# ---- quote quality ------------------------------------------------------------------------------


def test_quote_checks_keep_raw_and_normalized_values() -> None:
    bad = obs(last="-1", bid=Decimal(101), ask=Decimal(100), high=Decimal(99), low=Decimal(100))
    issues = check_quote(bad, NOW)
    messages = {i.message for i in issues}
    assert {"non-positive last price", "crossed book (bid > ask)", "high < low"} <= messages
    one = issues[0]
    assert one.details["rule_version"] == "broker-quality-v1" and one.details["detected_at"]
    assert one.details["vendor_fields"] == {"raw_last": "-1"} and one.source == "ibkr"
    assert bad.quote.last_price == Decimal(-1)  # nothing modified


def test_naive_and_future_timestamps_are_flagged() -> None:
    naive = check_quote(obs(basis=TimestampBasis.VENDOR_NAIVE_ASSUMED_UTC), NOW)
    assert any("zone-less" in i.message for i in naive)
    future = check_quote(obs(lag=-timedelta(hours=5)), NOW)  # a 5 h zone error
    assert any(i.check_type is CheckType.TIMESTAMP and i.severity is Severity.ERROR
               for i in future)  # fmt: skip


# ---- OHLCV quality (platform bar checks) -------------------------------------------------------


def bar(ts: Any, o: str, h: str, low: str, c: str, v: str = "100", source: str = "ibkr") -> Bar:
    return Bar(source=source, source_ts=ts, received_at=NOW, instrument_id=1,
               interval=Interval.D1, bar_start_ts=ts, open=Decimal(o), high=Decimal(h),
               low=Decimal(low), close=Decimal(c), volume=Decimal(v))  # fmt: skip


def series(bars: list[Bar], source: str = "ibkr", adjustment: PriceAdjustment =
           PriceAdjustment.NONE, currency: str = "USD") -> BarSeries:  # fmt: skip
    return BarSeries(source, 1, "X", Interval.D1, adjustment, currency, FeedType.HISTORICAL,
                     TimestampBasis.VENDOR_SESSION_DATE, "test", tuple(bars), ())  # fmt: skip


D17, D18, D19, D20 = (utc(2026, 11, d, 14, 30) for d in (17, 18, 19, 20))


def test_ohlcv_quality_findings() -> None:
    bars = [
        bar(D17, "10", "9", "11", "10"),  # high < low
        bar(D18, "10", "12", "9", "13"),  # close above high
        bar(D18, "10", "12", "9", "11"),  # duplicate bar start
        bar(D20, "10", "12", "9", "11", v="-5"),
    ]  # negative volume; D19 missing
    result = check_series(series(bars), AssetType.STOCK, window=(D17, D20 + timedelta(days=1)),
                          now=NOW + timedelta(days=1))  # fmt: skip
    kinds = {i.check_type for i in result.issues}
    assert {CheckType.PRICE_ANOMALY, CheckType.DUPLICATE, CheckType.MISSING} <= kinds
    assert result.expected == 4 and result.present < 4 + 1
    with pytest.raises(ValueError, match="calendar"):
        check_series(series(bars), AssetType.STOCK, market="HK")


def test_out_of_order_and_off_session_bars() -> None:
    saturday = utc(2026, 11, 21, 14, 30)
    result = check_series(series([bar(D20, "1", "2", "1", "2"), bar(D19, "1", "2", "1", "2"),
                                  bar(saturday, "1", "2", "1", "2")]), AssetType.STOCK,
                          window=(D19, utc(2026, 11, 22)), now=NOW + timedelta(days=3))  # fmt: skip
    messages = {i.message for i in result.issues if i.check_type is CheckType.TIMESTAMP}
    assert "bars delivered out of chronological order" in messages
    assert any("calendar grid" in m for m in messages)  # the Saturday bar


# ---- cross-validation ---------------------------------------------------------------------------


def test_quotes_agree_diverge_or_are_not_comparable() -> None:
    a, b = obs("longbridge", "100.00"), obs("ibkr", "100.10")
    (f,) = [x for x in xc.compare_quotes([a, b], NOW) if x.field == "last_price"]
    assert f.agreement is xc.Agreement.AGREE and f.pair == ("ibkr", "longbridge")
    far = obs("rockflow", "103")
    finding = next(x for x in xc.compare_quotes([a, far], NOW) if x.field == "last_price")
    assert finding.agreement is xc.Agreement.DIVERGE
    assert finding.reason is xc.Reason.VENDOR_DIFFERENCE
    assert finding.value_a == Decimal(100) and finding.value_b == Decimal(103)
    delayed = obs("rockflow", "103", feed=FeedType.DELAYED, lag=timedelta(minutes=15))
    reason = next(x for x in xc.compare_quotes([a, delayed], NOW)).reason
    assert reason is xc.Reason.FEED_MISMATCH  # legitimate difference, not an error
    hkd = obs("rockflow", "780", currency="HKD")
    assert next(iter(xc.compare_quotes([a, hkd], NOW))).reason is xc.Reason.CURRENCY_MISMATCH
    late = obs("rockflow", "100", lag=timedelta(seconds=30))
    assert next(iter(xc.compare_quotes([a, late], NOW))).reason is xc.Reason.TIME_MISMATCH
    issue = finding.to_issue()
    assert issue.check_type is CheckType.CROSS_SOURCE and issue.severity is Severity.WARNING


def test_bars_cross_validation_with_explained_differences() -> None:
    ib = series([bar(D19, "10", "11", "9", "10.5", v="1000"),
                 bar(D20, "10", "11", "9", "10.5", v="1000")])  # fmt: skip
    lb = series(
        [
            bar(D19, "10", "11", "9", "10.5", v="1040", source="longbridge"),
            bar(D20, "10", "11", "9", "11.5", source="longbridge"),
        ],
        source="longbridge",
    )
    findings = xc.compare_bars([ib, lb], NOW)
    by = {(f.at, f.field): f for f in findings}
    assert by[(D19, "volume")].agreement is xc.Agreement.AGREE  # 4% < 5% volume tolerance
    assert by[(D20, "close")].agreement is xc.Agreement.DIVERGE
    adjusted = replace(lb, adjustment=PriceAdjustment.SPLIT_DIVIDEND)
    reasons = {f.reason for f in xc.compare_bars([ib, adjusted], NOW)}
    assert reasons == {xc.Reason.ADJUSTMENT_MISMATCH}
    ext = {f.reason for f in xc.compare_bars([ib, lb], NOW, extended=[False, True])}
    assert ext == {xc.Reason.SESSION_MISMATCH}
    gap = series([bar(D19, "10", "11", "9", "10.5", source="rockflow")], source="rockflow")
    only = [f for f in xc.compare_bars([ib, gap], NOW) if f.reason is xc.Reason.ONLY_ONE_SOURCE]
    assert [f.at for f in only] == [D20]


def test_three_source_cross_validation_end_to_end() -> None:
    sources = three_sources(lb_price="190.10", ib_price="190.12", rf_price="191.50")
    router = MarketDataRouter(sources, ["longbridge", "ibkr", "rockflow"])
    routed = run(router.all_quotes(SYMBOLS))
    observations = [o for b in routed.quotes.values() for o in b.observations]
    assert {o.quote.source for o in observations} == {"longbridge", "ibkr", "rockflow"}
    findings = xc.compare_quotes(observations, NOW)
    summary = xc.summarize(findings)
    assert set(summary) == {"ibkr~longbridge", "ibkr~rockflow", "longbridge~rockflow"}
    by_pair = {"~".join(f.pair): f for f in findings if f.field == "last_price"}
    assert by_pair["ibkr~longbridge"].agreement is xc.Agreement.AGREE
    # RockFlow's feed type is undocumented (UNKNOWN): never judged against real-time data
    assert by_pair["ibkr~rockflow"].reason is xc.Reason.FEED_MISMATCH
    assert by_pair["longbridge~rockflow"].reason is xc.Reason.FEED_MISMATCH


def test_duplicate_quotes_from_one_source_do_not_double_count() -> None:
    a1, a2 = obs("ibkr", "100"), obs("ibkr", "100")
    assert xc.compare_quotes([a1, a2], NOW) == []  # same source is never compared with itself
    with pytest.raises(ValueError, match="one instrument"):
        other = replace(series([]), instrument_id=2)
        xc.compare_bars([series([]), other], NOW)


# ---- review 2026-12-04: stricter comparability ------------------------------------------------


@pytest.mark.parametrize(("b", "reason"), [
    (obs("rockflow", "103", currency=""), xc.Reason.CURRENCY_UNKNOWN),
    (obs("rockflow", "103", feed=FeedType.UNKNOWN), xc.Reason.FEED_MISMATCH),
    (obs("rockflow", "103", basis=TimestampBasis.RECEIVED), xc.Reason.TIMESTAMP_BASIS_MISMATCH),
    (obs("rockflow", "103", basis=TimestampBasis.VENDOR_NAIVE_ASSUMED_UTC),
     xc.Reason.TIMESTAMP_BASIS_MISMATCH),
])  # fmt: skip
def test_not_comparable_against_a_realtime_quote(b: QuoteObservation, reason: xc.Reason) -> None:
    f = next(iter(xc.compare_quotes([obs("ibkr"), b], NOW)))
    assert f.agreement is xc.Agreement.NOT_COMPARABLE and f.reason is reason
    assert f.value_a == Decimal("100") and f.value_b == Decimal("103")  # raw values kept


def test_delayed_vs_frozen_and_unknown_vs_unknown_are_not_compared() -> None:
    lag = timedelta(minutes=15)
    for fa, fb in [(FeedType.DELAYED, FeedType.FROZEN), (FeedType.UNKNOWN, FeedType.UNKNOWN),
                   (FeedType.DELAYED, FeedType.DELAYED_FROZEN)]:  # fmt: skip
        f = next(iter(xc.compare_quotes([obs("a", feed=fa, lag=lag),
                                         obs("b", "120", feed=fb, lag=lag)], NOW)))  # fmt: skip
        assert (f.agreement, f.reason) == (xc.Agreement.NOT_COMPARABLE, xc.Reason.FEED_MISMATCH)
    same = next(
        iter(
            xc.compare_quotes(
                [
                    obs("a", feed=FeedType.DELAYED, lag=lag),
                    obs("b", "120", feed=FeedType.DELAYED, lag=lag),
                ],
                NOW,
            )
        )
    )
    assert same.agreement is xc.Agreement.DIVERGE  # same known feed: genuinely comparable


def test_stale_realtime_quotes_are_reported_separately() -> None:
    old = timedelta(minutes=5)
    f = next(iter(xc.compare_quotes([obs("a", lag=old), obs("b", "120", lag=old)], NOW)))
    assert (f.agreement, f.reason) == (xc.Agreement.NOT_COMPARABLE, xc.Reason.STALE_QUOTE)


def test_bars_need_known_equal_currency_feed_and_basis() -> None:
    bars = [bar(D17, "1", "1", "1", "1")]
    a = series(bars, "ibkr")
    for b, reason in [(replace(series(bars, "lb"), currency=None), xc.Reason.CURRENCY_UNKNOWN),
                      (replace(series(bars, "lb"), feed=FeedType.UNKNOWN), xc.Reason.FEED_MISMATCH),
                      (replace(series(bars, "lb"), timestamp_basis=AWARE),
                       xc.Reason.TIMESTAMP_BASIS_MISMATCH)]:  # fmt: skip
        assert {f.reason for f in xc.compare_bars([a, b], NOW)} == {reason}


def test_both_receipt_time_only_quotes_are_not_compared() -> None:
    """Two quotes stamped only with their receipt time carry no event time to align on."""
    rec = TimestampBasis.RECEIVED
    f = next(iter(xc.compare_quotes([obs("a", basis=rec), obs("b", "120", basis=rec)], NOW)))
    assert (f.agreement, f.reason) == (xc.Agreement.NOT_COMPARABLE,
                                       xc.Reason.TIMESTAMP_BASIS_MISMATCH)  # fmt: skip
