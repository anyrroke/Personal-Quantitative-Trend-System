"""Adjusted-close status inheritance and volume-regression detection (test inputs only)."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from pqp.calendar import get_calendar
from pqp.core.enums import CorporateActionType, Interval, PriceAdjustment, QualityStatus
from pqp.core.models import Bar, CorporateAction
from pqp.market_data.quality.adjusted import PrimaryState, adjusted_statuses
from pqp.market_data.quality.revisions import StoredBar, bar_key, detect_volume_regressions
from pqp.market_data.quality.rules import BARS_V2

CAL = get_calendar()
T = datetime(2026, 11, 7, tzinfo=UTC)
DAYS = [s.regular_open for s in CAL.sessions(date(2026, 10, 1), date(2026, 10, 9))]  # 7 sessions
V, S, INV, U = (
    QualityStatus.VALID,
    QualityStatus.SUSPECT,
    QualityStatus.INVALID,
    QualityStatus.UNCHECKED,
)


def adj(ts: datetime, close: float | None) -> Bar:
    return Bar(
        instrument_id=1,
        source="internal",
        source_ts=ts,
        received_at=T,
        interval=Interval.D1,
        bar_start_ts=ts,
        adjustment=PriceAdjustment.SPLIT_DIVIDEND,
        close=None if close is None else Decimal(str(close)),
    )


def dividend(day: date) -> CorporateAction:
    return CorporateAction(
        instrument_id=1,
        source="internal",
        source_ts=T,
        received_at=T,
        action_type=CorporateActionType.CASH_DIVIDEND,
        ex_date=day,
        cash_amount=Decimal(1),
    )


def run(
    factors: list[float | None],
    statuses: list[QualityStatus] | None = None,
    actions: list[CorporateAction] | None = None,
    interval: Interval = Interval.D1,
):  # type: ignore[no-untyped-def]
    statuses = statuses or [V] * len(factors)
    primary = {ts: PrimaryState(Decimal(100), st) for ts, st in zip(DAYS, statuses, strict=False)}
    rows = [adj(ts, None if f is None else 100 * f) for ts, f in zip(DAYS, factors, strict=False)]
    return adjusted_statuses(primary, rows, actions or [], interval, CAL)


# ---- inheritance ---------------------------------------------------------------------


def test_valid_primary_and_constant_factor_is_valid() -> None:
    out = run([0.98] * 5)
    assert {d.status for d in out.values()} == {V}
    assert all(d.score == 100 and d.primary_status is V for d in out.values())


@pytest.mark.parametrize("status", [S, INV, U])
def test_non_valid_primary_status_is_inherited(status: QualityStatus) -> None:
    out = run([0.98, 0.98, 0.98], [V, status, V])
    assert out[DAYS[1]].status is status and "inherited" in out[DAYS[1]].reasons[0]
    assert out[DAYS[0]].status is V and out[DAYS[2]].status is V


def test_missing_primary_is_never_valid() -> None:
    primary = {DAYS[0]: PrimaryState(Decimal(100), V)}
    out = adjusted_statuses(primary, [adj(DAYS[0], 98), adj(DAYS[1], 98)], [], Interval.D1, CAL)
    assert out[DAYS[1]].status is U and out[DAYS[1]].reasons == ["no primary bar"]
    assert out[DAYS[1]].score is None


def test_missing_adjusted_close_is_invalid() -> None:
    out = run([0.98, None, 0.98])
    assert out[DAYS[1]].status is INV


def test_factor_rise_on_dividend_ex_date_is_valid() -> None:
    out = run([0.97, 0.97, 0.98, 0.98], actions=[dividend(CAL.local_date(DAYS[2]))])
    assert {d.status for d in out.values()} == {V}


def test_factor_rise_without_dividend_is_suspect() -> None:
    out = run([0.97, 0.97, 0.98, 0.98])
    assert out[DAYS[2]].status is S and "without a dividend" in out[DAYS[2]].reasons[0]
    assert out[DAYS[3]].status is V  # only the step itself is unexplained


def test_factor_decrease_and_above_one_are_suspect() -> None:
    out = run([0.98, 0.97, 1.05])
    assert out[DAYS[1]].status is S and "decreased" in out[DAYS[1]].reasons[0]
    assert out[DAYS[2]].status is S and "outside" in out[DAYS[2]].reasons[0]


def test_bad_factor_does_not_poison_following_rows() -> None:
    out = run([0.98, 1.8, 0.98, 0.98])  # one corrupt adjusted close (factor > 1)
    assert out[DAYS[1]].status is S
    assert out[DAYS[2]].status is V and out[DAYS[3]].status is V
    out = run([0.98, 0.90, 0.98, 0.98])  # one corrupt low value
    assert out[DAYS[1]].status is S and out[DAYS[2]].status is V


def test_dividend_inside_weekly_period_explains_step() -> None:
    weeks = [CAL.period_bar_start(Interval.W1, d) for d in (date(2026, 10, 5), date(2026, 10, 12))]
    primary = {w: PrimaryState(Decimal(100), V) for w in weeks if w}
    rows = [adj(weeks[0], 97), adj(weeks[1], 98)]  # type: ignore[arg-type]
    mid_week = dividend(date(2026, 10, 14))  # Wednesday of the second week
    out = adjusted_statuses(primary, rows, [mid_week], Interval.W1, CAL)
    assert {d.status for d in out.values()} == {V}


def test_not_everything_becomes_valid() -> None:
    out = run([0.98, None, 0.97, 0.99, 0.99], [V, V, V, U, S])
    assert {d.status for d in out.values()} == {V, INV, S, U}


# ---- volume regression ------------------------------------------------------------------


def bar(volume: float, close: float = 10.0, final: bool = True, raw: int = 2) -> Bar:
    ts = DAYS[0]
    return Bar(
        instrument_id=1,
        source="internal",
        source_ts=ts,
        received_at=T,
        interval=Interval.H1,
        bar_start_ts=ts,
        adjustment=PriceAdjustment.SPLIT,
        open=Decimal(10),
        high=Decimal(11),
        low=Decimal(9),
        close=Decimal(str(close)),
        volume=Decimal(str(volume)),
        is_final=final,
        raw_ref_id=raw,
    )


def stored(b: Bar) -> dict:  # type: ignore[type-arg]
    old = b.model_copy(update={"received_at": T - timedelta(hours=1), "raw_ref_id": 1})
    return {bar_key(b): StoredBar(bar=old, raw_ref_id=1, revision=1)}


@pytest.mark.parametrize(
    ("old", "new", "pattern"),
    [
        (bar(1_000_000), bar(0), "zeroed"),
        (bar(1_000_000), bar(50_000), "dropped_over_90pct"),
    ],
)
def test_volume_regression_detected(old: Bar, new: Bar, pattern: str) -> None:
    issues = detect_volume_regressions(stored(old), [new], rules=BARS_V2)
    assert len(issues) == 1
    d = issues[0].details
    assert d["kind"] == "volume_regression" and d["pattern"] == pattern
    assert (
        d["previous_volume"] == "1000000"
        and d["previous_raw_ref_id"] == 1
        and d["new_raw_ref_id"] == 2
    )
    assert d["rule_version"] == "bars-v2" and "md.bar_revisions" in d["reason"]
    assert issues[0].affected_from == DAYS[0]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (bar(1_000_000), bar(500_000)),  # -50%: normal correction
        (bar(1_000_000), bar(0, close=10.5)),  # price changed too: a real revision
        (bar(1_000_000, final=False), bar(0)),  # bar was still forming
        (bar(0), bar(0)),  # was already zero
        (bar(1_000_000), bar(2_000_000)),  # increase
    ],
)
def test_not_a_regression(old: Bar, new: Bar) -> None:
    assert detect_volume_regressions(stored(old), [new]) == []


def test_new_bar_without_stored_version() -> None:
    assert detect_volume_regressions({}, [bar(0)]) == []
