"""Multi-source cross-validation for broker feeds (Phase 3C, rule `xsrc-v1`).

Pairwise (Longbridge x IBKR, Longbridge x RockFlow, IBKR x RockFlow, or any other pair):
quotes of the same instrument and bars of the same instrument / interval / bar start.

A difference is only called DIVERGENT when the two values are genuinely comparable. Known,
legitimate reasons make a pair NOT_COMPARABLE instead (and are reported as the reason):
different adjustment basis, any feed difference (real-time / delayed / frozen / delayed-frozen)
or an UNKNOWN feed, different or unknown currency, different timestamp basis or a receive-time
stamp (no vendor event time), a stale real-time quote, quote times too far apart, regular vs
extended session (review 2026-12-04: missing currency, delayed vs frozen, UNKNOWN vs UNKNOWN and
timestamp basis are no longer treated as comparable). Volume uses a wider tolerance (vendors
count consolidated vs primary-exchange volume differently). Inputs are never modified.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from pqp.core.enums import AssetType, CheckType, Severity
from pqp.market_data.providers.base import BarSeries, FeedType, QuoteObservation, TimestampBasis
from pqp.market_data.quality.base import DEFAULT_THRESHOLDS, QualityIssue

RULE_VERSION = "xsrc-v1"
QUOTE_TIME_TOLERANCE = timedelta(seconds=5)
VOLUME_TOLERANCE = Decimal("0.05")  # 5%: consolidated vs primary-exchange counting
REALTIME_LIKE = frozenset({FeedType.REALTIME})
STALE_REALTIME_AFTER = timedelta(seconds=60)  # a "real-time" quote older than this is stale


class Agreement(StrEnum):
    AGREE = "AGREE"
    DIVERGE = "DIVERGE"
    NOT_COMPARABLE = "NOT_COMPARABLE"


class Reason(StrEnum):
    NONE = "NONE"
    ADJUSTMENT_MISMATCH = "ADJUSTMENT_MISMATCH"
    FEED_MISMATCH = "FEED_MISMATCH"  # real-time vs delayed / frozen / unknown
    TIME_MISMATCH = "TIME_MISMATCH"  # quote event times too far apart
    CURRENCY_MISMATCH = "CURRENCY_MISMATCH"
    CURRENCY_UNKNOWN = "CURRENCY_UNKNOWN"  # a side does not state its currency
    TIMESTAMP_BASIS_MISMATCH = "TIMESTAMP_BASIS_MISMATCH"  # different basis or receive time only
    STALE_QUOTE = "STALE_QUOTE"  # a real-time quote older than STALE_REALTIME_AFTER
    SESSION_MISMATCH = "SESSION_MISMATCH"
    INTERVAL_MISMATCH = "INTERVAL_MISMATCH"
    MISSING_VALUE = "MISSING_VALUE"
    ONLY_ONE_SOURCE = "ONLY_ONE_SOURCE"  # bar present at one source only
    VENDOR_DIFFERENCE = "VENDOR_DIFFERENCE"  # comparable, beyond tolerance: needs review


@dataclass(frozen=True, slots=True)
class Finding:
    rule: str
    pair: tuple[str, str]
    instrument_id: int
    at: datetime  # quote event time / bar start
    field: str
    value_a: Decimal | None  # normalized values, exactly as each source delivered them
    value_b: Decimal | None
    rel_diff: Decimal | None
    tolerance: Decimal
    agreement: Agreement
    reason: Reason
    detected_at: datetime

    def to_issue(self) -> QualityIssue:
        return QualityIssue(
            check_type=CheckType.CROSS_SOURCE,
            severity=Severity.WARNING if self.agreement is Agreement.DIVERGE else Severity.INFO,
            message=f"{self.pair[0]} vs {self.pair[1]} {self.field}: {self.agreement.value}"
                    f" ({self.reason.value})",
            source=self.pair[0], instrument_id=self.instrument_id, affected_from=self.at,
            affected_to=self.at,
            details={"rule_version": self.rule, "pair": list(self.pair), "field": self.field,
                     "value_a": str(self.value_a), "value_b": str(self.value_b),
                     "rel_diff": str(self.rel_diff), "tolerance": str(self.tolerance),
                     "agreement": self.agreement.value, "reason": self.reason.value,
                     "detected_at": self.detected_at.isoformat()},
        )  # fmt: skip


def _rel(a: Decimal, b: Decimal) -> Decimal:
    base = (abs(a) + abs(b)) / 2
    return abs(a - b) / base if base else Decimal(0)


def _feed_blocks(a: FeedType, b: FeedType) -> bool:
    """Only the SAME, known feed type is comparable (delayed vs frozen differ, UNKNOWN never)."""
    return a is not b or a is FeedType.UNKNOWN


def _basis_blocks(a: TimestampBasis, b: TimestampBasis) -> bool:
    return a is not b or a is TimestampBasis.RECEIVED


def _judge(a: Decimal | None, b: Decimal | None, tol: Decimal,
           blocking: Reason) -> tuple[Decimal | None, Agreement, Reason]:  # fmt: skip
    if a is None or b is None:
        return None, Agreement.NOT_COMPARABLE, Reason.MISSING_VALUE
    rel = _rel(a, b)
    if blocking is not Reason.NONE:
        return rel, Agreement.NOT_COMPARABLE, blocking
    if rel <= tol:
        return rel, Agreement.AGREE, Reason.NONE
    return rel, Agreement.DIVERGE, Reason.VENDOR_DIFFERENCE


def compare_quotes(observations: Sequence[QuoteObservation], detected_at: datetime,
                   asset_type: AssetType = AssetType.STOCK) -> list[Finding]:  # fmt: skip
    """Every pair of sources for each instrument; last price (and bid / ask when both)."""
    tol = DEFAULT_THRESHOLDS[asset_type].cross_source_tolerance
    by_instrument: dict[int, dict[str, QuoteObservation]] = {}
    for o in observations:
        by_instrument.setdefault(o.quote.instrument_id, {})[o.quote.source] = o
    out: list[Finding] = []
    for iid, by_source in sorted(by_instrument.items()):
        for sa, sb in itertools.combinations(sorted(by_source), 2):
            a, b = by_source[sa], by_source[sb]
            blocking = Reason.NONE
            if a.currency and b.currency and a.currency != b.currency:
                blocking = Reason.CURRENCY_MISMATCH
            elif not (a.currency and b.currency):
                blocking = Reason.CURRENCY_UNKNOWN
            elif _feed_blocks(a.feed, b.feed):
                blocking = Reason.FEED_MISMATCH
            elif _basis_blocks(a.timestamp_basis, b.timestamp_basis):
                blocking = Reason.TIMESTAMP_BASIS_MISMATCH
            elif any(o.feed in REALTIME_LIKE and detected_at - o.quote.source_ts
                     > STALE_REALTIME_AFTER for o in (a, b)):  # fmt: skip
                blocking = Reason.STALE_QUOTE
            elif abs(a.quote.source_ts - b.quote.source_ts) > QUOTE_TIME_TOLERANCE:
                blocking = Reason.TIME_MISMATCH
            at = max(a.quote.source_ts, b.quote.source_ts)
            for field in ("last_price", "bid", "ask"):
                va, vb = getattr(a.quote, field), getattr(b.quote, field)
                if field != "last_price" and (va is None or vb is None):
                    continue
                rel, agreement, reason = _judge(va, vb, tol, blocking)
                out.append(Finding(RULE_VERSION, (sa, sb), iid, at, field, va, vb, rel, tol,
                                   agreement, reason, detected_at))  # fmt: skip
    return out


def compare_bars(series: Sequence[BarSeries], detected_at: datetime,
                 asset_type: AssetType = AssetType.STOCK,
                 extended: Sequence[bool] | None = None) -> list[Finding]:  # fmt: skip
    """Every pair of series (one per source) of the SAME instrument: OHLC within the price
    tolerance, volume within VOLUME_TOLERANCE, bars missing at one side reported."""
    tol = DEFAULT_THRESHOLDS[asset_type].cross_source_tolerance
    sessions = list(extended or [False] * len(series))
    out: list[Finding] = []
    for (ia, a), (ib, b) in itertools.combinations(enumerate(series), 2):
        if a.instrument_id != b.instrument_id:
            raise ValueError("compare_bars needs series of one instrument")
        pair = (a.source, b.source)
        blocking = Reason.NONE
        if a.interval is not b.interval:
            blocking = Reason.INTERVAL_MISMATCH
        elif a.adjustment is not b.adjustment:
            blocking = Reason.ADJUSTMENT_MISMATCH
        elif a.currency and b.currency and a.currency != b.currency:
            blocking = Reason.CURRENCY_MISMATCH
        elif not (a.currency and b.currency):
            blocking = Reason.CURRENCY_UNKNOWN
        elif _feed_blocks(a.feed, b.feed):
            blocking = Reason.FEED_MISMATCH
        elif _basis_blocks(a.timestamp_basis, b.timestamp_basis):
            blocking = Reason.TIMESTAMP_BASIS_MISMATCH
        elif sessions[ia] != sessions[ib]:
            blocking = Reason.SESSION_MISMATCH
        bars_a = {x.bar_start_ts: x for x in a.bars}
        bars_b = {x.bar_start_ts: x for x in b.bars}
        for ts in sorted(set(bars_a) | set(bars_b)):
            xa, xb = bars_a.get(ts), bars_b.get(ts)
            if xa is None or xb is None:
                out.append(Finding(RULE_VERSION, pair, a.instrument_id, ts, "bar",
                                   None, None, None, tol, Agreement.NOT_COMPARABLE,
                                   Reason.ONLY_ONE_SOURCE, detected_at))  # fmt: skip
                continue
            for field in ("open", "high", "low", "close", "volume"):
                ftol = VOLUME_TOLERANCE if field == "volume" else tol
                rel, agreement, reason = _judge(getattr(xa, field), getattr(xb, field), ftol,
                                                blocking)  # fmt: skip
                out.append(Finding(RULE_VERSION, pair, a.instrument_id, ts, field,
                                   getattr(xa, field), getattr(xb, field), rel, ftol, agreement,
                                   reason, detected_at))  # fmt: skip
    return out


def summarize(findings: Sequence[Finding]) -> dict[str, dict[str, int]]:
    """{'longbridge~ibkr': {'AGREE': n, 'DIVERGE': n, 'NOT_COMPARABLE': n}, ...}"""
    out: dict[str, dict[str, int]] = {}
    for f in findings:
        row = out.setdefault("~".join(f.pair), {a.value: 0 for a in Agreement})
        row[f.agreement.value] += 1
    return out
