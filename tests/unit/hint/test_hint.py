"""hint-v1 (docs/project/buy-sell-hint-and-symbol-search-design.md, section A).
TEST DATA: every input below is hand-made for the tests, never real market data."""

from datetime import UTC, date, datetime, timedelta

import pytest

from pqp.intelligence.hint import (
    WEIGHTS,
    Hint,
    HintInputs,
    NewsEvent,
    Scored,
    calendar_day_counter,
    compute_hint,
    news_score,
)

NOW = datetime(2026, 12, 18, 21, 0, tzinfo=UTC)


def S(v: float, c: float = 1.0) -> Scored:
    return Scored(v, c, "test")


def bullish(**kw: object) -> HintInputs:
    base: dict[str, object] = dict(
        valuation=S(90), valuation_status="UNDERVALUED", momentum=S(90),
        options={"directional_optimism": S(0.8), "downside_protection_demand": S(-0.5),
                 "call_crowding": S(0.0)},
        news=S(0.8), risk_level="R0", risk_coverage=1.0, entry_state="PULLBACK",
        market_risk_level="R1",
    )  # fmt: skip
    base.update(kw)
    return HintInputs(**base)  # type: ignore[arg-type]


def test_weights_are_the_approved_ones() -> None:
    assert dict(WEIGHTS) == {"V": 0.30, "M": 0.20, "O": 0.20, "N": 0.15, "R": 0.15}
    assert sum(WEIGHTS.values()) == pytest.approx(1.0)


def test_strong_agreement_gives_buy_watch_and_is_always_unverified() -> None:
    r = compute_hint(bullish())
    assert r.hint is Hint.BUY_WATCH and r.score is not None and r.score >= 40
    assert r.coverage == pytest.approx(1.0)
    assert "UNVERIFIED_SIGNAL" in r.flags and r.status == "UNVERIFIED_SIGNAL"
    assert r.as_dict()["hint_label"] == "买入提示" and len(r.reasons) == 3


def test_score_is_confidence_weighted_mean_times_100() -> None:
    r = compute_hint(HintInputs(valuation=S(75, 0.5), momentum=S(25, 1.0), news=S(0.4, 0.5),
                                risk_level="R1", risk_coverage=1.0))  # fmt: skip
    # V x=0.5 (w .3 c .5), M x=-0.5 (w .2 c 1), N x=0.4 (w .15 c .5), R x=0 (w .15 c 1)
    num = 0.3 * 0.5 * 0.5 + 0.2 * 1 * -0.5 + 0.15 * 0.5 * 0.4 + 0
    den = 0.3 * 0.5 + 0.2 + 0.15 * 0.5 + 0.15
    assert r.score == pytest.approx(100 * num / den)
    assert r.coverage == pytest.approx(0.8)


@pytest.mark.parametrize(("score", "hint"), [
    (95, Hint.BUY_WATCH), (80, Hint.BUY_WATCH), (70, Hint.LEAN_BUY), (60, Hint.LEAN_BUY),
    (55, Hint.NEUTRAL), (45, Hint.NEUTRAL), (40, Hint.LEAN_SELL), (30, Hint.LEAN_SELL),
    (20, Hint.SELL_WATCH), (5, Hint.SELL_WATCH),
])  # fmt: skip
def test_tier_thresholds(score: float, hint: Hint) -> None:
    # V and M carry the same raw value x; R1 (x=0, conf 1) -> S = 100 * 0.5x / 0.65
    # (80 -> +46.2, 70 -> +30.8, 60 -> +15.4, 40 -> -15.4, 30 -> -30.8, 20 -> -46.2)
    inp = HintInputs(valuation=S(score), valuation_status="FAIRLY_VALUED", momentum=S(score),
                     risk_level="R1", risk_coverage=1.0, entry_state="BASE",
                     market_risk_level="R1")  # fmt: skip
    r = compute_hint(inp)
    expected_s = 100 * (0.5 * (score - 50) / 50) / 0.65
    assert r.score == pytest.approx(expected_s)
    assert r.hint is hint


def test_low_coverage_or_no_valuation_and_momentum_is_insufficient() -> None:
    assert compute_hint(HintInputs(valuation=S(90), momentum=S(90))).hint is (
        Hint.INSUFFICIENT_DATA
    )  # coverage 0.5
    r = compute_hint(HintInputs(options={"directional_optimism": S(1)}, news=S(1),
                                risk_level="R0", risk_coverage=1.0))  # fmt: skip
    assert r.hint is Hint.INSUFFICIENT_DATA and "INSUFFICIENT_DATA" in r.flags
    assert compute_hint(HintInputs()).hint is Hint.INSUFFICIENT_DATA


def test_missing_valuation_caps_at_lean_buy() -> None:
    r = compute_hint(bullish(valuation=None, valuation_status=None))
    assert r.hint is Hint.LEAN_BUY
    assert any("估值缺失" in b for b in r.blocked_by)


@pytest.mark.parametrize("kw", [
    {"valuation_status": "OVERVALUED"}, {"risk_level": "R3"}, {"entry_state": "CHASE"},
    {"entry_state": "VALUE_TRAP"}, {"entry_state": "BEAR_RALLY"}, {"market_risk_level": "R4"},
])  # fmt: skip
def test_buy_gates_block_to_neutral(kw: dict[str, object]) -> None:
    r = compute_hint(bullish(**kw))
    assert r.hint is Hint.NEUTRAL and r.blocked_by


