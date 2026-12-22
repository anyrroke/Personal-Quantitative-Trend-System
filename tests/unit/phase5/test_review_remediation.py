"""Phase 5 review remediation R1: regression tests for the original failure scenarios.

P1-A  window-named indicators need their full window (252-day indicators from 252 bars);
P1-B  VIX = 34 with every other component neutral / partly missing reaches R1 / WATCH on its
      own, and never more than R1 (UNVALIDATED threshold; no claim of crash prediction);
P1-C  risk level -> default review status in RiskAlertBook, EXIT_THESIS_INVALIDATED priority.

SYNTHETIC TEST DATA only.
"""

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from pqp.core.enums import Interval
from pqp.intelligence import catalog, risk
from pqp.intelligence.mtf import analyse as mtf_analyse
from pqp.intelligence.regime import (
    INDEX_MIN_BARS,
    VIX_MIN_BARS,
    MarketInput,
    Observation,
    RegimeReport,
    analyse,
    observe,
)
from pqp.intelligence.replay import truncate
from pqp.intelligence.risk import (
    VIX_WATCH_LEVEL,
    RiskAction,
    RiskAlertBook,
    RiskLevel,
    default_action,
    market_risk,
    stock_risk,
)
from tests.unit.phase5.market_synthetic import build, close_of
from tests.unit.phase5.series_helpers import AS_OF, daily, weekly, zigzag

T0 = datetime(2026, 11, 13, 22, 0, tzinfo=UTC)
BOUNDARIES = (29, 30, 210, 251, 252)

# ---- P1-A: history length -----------------------------------------------------------------------


@pytest.mark.parametrize("n", BOUNDARIES)
def test_index_indicators_gated_by_their_own_window(n: int) -> None:
    obs = observe(MarketInput(AS_OF, {"SPX": daily(zigzag(n, 100, 0.001))}))
    for name, need in INDEX_MIN_BARS.items():
        o = obs[f"SPX.{name}"]
        if n >= need:
            assert o.status == "OK", (n, name)
        else:
            assert o.status == "INSUFFICIENT_HISTORY" and o.value is None, (n, name)
            assert f"{n} bars < {need}" in o.detail


def test_drawdown_252_boundary_values() -> None:
    for n in (210, 251):
        o = observe(MarketInput(AS_OF, {"SPX": daily(zigzag(n, 100, 0.001))}))
        assert o["SPX.drawdown_252"].status == "INSUFFICIENT_HISTORY"
    closes = [200.0] + [100.0] * 251  # the 1y high is the first of exactly 252 bars
    o = observe(MarketInput(AS_OF, {"SPX": daily(closes)}))
    assert o["SPX.drawdown_252"].value == pytest.approx(-0.5)


@pytest.mark.parametrize("n", BOUNDARIES)
def test_vix_indicators_gated_by_their_own_window(n: int) -> None:
    vix = daily([15.0 + (i % 7) for i in range(n)], [None] * n, symbol="VIX")
    obs = observe(MarketInput(AS_OF, {}, vix=vix))
    for name, need in VIX_MIN_BARS.items():
        status = obs[f"VIX.{name}"].status
        assert status == ("OK" if n >= need else "INSUFFICIENT_HISTORY"), (n, name)
    assert obs["VIX.level"].status == "OK"  # 29 / 30 bars still give the level
    assert (obs["VIX.percentile_252"].status == "OK") is (n >= 252)


def test_vix_percentile_uses_exactly_252_bars() -> None:
    values = [50.0] * 10 + [10.0 + i * 0.01 for i in range(252)]  # old spike outside the window
    vix = daily(values, [None] * len(values), symbol="VIX")
    o = observe(MarketInput(AS_OF, {}, vix=vix))
    assert o["VIX.percentile_252"].value == pytest.approx(1.0)


def test_short_history_is_not_treated_as_a_normal_market() -> None:
    m = build("CRASH_REPLAY")
    cut = truncate(m.inp, close_of(m.days[251]))  # 252nd session: everything available
    short = truncate(m.inp, close_of(m.days[250]))  # 251 sessions: 252-day indicators missing
    full_score = market_risk(analyse(cut))
    s = market_risk(analyse(short))
    dd = next(c for c in s.components if c.name == "drawdown")
    vp = next(c for c in s.components if c.name == "vix_percentile")
    assert dd.risk is None and dd.evidence == "MISSING"
    assert vp.risk is None and vp.evidence == "MISSING"
    assert s.coverage < full_score.coverage == 1.0
    tiny = market_risk(analyse(truncate(m.inp, close_of(m.days[28]))))  # 29 sessions
    assert tiny.level is None and tiny.status == "INSUFFICIENT_DATA"


def test_regime_rules_needing_missing_indicators_stay_inactive() -> None:
    m = build("BULL")
    r = analyse(truncate(m.inp, close_of(m.days[150])))  # structure needs 200 bars
    up = next(i for i in r.inferences if i.label == "TRENDING_UP")
    assert up.active is False and up.confidence < 1.0
    assert r.observations["SPX.ret_20"].status == "OK"  # other indicators are kept


