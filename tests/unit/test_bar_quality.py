"""Bar quality checks. Bars are hand-made test inputs."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from pqp.calendar import get_calendar
from pqp.core.asset_profiles import profile_for
from pqp.core.enums import (
    AssetType,
    CheckType,
    CorporateActionType,
    Interval,
    PriceAdjustment,
    QualityStatus,
    Severity,
)
from pqp.core.models import Bar, CorporateAction
from pqp.market_data.quality.bar_checks import check_bars
from pqp.market_data.quality.base import DEFAULT_THRESHOLDS, CheckContext
from pqp.market_data.quality.rules import BARS_V1, BARS_V2, get_ruleset

CAL = get_calendar()
T = datetime(2026, 11, 7, tzinfo=UTC)
WINDOW = (datetime(2026, 11, 2, tzinfo=UTC), datetime(2026, 11, 7, tzinfo=UTC))
DAYS = [s.regular_open for s in CAL.sessions(date(2026, 11, 2), date(2026, 11, 6))]


def ctx(asset_type: AssetType = AssetType.STOCK) -> CheckContext:
    return CheckContext(
        instrument_id=1,
        profile=profile_for(asset_type),
        thresholds=DEFAULT_THRESHOLDS[asset_type],
        interval=Interval.D1,
    )


def bar(
    ts: datetime,
    close: float = 100,
    adjustment: PriceAdjustment = PriceAdjustment.SPLIT,
    **kw: object,
) -> Bar:
    values = {
        "open": Decimal(str(close)),
        "high": Decimal(str(close + 1)),
        "low": Decimal(str(close - 1)),
        "close": Decimal(str(close)),
        "volume": Decimal(1000),
    }
    values.update(
        {k: (Decimal(str(v)) if isinstance(v, int | float) else v) for k, v in kw.items()}
    )
    return Bar(
        instrument_id=1,
        source="internal",
        source_ts=ts,
        received_at=T,
        interval=Interval.D1,
        bar_start_ts=ts,
        adjustment=adjustment,
        **values,
    )  # type: ignore[arg-type]


def series(**overrides: dict[str, object]) -> list[Bar]:
    out = []
    for i, ts in enumerate(DAYS):
        extra = dict(overrides.get(str(i), {}))
        close = extra.pop("close", 100 + i)
        b = bar(ts, 100 + i, **extra)
        out.append(b.model_copy(update={"close": None if close is None else Decimal(str(close))}))
    return out


def kinds(result) -> list[tuple[CheckType, Severity]]:  # type: ignore[no-untyped-def]
    return [(i.check_type, i.severity) for i in result.issues]


def test_clean_series() -> None:
    bars = series()
    r = check_bars(bars, ctx(), CAL, source="internal", window=WINDOW, now=T)
    assert r.issues == [] and (r.expected, r.present) == (5, 5)
    assert {s for s, _ in r.statuses(bars).values()} == {QualityStatus.VALID}
    assert r.score(bars)[0] == 100


def test_ohlc_logic_violation_is_invalid() -> None:
    bars = series(**{"2": {"high": 50}})
    r = check_bars(bars, ctx(), CAL, source="internal", window=WINDOW, now=T)
    assert (CheckType.PRICE_ANOMALY, Severity.ERROR) in kinds(r)
    assert r.statuses(bars)[DAYS[2]][0] is QualityStatus.INVALID
    assert r.score(bars)[0] < 100


def test_missing_fields() -> None:
    bars = series(**{"1": {"close": None}, "3": {"volume": None}})
    r = check_bars(bars, ctx(), CAL, source="internal", window=WINDOW, now=T)
    statuses = r.statuses(bars)
    assert statuses[DAYS[1]][0] is QualityStatus.INVALID
    assert statuses[DAYS[3]][0] is QualityStatus.SUSPECT


def test_non_positive_price() -> None:
    bars = series(**{"0": {"low": 0}})
    r = check_bars(bars, ctx(), CAL, source="internal", window=WINDOW, now=T)
    assert any("non-positive" in i.message for i in r.issues)


def test_duplicates_flagged() -> None:
    bars = [*series(), bar(DAYS[2], 102)]
    r = check_bars(bars, ctx(), CAL, source="internal", window=WINDOW, now=T)
    assert (CheckType.DUPLICATE, Severity.WARNING) in kinds(r)


def test_missing_trading_days_grouped() -> None:
    bars = [b for i, b in enumerate(series()) if i not in (1, 2)]
    r = check_bars(bars, ctx(), CAL, source="internal", window=WINDOW, now=T)
    gaps = [i for i in r.issues if i.check_type is CheckType.MISSING]
    assert len(gaps) == 1 and gaps[0].details["count"] == 2
    assert gaps[0].affected_from == DAYS[1] and gaps[0].affected_to == DAYS[2]
    assert (r.expected, r.present) == (5, 3)


def test_large_gap_is_error() -> None:
    window = (datetime(2026, 10, 1, tzinfo=UTC), WINDOW[1])
    bars = [bar(datetime(2026, 10, 1, 13, 30, tzinfo=UTC)), *series()]
    r = check_bars(bars, ctx(), CAL, source="internal", window=window, now=T)
    assert any(i.check_type is CheckType.MISSING and i.severity is Severity.ERROR for i in r.issues)


def test_holiday_bar_off_calendar() -> None:
    thanksgiving = datetime(2026, 11, 26, 5, tzinfo=UTC)
    window = (datetime(2026, 11, 23, tzinfo=UTC), datetime(2026, 11, 28, tzinfo=UTC))
    bars = [bar(s.regular_open) for s in CAL.sessions(date(2026, 11, 23), date(2026, 11, 27))] + [
        bar(thanksgiving)
    ]
    r = check_bars(
        bars, ctx(), CAL, source="internal", window=window, now=datetime(2026, 12, 1, tzinfo=UTC)
    )
    assert r.statuses(bars)[thanksgiving][0] is QualityStatus.INVALID
    assert any(i.check_type is CheckType.TIMESTAMP for i in r.issues)


def test_future_bar() -> None:
    future = T + timedelta(days=3)
    r = check_bars([bar(future)], ctx(), CAL, source="internal", now=T)
    assert kinds(r) == [(CheckType.TIMESTAMP, Severity.ERROR)]


def test_abnormal_move_and_split_excuse() -> None:
    bars = series(**{"3": {"close": 300, "high": 301, "open": 299, "low": 298}})
    r = check_bars(bars, ctx(), CAL, source="internal", window=WINDOW, now=T)
    assert any(i.details.get("kind") == "return" for i in r.issues)
    split = CorporateAction(
        instrument_id=1,
        source="internal",
        source_ts=T,
        received_at=T,
        action_type=CorporateActionType.SPLIT,
        ex_date=date(2026, 11, 5),
        split_ratio=Decimal(3),
    )
    excused = check_bars(bars, ctx(), CAL, source="internal", window=WINDOW, now=T, actions=[split])
    assert not any(
        i.details.get("kind") == "return" and i.affected_from == DAYS[3] for i in excused.issues
    )


def test_index_thresholds_tighter() -> None:
    bars = series(**{"3": {"close": 120, "high": 121, "open": 119, "low": 118}})  # ~+17%
    # bars-v1 (legacy): index daily limit 15% < stock 35%
    stock = check_bars(
        bars, ctx(AssetType.STOCK), CAL, source="internal", window=WINDOW, now=T, rules=BARS_V1
    )
    index = check_bars(
        bars, ctx(AssetType.INDEX), CAL, source="internal", window=WINDOW, now=T, rules=BARS_V1
    )
    assert not any(i.details.get("kind") == "return" for i in stock.issues)
    assert any(i.details.get("kind") == "return" for i in index.issues)


def test_volume_checks_and_index_exemption() -> None:
    bars = series(**{"1": {"volume": -5}, "2": {"volume": 0}})
    r = check_bars(bars, ctx(), CAL, source="internal", window=WINDOW, now=T)
    vol = [(i.severity, i.message) for i in r.issues if i.details.get("kind") == "volume"]
    assert (Severity.ERROR, "negative volume") in vol and (
        Severity.WARNING,
        "zero volume in a regular-session bar",
    ) in vol
    idx = check_bars(bars, ctx(AssetType.INDEX), CAL, source="internal", window=WINDOW, now=T)
    assert not any(i.details.get("kind") == "volume" for i in idx.issues)


def test_volume_spike() -> None:
    days = [s.regular_open for s in CAL.sessions(date(2026, 9, 1), date(2026, 11, 6))]
    bars = [bar(ts, 100, volume=1000) for ts in days[:-1]] + [bar(days[-1], 100, volume=1_000_000)]
    r = check_bars(bars, ctx(), CAL, source="internal", now=T)
    assert any(i.message == "volume spike vs rolling median" for i in r.issues)


def test_adjustment_basis_check() -> None:
    bars = series()
    good = [
        bar(b.bar_start_ts, float(b.close) * 0.98, PriceAdjustment.SPLIT_DIVIDEND) for b in bars
    ]  # type: ignore[arg-type]
    assert not check_bars(
        bars, ctx(), CAL, source="internal", window=WINDOW, now=T, adjusted=good
    ).issues
    above = [
        bar(b.bar_start_ts, float(b.close) * 1.05, PriceAdjustment.SPLIT_DIVIDEND) for b in bars
    ]  # type: ignore[arg-type]
    r = check_bars(bars, ctx(), CAL, source="internal", window=WINDOW, now=T, adjusted=above)
    assert any(i.details.get("kind") == "adjustment" for i in r.issues)
    shrinking = [
        bar(b.bar_start_ts, float(b.close) * (0.99 - i * 0.01), PriceAdjustment.SPLIT_DIVIDEND)  # type: ignore[arg-type]
        for i, b in enumerate(bars)
    ]
    r2 = check_bars(bars, ctx(), CAL, source="internal", window=WINDOW, now=T, adjusted=shrinking)
    assert any("decreased" in i.message for i in r2.issues)
    # Indices have no corporate actions -> basis check not applicable.
    assert not check_bars(
        bars, ctx(AssetType.INDEX), CAL, source="internal", window=WINDOW, now=T, adjusted=above
    ).issues


def test_completeness_starts_at_first_delivered_bar() -> None:
    window = (datetime(2000, 1, 1, tzinfo=UTC), WINDOW[1])  # backfill "from the beginning"
    r = check_bars(series(), ctx(), CAL, source="internal", window=window, now=T)
    assert (r.expected, r.present) == (5, 5)  # pre-listing period is not counted as missing


def test_intraday_zero_volume_only_in_regular_session() -> None:
    from pqp.core.enums import MarketSession

    starts = CAL.expected_bar_starts(Interval.H1, WINDOW[0], WINDOW[1])[:3]
    c = CheckContext(
        instrument_id=1,
        profile=profile_for(AssetType.STOCK),
        thresholds=DEFAULT_THRESHOLDS[AssetType.STOCK],
        interval=Interval.H1,
    )
    bars = [
        bar(ts, 100, volume=0).model_copy(update={"interval": Interval.H1, "session": session})
        for ts, session in zip(
            starts.to_pydatetime(),
            [MarketSession.REGULAR, MarketSession.PRE, MarketSession.REGULAR],
            strict=True,
        )
    ]
    r = check_bars(bars, c, CAL, source="internal", now=T)
    flagged = [i.affected_from for i in r.issues if i.details.get("kind") == "volume"]
    assert flagged == [starts[0], starts[2]]


# ---- bars-v2 -------------------------------------------------------------------------


def daily_series(closes: list[float], start: date = date(2025, 1, 2)) -> list[Bar]:
    days = [s.regular_open for s in CAL.sessions(start, date(2026, 11, 6))][: len(closes)]
    return [
        bar(ts, 100).model_copy(
            update={
                "close": Decimal(str(c)),
                "open": Decimal(str(c)),
                "high": Decimal(str(c * 1.01)),
                "low": Decimal(str(c * 0.99)),
            }
        )
        for ts, c in zip(days, closes, strict=True)
    ]


def returns_flags(result) -> list[tuple[datetime, str]]:  # type: ignore[no-untyped-def]
    return [
        (i.affected_from, i.details["rule"])
        for i in result.issues
        if i.details.get("kind") == "return"
    ]


def test_v2_caps_per_interval_and_asset_type() -> None:
    assert BARS_V2.price_moves.cap(Interval.D1, AssetType.INDEX) == Decimal("0.20")
    assert BARS_V2.price_moves.cap(Interval.MO1, AssetType.STOCK) == Decimal("1.50")
    assert BARS_V2.price_moves.cap(Interval.D1, AssetType.OPTION) == Decimal(
        "0.50"
    )  # falls back to STOCK
    assert get_ruleset("bars-v1") is BARS_V1
    bars = series(**{"3": {"close": 125, "high": 126, "open": 124, "low": 123}})  # index +~22%
    assert returns_flags(check_bars(bars, ctx(AssetType.INDEX), CAL, source="internal", now=T))


def test_v2_monthly_no_longer_uses_daily_limit() -> None:
    months = [s.regular_open for s in CAL.sessions(date(2025, 1, 1), date(2026, 10, 31))]
    starts = sorted({CAL.period_bar_start(Interval.MO1, CAL.local_date(t)) for t in months})
    bars = [bar(t, 100 + (60 if i == 5 else 0)) for i, t in enumerate(starts)]  # one +60% month
    c = CheckContext(
        instrument_id=1,
        profile=profile_for(AssetType.STOCK),
        thresholds=DEFAULT_THRESHOLDS[AssetType.STOCK],
        interval=Interval.MO1,
    )
    v1 = check_bars(bars, c, CAL, source="internal", now=T, rules=BARS_V1)
    v2 = check_bars(bars, c, CAL, source="internal", now=T, rules=BARS_V2)
    assert returns_flags(v1) and not returns_flags(v2)  # 60% > 35% (v1) but < 150% (v2)


def test_v2_session_open_gap_judged_against_daily_cap() -> None:
    starts = list(
        CAL.expected_bar_starts(
            Interval.H1, datetime(2026, 11, 4, tzinfo=UTC), datetime(2026, 11, 6, tzinfo=UTC)
        ).to_pydatetime()
    )
    closes = [100.0] * 7 + [112.0] * 7  # +12% overnight gap into the 2nd session
    bars = [
        bar(t, c).model_copy(update={"interval": Interval.H1})
        for t, c in zip(starts, closes, strict=True)
    ]
    c = CheckContext(
        instrument_id=1,
        profile=profile_for(AssetType.INDEX),
        thresholds=DEFAULT_THRESHOLDS[AssetType.INDEX],
        interval=Interval.H1,
    )
    v1 = check_bars(bars, c, CAL, source="internal", now=T, rules=BARS_V1)
    v2 = check_bars(bars, c, CAL, source="internal", now=T, rules=BARS_V2)
    assert returns_flags(v1)  # 12% > 3% intraday limit
    assert not returns_flags(v2)  # opening gap vs index daily cap 20%
    gap = next(i for i in v1.issues if i.details.get("kind") == "return")
    assert gap.details["rule_version"] == "bars-v1"


def test_v2_spike_and_revert_detected() -> None:
    rng_closes = [100 + (i % 5) * 0.3 for i in range(120)]
    spiked = [*rng_closes[:100], rng_closes[99] * 0.85, *rng_closes[101:]]  # -15% then back
    bars = daily_series(spiked)
    r = check_bars(bars, ctx(), CAL, source="internal", now=T, rules=BARS_V2)
    flags = returns_flags(r)
    assert (bars[100].bar_start_ts, "spike_revert") in flags
    assert r.statuses(bars)[bars[100].bar_start_ts][0] is QualityStatus.SUSPECT
    assert not returns_flags(check_bars(bars, ctx(), CAL, source="internal", now=T, rules=BARS_V1))


def test_v2_persistent_move_is_not_a_spike() -> None:
    closes = [100 + (i % 5) * 0.3 for i in range(100)] + [85.0 + (i % 3) * 0.1 for i in range(20)]
    bars = daily_series(closes)
    flags = returns_flags(check_bars(bars, ctx(), CAL, source="internal", now=T, rules=BARS_V2))
    assert not any(rule == "spike_revert" for _, rule in flags)  # no reversal -> real level shift


def test_v2_uses_history_before_window_for_sigma() -> None:
    closes = [100 + (i % 5) * 0.3 for i in range(120)]
    closes[100] = closes[99] * 0.85
    bars = daily_series(closes)
    history, window_bars = bars[:95], bars[95:]
    with_history = check_bars(window_bars, ctx(), CAL, source="internal", now=T, history=history)
    without = check_bars(window_bars, ctx(), CAL, source="internal", now=T)
    assert any(r == "spike_revert" for _, r in returns_flags(with_history))
    assert not any(r == "spike_revert" for _, r in returns_flags(without))  # < 60 samples


def test_every_issue_carries_rule_version() -> None:
    bars = series(**{"2": {"high": 50}, "3": {"volume": -1}})
    r = check_bars(bars, ctx(), CAL, source="internal", window=WINDOW, now=T)
    assert r.issues and all(i.details["rule_version"] == "bars-v2" for i in r.issues)


def test_basis_findings_do_not_taint_primary_status() -> None:
    bars = series()
    above = [
        bar(b.bar_start_ts, float(b.close) * 1.05, PriceAdjustment.SPLIT_DIVIDEND) for b in bars
    ]  # type: ignore[arg-type]
    r = check_bars(bars, ctx(), CAL, source="internal", window=WINDOW, now=T, adjusted=above)
    assert any(i.details.get("kind") == "adjustment" for i in r.issues)
    assert {s for s, _ in r.statuses(bars).values()} == {QualityStatus.VALID}