def test_unknown_entry_or_market_risk_caps_buy_watch_at_lean_buy() -> None:
    assert compute_hint(bullish(entry_state=None)).hint is Hint.LEAN_BUY
    assert compute_hint(bullish(market_risk_level=None)).hint is Hint.LEAN_BUY


def test_r4_forces_sell_watch_even_with_little_data() -> None:
    r = compute_hint(bullish(risk_level="R4"))
    assert r.hint is Hint.SELL_WATCH
    thin = compute_hint(HintInputs(risk_level="R4", risk_coverage=1.0))
    assert thin.hint is Hint.SELL_WATCH and "INSUFFICIENT_DATA_FORCED_SELL_ONLY" in thin.flags


def test_severely_overvalued_with_weak_momentum_is_at_least_lean_sell() -> None:
    r = compute_hint(bullish(valuation_status="SEVERELY_OVERVALUED", momentum=S(30)))
    assert r.hint in (Hint.LEAN_SELL, Hint.SELL_WATCH)


def test_conflicting_components_move_one_tier_toward_neutral() -> None:
    inp = HintInputs(valuation=S(100), valuation_status="UNDERVALUED", momentum=S(100),
                     options={"directional_optimism": S(1)}, news=S(-1, 0.2),
                     risk_level="R0", risk_coverage=1.0, entry_state="BASE",
                     market_risk_level="R0")  # fmt: skip
    r = compute_hint(inp)
    assert "COMPONENT_CONFLICT" in r.flags
    assert r.score is not None and r.score >= 40 and r.hint is Hint.LEAN_BUY


def test_option_component_signs_and_renormalisation() -> None:
    only_put_demand = compute_hint(HintInputs(
        valuation=S(50), momentum=S(50), options={"downside_protection_demand": S(1)},
        risk_level="R1", risk_coverage=1.0))  # fmt: skip
    o = next(c for c in only_put_demand.components if c.name == "O")
    assert o.x == pytest.approx(-1.0)  # renormalised over the components present
    full = compute_hint(bullish())
    o = next(c for c in full.components if c.name == "O")
    assert o.x == pytest.approx(0.6 * 0.8 - 0.2 * -0.5 - 0.2 * 0.0)


def test_unknown_option_components_are_ignored() -> None:
    r = compute_hint(HintInputs(valuation=S(50), momentum=S(50),
                                options={"tail_risk": S(1)}))  # fmt: skip
    assert all(c.name != "O" for c in r.components)


# ---- news -----------------------------------------------------------------------------------


def days(a: date, b: date) -> int:  # test calendar: every weekday is a trading day
    if b < a:
        return -1
    n, d = 0, a
    while d < b:
        d += timedelta(days=1)
        n += d.weekday() < 5
    return n


def local(ts: datetime) -> date:
    return ts.date()


def ev(direction: str, mag: float, kind: str, age_days: int) -> NewsEvent:
    return NewsEvent(direction, mag, kind, NOW - timedelta(days=age_days))


def test_news_decays_with_a_three_trading_day_half_life() -> None:
    fresh = news_score([ev("BULLISH", 0.5, "CONFIRMED_FACT", 0)], NOW, days, local)
    older = news_score([ev("BULLISH", 0.5, "CONFIRMED_FACT", 3)], NOW, days, local)  # Tue->Fri
    assert fresh is not None and older is not None
    assert fresh.value == pytest.approx(0.5)
    assert older.value == pytest.approx(0.5 * 0.5)


def test_news_evidence_weights_and_ignored_directions() -> None:
    s = news_score([ev("BEARISH", 1.0, "MEDIA_REPORT", 0), ev("MIXED", 1, "CONFIRMED_FACT", 0),
                    ev("UNCLEAR", 1, "CONFIRMED_FACT", 0)], NOW, days, local)  # fmt: skip
    assert s is not None and s.value == pytest.approx(-0.4)
    assert s.confidence == pytest.approx(0.8 / 3)


def test_news_ignores_future_and_too_old_events_and_returns_none_without_events() -> None:
    future = NewsEvent("BULLISH", 1, "CONFIRMED_FACT", NOW + timedelta(hours=1))
    old = ev("BULLISH", 1, "CONFIRMED_FACT", 20)
    assert news_score([future, old], NOW, days, local) is None
    assert news_score([], NOW, days, local) is None


def test_news_is_clipped_and_confidence_caps_at_0_8() -> None:
    s = news_score([ev("BULLISH", 1, "CONFIRMED_FACT", 0)] * 5, NOW, days, local)
    assert s is not None and s.value == 1.0 and s.confidence == pytest.approx(0.8)


def test_calendar_day_counter_uses_trading_sessions() -> None:
    class Cal:
        def sessions(self, a: date, b: date) -> list[date]:
            out, d = [], a
            while d <= b:
                if d.weekday() < 5:
                    out.append(d)
                d += timedelta(days=1)
            return out

        def is_trading_day(self, d: date) -> bool:
            return d.weekday() < 5

    between = calendar_day_counter(Cal())
    assert between(date(2026, 12, 18), date(2026, 12, 18)) == 0  # Fri -> Fri
    assert between(date(2026, 12, 18), date(2026, 12, 21)) == 1  # Fri -> Mon
    assert between(date(2026, 12, 19), date(2026, 12, 21)) == 1  # Sat -> Mon
    assert between(date(2026, 12, 21), date(2026, 12, 18)) == -1