@pytest.mark.parametrize("n,expect_missing", [(251, True), (252, False)])
def test_stock_drawdown_needs_a_full_year(n: int, expect_missing: bool) -> None:
    d = daily(zigzag(n, 100, 0.001))
    s, _, _ = stock_risk("ZZSYN", AS_OF, mtf_analyse({Interval.D1: d}, AS_OF), d)
    dd = next(c for c in s.components if c.name == "drawdown")
    assert (dd.risk is None) is expect_missing


def test_catalog_lists_minimum_histories() -> None:
    assert catalog.check() == []
    names = catalog.by_name()
    assert names["regime.INDEX.drawdown_252"].note == "min history 252 daily bars"
    assert names["regime.VIX.percentile_252"].note == "min history 252 daily bars"
    assert "INSUFFICIENT_HISTORY" in names["regime.INDEX.drawdown_252"].missing


# ---- P1-B: VIX = 34 alone ------------------------------------------------------------------------

NEUTRAL = {
    "VIX.level": 15.0, "VIX.change_20": 0.0, "VIX.percentile_252": 0.5,
    "BREADTH.above_sma50": 0.7, "SPX.drawdown_252": -0.01, "LEADERS.above_sma50": 0.8,
    "SECTORS.defensive_minus_cyclical": -0.01, "HY_OAS.change_20": 0.0, "CURVE_10Y_2Y": 0.5,
    "DXY.change_20": 0.0, "DGS10.change_20": 0.0, "RUT.rs_vs_SPX": 0.0,
    "SPX.distribution_25": 1.0, "SPX.above_sma200": 1.0, "NDX.above_sma200": 1.0,
    "SPX.structure": 1.0, "NDX.structure": 1.0, "SPX.rvol_20": 0.12, "SPX.ret_20": 0.01,
}  # fmt: skip


def regime(values: Mapping[str, float | None]) -> RegimeReport:
    obs = {k: Observation(k, v, "OK" if v is not None else "MISSING", "test", T0)
           for k, v in values.items()}  # fmt: skip
    return RegimeReport("regime-v1", "UNVALIDATED", T0, obs, (), "UNKNOWN", 1.0)


def test_neutral_market_is_r0() -> None:
    s = market_risk(regime(NEUTRAL))
    assert s.level is RiskLevel.R0 and s.floor_reasons == ()


def test_vix_34_alone_reaches_watch() -> None:
    s = market_risk(regime({**NEUTRAL, "VIX.level": 34.0}))
    assert s.anticipation is not None and s.anticipation < 35  # not raised by the averages
    assert s.confirmation is not None and s.confirmation < 25
    assert s.level is RiskLevel.R1
    assert any("VIX.level 34.0 >= 30.0" in r and "UNVALIDATED" in r for r in s.floor_reasons)
    assert default_action(s.level) is RiskAction.WATCH


def test_vix_34_with_partly_missing_components_still_watch() -> None:
    values: dict[str, float | None] = {**NEUTRAL, "VIX.level": 34.0}
    for k in ("VIX.change_20", "VIX.percentile_252", "HY_OAS.change_20", "LEADERS.above_sma50",
              "SPX.rvol_20"):  # fmt: skip
        values[k] = None
    s = market_risk(regime(values))
    assert s.status == "OK" and s.coverage < 1.0
    assert s.level is RiskLevel.R1


@pytest.mark.parametrize("vix", [34.0, 45.0, 80.0])
def test_vix_alone_never_exceeds_r1(vix: float) -> None:
    assert market_risk(regime({**NEUTRAL, "VIX.level": vix})).level is RiskLevel.R1


def test_vix_below_threshold_stays_r0_and_threshold_documented() -> None:
    assert VIX_WATCH_LEVEL == 30.0
    s = market_risk(regime({**NEUTRAL, "VIX.level": 29.9}))
    assert s.level is RiskLevel.R0 and s.calibration == "UNVALIDATED"


def test_floor_never_applies_to_insufficient_data() -> None:
    values: dict[str, float | None] = dict.fromkeys(NEUTRAL)
    values["VIX.level"] = 34.0
    s = market_risk(regime(values))
    assert s.level is None and s.status == "INSUFFICIENT_DATA"


# ---- P1-C: level -> review status --------------------------------------------------------------


@pytest.mark.parametrize(
    "level,action",
    [(RiskLevel.R0, RiskAction.NONE), (RiskLevel.R1, RiskAction.WATCH),
     (RiskLevel.R2, RiskAction.CAUTION), (RiskLevel.R3, RiskAction.REDUCE_RISK_REVIEW),
     (RiskLevel.R4, RiskAction.REDUCE_RISK_REVIEW), (None, RiskAction.WATCH)],
)  # fmt: skip
def test_default_action_mapping(level: RiskLevel | None, action: RiskAction) -> None:
    assert default_action(level) is action
    assert set(risk.LEVEL_ACTION) == set(RiskLevel)


