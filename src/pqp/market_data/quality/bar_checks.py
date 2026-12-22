"""Quality checks for historical OHLCV bars.

Every check reads the instrument's AssetProfile: indices skip volume checks, dividend
basis checks only run where corporate actions exist. Checks never drop or change data.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from itertools import pairwise
from statistics import median
from typing import Any

from pqp.calendar import ExchangeCalendar
from pqp.core.enums import (
    CheckType,
    CorporateActionType,
    Interval,
    MarketSession,
    QualityStatus,
    Severity,
)
from pqp.core.models import Bar, CorporateAction
from pqp.market_data.quality.base import CheckContext, QualityIssue, combine_score, status_for
from pqp.market_data.quality.rules import ACTIVE_BAR_RULES, RuleSet

# Relative tolerance for OHLC comparisons: vendor floats rounded to 6 decimals.
OHLC_TOLERANCE = Decimal("0.000001")
VOLUME_MEDIAN_WINDOW = 20
STATUS_SCORE = {QualityStatus.VALID: 100, QualityStatus.SUSPECT: 50, QualityStatus.INVALID: 0}


@dataclass
class BarQualityResult:
    issues: list[QualityIssue] = field(default_factory=list)
    # bar_start_ts -> issues for that bar (series-level issues such as gaps are not here)
    per_bar: dict[datetime, list[QualityIssue]] = field(default_factory=dict)
    expected: int = 0
    present: int = 0

    def add(self, issue: QualityIssue, bar_ts: datetime | None = None) -> None:
        self.issues.append(issue)
        if bar_ts is not None:
            self.per_bar.setdefault(bar_ts, []).append(issue)

    def statuses(self, bars: Sequence[Bar]) -> dict[datetime, tuple[QualityStatus, int]]:
        result = {}
        for bar in bars:
            status = status_for(self.per_bar.get(bar.bar_start_ts, []))
            result[bar.bar_start_ts] = (status, STATUS_SCORE[status])
        return result

    def score(self, bars: Sequence[Bar]) -> tuple[int, dict[str, float]]:
        invalid = sum(
            1
            for b in bars
            if status_for(self.per_bar.get(b.bar_start_ts, [])) is QualityStatus.INVALID
        )
        components = {
            "completeness": min(1.0, self.present / self.expected) if self.expected else 1.0,
            "validity": 1 - invalid / len(bars) if bars else 0.0,
            "timeliness": 1.0,  # historical data: latency not meaningful
            "consistency": 1.0,  # single source until a second one is ingested (3C)
        }
        return combine_score(components), components


def _issue(
    ctx: CheckContext,
    source: str,
    check: CheckType,
    severity: Severity,
    message: str,
    bar: Bar | None = None,
    **details: Any,
) -> QualityIssue:
    details.setdefault("rule_version", ctx.extra.get("rule_version", ACTIVE_BAR_RULES.version))
    return QualityIssue(
        check_type=check,
        severity=severity,
        message=message,
        source=source,
        instrument_id=ctx.instrument_id,
        interval=ctx.interval,
        affected_from=bar.bar_start_ts if bar else details.pop("affected_from", None),
        affected_to=bar.bar_start_ts if bar else details.pop("affected_to", None),
        record_ref=(
            {
                "table": "md.bars",
                "bar_start_ts": bar.bar_start_ts.isoformat(),
                "adjustment": bar.adjustment,
            }
            if bar
            else {}
        ),
        details={k: (str(v) if isinstance(v, Decimal) else v) for k, v in details.items()},
    )


def check_bars(
    bars: Sequence[Bar],
    ctx: CheckContext,
    calendar: ExchangeCalendar,
    *,
    source: str,
    window: tuple[datetime, datetime] | None = None,
    previous: Bar | None = None,
    history: Sequence[Bar] = (),
    adjusted: Sequence[Bar] = (),
    actions: Sequence[CorporateAction] = (),
    extended_hours: bool = False,
    now: datetime | None = None,
    rules: RuleSet = ACTIVE_BAR_RULES,
    extra_issues: Sequence[QualityIssue] = (),
) -> BarQualityResult:
    """Run all bar checks on one series (one instrument, source, interval, basis).

    `window` bounds completeness. `history` holds stored bars before the window (oldest
    first) used for returns and volatility; `previous` is accepted for callers that only
    have the last one. `adjusted` holds SPLIT_DIVIDEND bars for the basis comparison;
    findings there are reported as events but never change the primary bar's status (the
    adjusted rows get their own status, see quality.adjusted). `extra_issues` are per-bar
    findings detected elsewhere (e.g. volume regressions at upsert time).
    """
    ctx = CheckContext(
        instrument_id=ctx.instrument_id,
        profile=ctx.profile,
        thresholds=ctx.thresholds,
        interval=ctx.interval,
        extra={**ctx.extra, "rule_version": rules.version},
    )
    if not history and previous is not None:
        history = [previous]
    result = BarQualityResult()
    for issue in extra_issues:
        result.add(issue, issue.affected_from)
    profile = ctx.profile
    interval = ctx.interval
    assert interval is not None
    ordered = sorted(bars, key=lambda b: b.bar_start_ts)

    # -- duplicates
    seen: set[datetime] = set()
    for b in ordered:
        if b.bar_start_ts in seen:
            result.add(
                _issue(ctx, source, CheckType.DUPLICATE, Severity.WARNING, "duplicate bar", b),
                b.bar_start_ts,
            )
        seen.add(b.bar_start_ts)

    # -- timestamps vs calendar
    grid: set[datetime] = set()
    if window is not None:
        grid = set(
            calendar.expected_bar_starts(interval, *window, extended=extended_hours).to_pydatetime()
        )
    for b in ordered:
        if now is not None and b.bar_start_ts > now:
            result.add(
                _issue(
                    ctx, source, CheckType.TIMESTAMP, Severity.ERROR, "bar starts in the future", b
                ),
                b.bar_start_ts,
            )
        elif window is not None and b.bar_start_ts not in grid:
            result.add(
                _issue(
                    ctx,
                    source,
                    CheckType.TIMESTAMP,
                    Severity.ERROR,
                    "bar not on the exchange calendar grid (holiday / off-session / misaligned)",
                    b,
                    vendor_ts=b.source_ts.isoformat(),
                ),
                b.bar_start_ts,
            )

    # -- completeness of fields + OHLC logic
    for b in ordered:
        missing = [f for f in ("open", "high", "low", "close") if getattr(b, f) is None]
        if missing:
            result.add(
                _issue(
                    ctx,
                    source,
                    CheckType.MISSING,
                    Severity.ERROR,
                    f"missing price fields {missing}",
                    b,
                    fields=missing,
                ),
                b.bar_start_ts,
            )
            continue
        if profile.expects_volume and b.volume is None:
            result.add(
                _issue(ctx, source, CheckType.MISSING, Severity.WARNING, "missing volume", b),
                b.bar_start_ts,
            )
        o, h, low, c = b.open, b.high, b.low, b.close
        assert o is not None and h is not None and low is not None and c is not None
        tol = OHLC_TOLERANCE * max(abs(h), Decimal(1))
        problems = []
        if min(o, h, low, c) <= 0:
            problems.append("non-positive price")
        if h + tol < max(o, c, low):
            problems.append("high below open/close/low")
        if low - tol > min(o, c, h):
            problems.append("low above open/close/high")
        if problems:
            result.add(
                _issue(
                    ctx,
                    source,
                    CheckType.PRICE_ANOMALY,
                    Severity.ERROR,
                    "; ".join(problems),
                    b,
                    open=o,
                    high=h,
                    low=low,
                    close=c,
                ),
                b.bar_start_ts,
            )

    # -- volume anomalies (only where volume is meaningful)
    if profile.expects_volume:
        volumes: list[Decimal] = []
        for b in ordered:
            v = b.volume
            if v is not None and v < 0:
                result.add(
                    _issue(
                        ctx,
                        source,
                        CheckType.PRICE_ANOMALY,
                        Severity.ERROR,
                        "negative volume",
                        b,
                        kind="volume",
                        volume=v,
                    ),
                    b.bar_start_ts,
                )
            elif (
                v is not None
                and v == 0
                and (not interval.is_intraday or b.session is MarketSession.REGULAR)
            ):
                # Liquid instruments trade in every regular-session bar; Yahoo sometimes
                # re-delivers a finished bar with volume 0 (seen on last bars of a session).
                result.add(
                    _issue(
                        ctx,
                        source,
                        CheckType.PRICE_ANOMALY,
                        Severity.WARNING,
                        "zero volume in a regular-session bar",
                        b,
                        kind="volume",
                    ),
                    b.bar_start_ts,
                )
            elif v is not None and len(volumes) >= VOLUME_MEDIAN_WINDOW:
                base = median(volumes[-VOLUME_MEDIAN_WINDOW:])
                if base > 0 and v > base * rules.volume_spike_factor:
                    result.add(
                        _issue(
                            ctx,
                            source,
                            CheckType.PRICE_ANOMALY,
                            Severity.WARNING,
                            "volume spike vs rolling median",
                            b,
                            kind="volume",
                            volume=v,
                            median=base,
                        ),
                        b.bar_start_ts,
                    )
            if v is not None and v > 0:
                volumes.append(v)

    # -- abnormal price moves (close-to-close), excusing split dates
    _check_price_moves(result, ordered, history, ctx, calendar, source, rules, actions)

    # -- missing bars (gaps against the calendar)
    if window is not None:
        present = {b.bar_start_ts for b in ordered}
        # Do not count the period before the instrument's first delivered bar as missing
        # when backfilling from "the beginning" - that is listing history, not a gap.
        first = min(present) if present else None
        expected = sorted(t for t in grid if first is None or t >= first)
        result.expected, result.present = len(expected), len(present & set(expected))
        gap: list[datetime] = []
        for t in [*expected, None]:
            if t is not None and t not in present:
                gap.append(t)
                continue
            if gap:
                severity = Severity.WARNING if len(gap) <= 3 else Severity.ERROR
                result.add(
                    _issue(
                        ctx,
                        source,
                        CheckType.MISSING,
                        severity,
                        f"{len(gap)} missing {interval} bar(s)",
                        None,
                        affected_from=gap[0],
                        affected_to=gap[-1],
                        count=len(gap),
                    )
                )
                gap = []

    # -- adjustment basis: SPLIT_DIVIDEND close vs SPLIT close
    if adjusted and profile.has_corporate_actions:
        closes = {b.bar_start_ts: b.close for b in ordered}
        last_ratio: Decimal | None = None
        for a in sorted(adjusted, key=lambda x: x.bar_start_ts):
            c = closes.get(a.bar_start_ts)
            if a.close is None or c is None or c <= 0:
                continue
            ratio = a.close / c
            if ratio <= 0 or ratio > 1 + OHLC_TOLERANCE * 10:
                result.add(
                    _issue(
                        ctx,
                        source,
                        CheckType.PRICE_ANOMALY,
                        Severity.WARNING,
                        "adjusted close above split-adjusted close",
                        a,
                        kind="adjustment",
                        ratio=ratio,
                    )
                )
            elif last_ratio is not None and ratio + Decimal("0.0001") < last_ratio:
                # Dividend factors only grow towards 1 going forward in time.
                result.add(
                    _issue(
                        ctx,
                        source,
                        CheckType.PRICE_ANOMALY,
                        Severity.WARNING,
                        "dividend adjustment factor decreased over time",
                        a,
                        kind="adjustment",
                        ratio=ratio,
                        previous_ratio=last_ratio,
                    )
                )
            last_ratio = ratio
    return result


def _check_price_moves(
    result: BarQualityResult,
    ordered: Sequence[Bar],
    history: Sequence[Bar],
    ctx: CheckContext,
    calendar: ExchangeCalendar,
    source: str,
    rules: RuleSet,
    actions: Sequence[CorporateAction],
) -> None:
    interval = ctx.interval
    assert interval is not None
    pm = rules.price_moves
    asset_type = ctx.profile.asset_type
    split_days = {a.ex_date for a in actions if a.action_type is CorporateActionType.SPLIT}
    series = [b for b in (*history, *ordered) if b.close is not None and b.close > 0]
    in_window = {id(b) for b in ordered}
    # returns aligned with series[i] (vs series[i-1]); first has none
    rets: list[Decimal | None] = [None]
    opens: list[bool] = [False]
    for prev, cur in pairwise(series):
        assert prev.close is not None and cur.close is not None
        rets.append(cur.close / prev.close - 1)
        opens.append(
            interval.is_intraday
            and calendar.local_date(cur.bar_start_ts) != calendar.local_date(prev.bar_start_ts)
        )
    within: list[Decimal] = []  # trailing |ret| of within-session bars, for sigma
    for i, b in enumerate(series):
        ret = rets[i]
        if ret is None:
            continue
        session_open = opens[i]
        if id(b) in in_window and calendar.local_date(b.bar_start_ts) not in split_days:
            cap_interval = (
                Interval.D1 if (session_open and pm.session_open_uses_daily_cap) else interval
            )
            cap = pm.cap(cap_interval, asset_type)
            reasons: list[str] = []
            details: dict[str, Any] = {"kind": "return", "ret": round(float(ret), 6)}
            if abs(ret) > cap:
                reasons.append("cap")
                details.update(limit=float(cap), cap_interval=cap_interval.value)
            if pm.spike_k is not None and not session_open and len(within) >= pm.sigma_min_samples:
                sigma = median(within[-pm.sigma_window :]) * Decimal("1.4826")
                nxt = rets[i + 1] if i + 1 < len(rets) and not opens[i + 1] else None
                if sigma > 0 and abs(ret) > pm.spike_k * sigma and nxt is not None:
                    net = (1 + ret) * (1 + nxt) - 1
                    if (nxt * ret < 0) and abs(net) < (1 - pm.revert_fraction) * abs(ret):
                        reasons.append("spike_revert")
                        details.update(
                            sigma=round(float(sigma), 6),
                            k=float(pm.spike_k),
                            next_ret=round(float(nxt), 6),
                        )
            if reasons:
                details["rule"] = "+".join(reasons)
                details["session_open"] = session_open
                label = "spike-and-revert" if reasons == ["spike_revert"] else "abnormal move"
                result.add(
                    _issue(
                        ctx,
                        source,
                        CheckType.PRICE_ANOMALY,
                        Severity.WARNING,
                        f"{label} {ret:.2%} vs previous bar",
                        b,
                        **details,
                    ),
                    b.bar_start_ts,
                )
        if not session_open:
            within.append(abs(ret))