def test_explicit_action_can_raise_but_not_lower() -> None:
    assert default_action(RiskLevel.R3, RiskAction.NONE) is RiskAction.REDUCE_RISK_REVIEW
    assert default_action(RiskLevel.R0, RiskAction.EXIT_THESIS_INVALIDATED) is (
        RiskAction.EXIT_THESIS_INVALIDATED)  # fmt: skip
    assert default_action(None, RiskAction.NONE) is RiskAction.WATCH


def score(level: RiskLevel | None, scope: str = "STOCK", subject: str = "ZZSYN") -> risk.RiskScore:
    return replace(risk.portfolio_risk(T0), scope=scope, subject=subject, level=level,
                   status="OK" if level is not None else "INSUFFICIENT_DATA",
                   anticipation=50.0, confirmation=30.0, coverage=0.9)  # fmt: skip


@pytest.mark.parametrize("level", [RiskLevel.R3, RiskLevel.R4])
def test_high_levels_never_default_to_none(level: RiskLevel) -> None:
    a = RiskAlertBook().update(score(level), T0)
    assert a is not None and a.action is RiskAction.REDUCE_RISK_REVIEW


def test_insufficient_update_shows_watch_not_normal() -> None:
    book = RiskAlertBook()
    book.update(score(RiskLevel.R2), T0)
    a = book.update(score(None), T0 + timedelta(hours=1))
    assert a is not None and a.level is None and a.action is RiskAction.WATCH
    assert a.history[-1][2] == "INSUFFICIENT"


def test_market_and_stock_alerts_generated_separately() -> None:
    book = RiskAlertBook()
    m = market_risk(analyse(build("BEAR").inp))
    d = daily(zigzag(450, 100, 0.0015) + zigzag(250, 190, -0.003))
    mtf = mtf_analyse({Interval.D1: d, Interval.W1: weekly(d)}, AS_OF)
    s, stock_action, _ = stock_risk("ZZSYN", AS_OF, mtf, d)
    am = book.update(m, T0)
    ast = book.update(s, T0, market_level=m.level)
    assert am is not None and ast is not None and len(book.alerts) == 2
    assert am.scope == "MARKET" and am.stock_level is None
    assert am.action is default_action(m.level) is RiskAction.REDUCE_RISK_REVIEW
    assert ast.scope == "STOCK" and ast.stock_level is s.level and ast.market_level is m.level
    assert ast.action is stock_action is RiskAction.REDUCE_RISK_REVIEW


def test_status_follows_escalation_deescalation_resolution_reappearance() -> None:
    book = RiskAlertBook()
    steps = [(RiskLevel.R1, "NEW", RiskAction.WATCH),
             (RiskLevel.R3, "ESCALATED", RiskAction.REDUCE_RISK_REVIEW),
             (RiskLevel.R4, "ESCALATED", RiskAction.REDUCE_RISK_REVIEW),
             (RiskLevel.R2, "DEESCALATED", RiskAction.CAUTION),
             (RiskLevel.R0, "DEESCALATED", RiskAction.NONE),
             (RiskLevel.R0, "RESOLVED", RiskAction.NONE),
             (RiskLevel.R2, "NEW", RiskAction.CAUTION)]  # fmt: skip
    ids = []
    for k, (level, change, action) in enumerate(steps):
        a = book.update(score(level), T0 + timedelta(hours=k))
        assert a is not None and (a.change, a.action) == (change, action), k
        ids.append(a.alert_id)
    assert ids[-1] != ids[0] and len(set(ids[:-1])) == 1 and len(book.alerts) == 1


def test_exit_thesis_invalidated_keeps_priority() -> None:
    book = RiskAlertBook()
    exit_ = RiskAction.EXIT_THESIS_INVALIDATED
    a = book.update(score(RiskLevel.R0), T0, action=exit_)
    assert a is not None and a.change == "NEW" and a.action is exit_  # created even at R0
    for k in (1, 2, 3):  # later updates without an explicit status keep it; no auto-resolve
        a = book.update(score(RiskLevel.R0), T0 + timedelta(hours=k))
        assert a is not None and a.action is exit_ and a.change != "RESOLVED"
    a = book.update(score(RiskLevel.R4), T0 + timedelta(hours=4))
    assert a is not None and a.action is exit_
    a = book.update(score(RiskLevel.R0), T0 + timedelta(hours=5), action=RiskAction.NONE)
    assert a is not None and a.action is RiskAction.NONE  # only an explicit status clears it


def test_stock_risk_thesis_action_and_default_binding() -> None:
    closes = zigzag(700, 100, 0.0015)
    d = daily(closes)
    mtf = mtf_analyse({Interval.D1: d}, AS_OF)
    thesis = risk.Thesis("ZZSYN", T0, "test", (risk.InvalidationRule("CLOSE_BELOW",
                                                                     closes[-1] * 2),))  # fmt: skip
    s, action, _ = stock_risk("ZZSYN", AS_OF, mtf, d, thesis=thesis)
    assert action is RiskAction.EXIT_THESIS_INVALIDATED
    a = RiskAlertBook().update(s, T0, action=action)
    assert a is not None and a.action is RiskAction.EXIT_THESIS_INVALIDATED
