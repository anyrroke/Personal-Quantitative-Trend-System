"""CTA-1 unit tests: indicators, families, regime, multi-timeframe alignment, ensemble,
sizing and missing data. Hand-checkable inputs; no network."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta

import pytest

from pqp.strategies.cta import (
    breakout,
    ensemble,
    momentum,
    moving_average,
    multi_timeframe,
    regime_detector,
)
from pqp.strategies.cta.config import CtaConfig, normalize_symbol
from pqp.strategies.cta.data_adapter import (
    CBar,
    adjust_daily,
    clean,
    extended,
    make_series,
    regular,
    resample,
)
from pqp.strategies.cta.position_sizing import size
from pqp.strategies.cta.volatility_target import ewma_vol, hist_vol, sizing_vol
from tests.unit.cta.synthetic import bars_from_closes, regime_path, series, walk

CFG = CtaConfig()


# ---- configuration -----------------------------------------------------------------------
def test_config_is_versioned_hashed_and_validated() -> None:
    rec = CFG.record()
    assert rec["version"] == "cta-v1" and len(rec["params_hash"]) == 12
    assert CFG.with_(stop_atr=2.0).params_hash() != CFG.params_hash()
    assert CtaConfig().params_hash() == CFG.params_hash()  # deterministic
    with pytest.raises(ValueError):
        CtaConfig(momentum_weights=(1.0,))
    with pytest.raises(ValueError):
        CtaConfig(direction_threshold=0.6, strong_threshold=0.5)
    assert normalize_symbol(" f5 ", {"F5": "FFIV"}) == "FFIV"
    assert normalize_symbol(" mu ") == "MU"
    assert CFG.universe == ()  # the pool is configuration, loaded by the service layer
    assert CFG.with_(universe=("MU",)).params_hash() == CFG.params_hash()  # not a parameter


# ---- 3.1 momentum ------------------------------------------------------------------------
def test_tsmom_is_vol_normalised_and_hand_checkable() -> None:
    closes = walk(400, 0.001, seed=1)
    cols = momentum.tsmom(closes, CFG)
    t = 399
    sig = hist_vol(closes, CFG.momentum_vol_window)[t]
    assert sig is not None
    for lb in (20, 60, 120, 250):
        z = math.log(closes[t] / closes[t - lb]) / (sig * math.sqrt(lb / 252))
        assert cols[lb][t] == pytest.approx(max(-1, min(1, z)))
        assert cols[lb][lb - 1] is None  # needs lb prior closes
    fam = momentum.family(cols, CFG, len(closes))
    w = dict(zip(CFG.momentum_lookbacks, CFG.momentum_weights, strict=True))
    assert fam[t] == pytest.approx(sum(w[lb] * cols[lb][t] for lb in w) / sum(w.values()))


def test_momentum_family_renormalises_missing_lookbacks() -> None:
    closes = walk(150, 0.003, seed=2)
    cols = momentum.tsmom(closes, CFG)
    fam = momentum.family(cols, CFG, len(closes))
    t = 149  # 250-day lookback missing; 20/60/120 present
    assert cols[250][t] is None
    exp = (0.1 * cols[20][t] + 0.2 * cols[60][t] + 0.3 * cols[120][t]) / 0.6
    assert fam[t] == pytest.approx(exp)
    ex = momentum.explain(closes, cols, fam[t], t)
    assert [r["status"] for r in ex["lookbacks"]] == ["OK", "OK", "OK", "NOT_AVAILABLE"]


# ---- 3.2 moving averages -----------------------------------------------------------------
def test_moving_average_alignment_slope_position_and_cross() -> None:
    up = [100 * 1.004**i for i in range(400)]
    s = series(up)
    blk = ensemble.daily_blocks(s, CFG)
    c = moving_average.components(up, blk["avgs"], blk["vol"]["atr"], CFG, 399)
    assert c["alignment"] == 1.0 and c["position"] == 1.0 and c["slope"] > 0
    down = up[:300] + [up[299] * 0.99**i for i in range(1, 101)]
    s2 = series(down)
    blk2 = ensemble.daily_blocks(s2, CFG)
    ex = moving_average.explain(down, blk2["avgs"], blk2["vol"]["atr"], None, CFG, 399)
    assert ex["components"]["position"] == -1.0
    seen = [
        moving_average.explain(down, blk2["avgs"], blk2["vol"]["atr"], None, CFG, t)["crosses"][
            "EMA20/EMA50"
        ]
        for t in range(300, 400)
    ]
    hits = [x for x in seen if x]
    assert hits and {x["type"] for x in hits} == {"DEATH"}  # only a death cross, and recent


# ---- 3.3 Donchian ------------------------------------------------------------------------
def test_donchian_channel_excludes_the_current_bar() -> None:
    highs = [10, 11, 12, 13, 50]
    lows = [9, 8, 7, 6, 1]
    up, lo = breakout.channel(highs, lows, 3)
    assert up[:3] == [None, None, None]
    assert up[3] == 12 and lo[3] == 7  # bars 0..2 only
    assert up[4] == 13 and lo[4] == 6  # bar 4's own 50 / 1 never used


def test_breakout_needs_the_atr_filter_and_exits_on_the_exit_channel() -> None:
    n = 30
    closes = [100.0] * n + [100.4, 103.0, 101.0, 95.0]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]
    atrs: list[float | None] = [None] + [2.0] * (len(closes) - 1)
    st, ev = breakout.system(closes, highs, lows, atrs, 20, 10, 0.25, True)
    assert st[n] == 0.0  # 100.4 > 100.5? no -> no breakout
    assert st[n + 1] == 1.0 and ev[n + 1] == "BREAKOUT_UP"  # 103 > 100.5 + 0.5
    assert st[n + 3] == -1.0 or st[n + 3] == 0.0  # 95 below the exit low -> long closed
    assert ev[n + 3] in ("EXIT_LONG", "BREAKOUT_DOWN")


# ---- 3.4 volatility ----------------------------------------------------------------------
def test_volatility_estimates_and_floor() -> None:
    closes = walk(300, 0.0, vol=0.02, seed=4)
    hv = hist_vol(closes, 20)
    r = [math.log(closes[i] / closes[i - 1]) for i in range(280, 300)]
    m = sum(r) / 20
    assert hv[299] == pytest.approx(math.sqrt(sum((x - m) ** 2 for x in r) / 19 * 252))
    ew = ewma_vol(closes, 0.94)
    assert ew[19] is None and ew[20] is not None
    assert sizing_vol(0.05, 0.06, 0.15) == 0.15  # quiet market: floored
    assert sizing_vol(0.40, 0.30, 0.15) == 0.40  # the larger estimate wins
    assert sizing_vol(None, None, 0.15) is None


def test_low_volatility_never_sizes_above_the_floor_and_caps_bind() -> None:
    a = size(1e6, 100.0, 0.5, sizing_vol(0.02, 0.02, CFG.vol_floor), 0.9, "TRENDING", 1e9, CFG)
    b = size(1e6, 100.0, 0.5, sizing_vol(0.10, 0.10, CFG.vol_floor), 0.9, "TRENDING", 1e9, CFG)
    assert a.weight == b.weight  # both at the floor
    assert a.weight <= CFG.max_single_weight
    tiny_adv = size(1e6, 100.0, 2.0, 0.3, 0.9, "TRENDING", 1e6, CFG)
    assert tiny_adv.binding == "LIQUIDITY_ADV" and tiny_adv.weight == pytest.approx(0.01)
    weak = size(1e6, 100.0, 2.0, 0.3, 0.1, "TRENDING", 1e9, CFG)
    assert weak.weight == 0.0 and weak.binding == "BELOW_DIRECTION_THRESHOLD"
    short = size(1e6, 100.0, 2.0, 0.3, -0.9, "RANGING", 1e9, CFG)
    long_ = size(1e6, 100.0, 2.0, 0.3, 0.9, "TRENDING", 1e9, CFG)
    assert short.weight < 0 and abs(short.weight) == pytest.approx(long_.weight * 0.5)
    no_short = size(1e6, 100.0, 2.0, 0.3, -0.9, "TRENDING", 1e9, CFG.with_(allow_short=False))
    assert no_short.weight == 0.0
    risk = long_.risk_to_stop / 1e6
    assert risk <= CFG.risk_per_position + 1e-12


# ---- 3.5 regime --------------------------------------------------------------------------
def test_adx_is_high_in_a_trend_and_low_in_a_range() -> None:
    up = [100 + i for i in range(80)]
    ax = regime_detector.adx([c + 1 for c in up], [c - 1 for c in up], up, 14)
    assert ax[26] is None and ax[27] is not None and ax[-1] > 50
    flat = [100 + (1 if i % 2 else -1) for i in range(80)]
    ax2 = regime_detector.adx([c + 1 for c in flat], [c - 1 for c in flat], flat, 14)
    assert ax2[-1] < 20


def test_regime_rules_and_confidence() -> None:
    base = {
        "adx": 35.0,
        "persistence": 0.9,
        "vol_percentile": 0.5,
        "vol_ratio": 1.0,
        "breakout_strength": 1.2,
        "momentum": 0.6,
        "slope": 0.4,
    }
    r, conf, items = regime_detector.classify(base, CFG)
    assert r == "TRENDING" and conf == 1.0 and items
    assert (
        regime_detector.classify(
            {**base, "adx": 12.0, "persistence": 0.5, "breakout_strength": 0.1}, CFG
        )[0]
        == "RANGING"
    )
    assert (
        regime_detector.classify({**base, "vol_percentile": 0.95, "vol_ratio": 2.0}, CFG)[0]
        == "HIGH_VOLATILITY"
    )
    assert regime_detector.classify({**base, "adx": 22.0}, CFG)[0] == "TRANSITION"


def test_regime_series_sees_trend_then_range() -> None:
    s = series(regime_path())
    blk = ensemble.daily_blocks(s, CFG)
    reg = blk["regime"]["regime"]
    assert reg[280] == "TRENDING"
    assert "RANGING" in reg[700:900] or "TRANSITION" in reg[700:900]
    assert set(r for r in reg if r) <= set(regime_detector.REGIMES)


# ---- 3.6 multi-timeframe alignment -------------------------------------------------------
def _intraday(
    day: date, minutes: int, n: int, session: str, start: datetime, p0: float, step: float
) -> list[CBar]:
    out = []
    for i in range(n):
        t = start + timedelta(minutes=minutes * i)
        p = p0 + step * i
        out.append(CBar(t, p, p + 0.2, p - 0.2, p + step / 2, 1000.0, session, day))
    return out


def test_resample_anchors_at_the_regular_open_and_drops_incomplete_buckets() -> None:
    d = date(2026, 12, 21)
    op = datetime(2026, 12, 21, 14, 30, tzinfo=UTC)
    cl = op + timedelta(hours=6, minutes=30)
    h1 = _intraday(d, 60, 7, "REGULAR", op, 100, 1)  # 14:30 .. 20:30
    pre = _intraday(d, 60, 3, "PRE", op - timedelta(hours=3), 90, 1)
    bars, inc = resample(pre + h1, 240, 60, lambda _d: (op, cl))
    assert [b.ts for b in bars] == [op, op + timedelta(hours=4)]
    assert bars[0].open == 100 and bars[0].close == h1[3].close  # 4 regular bars, no PRE bar
    assert bars[1].high == max(b.high for b in h1[4:]) and inc == 0
    bars2, inc2 = resample(pre + h1[:-1], 240, 60, lambda _d: (op, cl))  # last hour missing
    assert len(bars2) == 1 and inc2 == 1
    assert regular(pre + h1) == h1 and extended(pre + h1) == pre


def test_multi_timeframe_weights_missing_frames_and_extended_hours_cannot_flip() -> None:
    up = bars_from_closes([100 * 1.003**i for i in range(300)])
    d = date(2026, 12, 21)
    op = datetime(2026, 12, 21, 14, 30, tzinfo=UTC)
    h1 = _intraday(d, 60, 120, "REGULAR", op - timedelta(hours=120), 100, 0.3)
    res = multi_timeframe.combine({"1d": up, "1h": h1}, CFG)
    assert "TIMEFRAME_MISSING:4h" in res["flags"] and res["score"] > 0
    w = CFG.tf_weights()
    rows = {r["timeframe"]: r["score"] for r in res["timeframes"]}
    exp = (w["1d"] * rows["1d"] + w["1h"] * rows["1h"]) / (w["1d"] + w["1h"])
    assert res["score"] == pytest.approx(exp)
    crash = [CBar(h1[-1].ts + timedelta(hours=10), 60, 61, 50, 55, 10.0, "PRE", d)]
    res2 = multi_timeframe.combine({"1d": up, "1h": h1}, CFG, crash)
    assert res2["long_term"] == res["long_term"]  # pre-market never touches the daily view
    assert res2["short_term"] > 0  # damped, not flipped
    assert res2["short_term"] >= res["short_term"] * (1 - CFG.extended_max_influence) - 1e-12
    assert res2["extended_hours"]["damping_applied"] <= CFG.extended_max_influence


# ---- ensemble ----------------------------------------------------------------------------
def test_correlated_families_are_down_weighted_and_traceable() -> None:
    fams = {
        "momentum": [0.1 * i for i in range(100)],
        "moving_average": [0.1 * i + 0.01 for i in range(100)],
        "breakout": [math.sin(i) for i in range(100)],
    }
    corr = ensemble.correlation_matrix(fams, 99, 250)
    assert corr["momentum"]["moving_average"] == pytest.approx(1.0)
    w = ensemble.penalised_weights([*fams, "multi_timeframe"], corr, CFG)
    base = CFG.fam_weights()
    assert w["momentum"]["weight"] < base["momentum"] / 1.9  # its twin halves it
    assert w["breakout"]["weight"] > w["momentum"]["weight"] * 0.9
    d = ensemble.decide(
        {"momentum": 0.8, "moving_average": 0.8, "breakout": -0.2, "multi_timeframe": None},
        w,
        "TRENDING",
        CFG,
    )
    assert d["direction"] == "LONG" and 50 < d["trend_score"] <= 100
    assert sum(x["contribution"] for x in d["contributions"].values()) == pytest.approx(
        d["composite"]
    )
    assert d["missing_families"] == ["multi_timeframe"]


def test_snapshot_outputs_every_required_field() -> None:
    s = series(regime_path())
    blk = ensemble.daily_blocks(s, CFG)
    snap = ensemble.snapshot(s, blk, CFG, 290)
    for k in ("trend_score", "direction", "strength", "confidence", "regime", "references"):
        assert k in snap
    assert snap["direction"] == "LONG"
    ref = snap["references"]
    assert ref["stop"] < ref["entry"] and ref["exit"] < ref["entry"]


# ---- missing / bad data ------------------------------------------------------------------
def test_clean_drops_bad_bars_and_repairs_high_low() -> None:
    t = datetime(2026, 1, 2, tzinfo=UTC)
    good = CBar(t, 10, 11, 9, 10.5, 100.0)
    bad = CBar(t + timedelta(days=1), float("nan"), 11, 9, 10, 100.0)
    neg = CBar(t + timedelta(days=2), 10, 11, 9, -1, 100.0)
    odd = CBar(t + timedelta(days=3), 10, 10.2, 9.9, 10.5, None)  # close above high
    out, q = clean([odd, good, bad, neg, good])
    assert [b.ts for b in out] == [t, t + timedelta(days=3)]
    assert out[1].high == 10.5
    assert q == {
        "bars": 2,
        "dropped_invalid": 2,
        "dropped_duplicate": 1,
        "repaired_high_low": 1,
        "zero_volume_bars": 0,
        "missing_volume_bars": 1,
    }


def test_dividend_adjustment_and_missing_adjusted_closes() -> None:
    b = bars_from_closes([100.0, 100.0, 98.0, 98.0])
    adj, last, flags = adjust_daily(b, [98.0, 98.0, 98.0, None])  # $2 dividend at bar 2
    assert [round(x.close, 6) for x in adj] == [98.0, 98.0, 98.0, 98.0]  # no fake drop
    assert last == 1.0 and flags == ["ADJ_CLOSE_PARTLY_MISSING"]


def test_short_history_and_gaps_are_reported_not_scored() -> None:
    b = bars_from_closes(walk(90, 0.001))
    expected = [x.day for x in b]
    s = make_series("NEW", "1d", b[:20] + b[21:], [x.close for x in b[:20] + b[21:]], expected)
    assert "MISSING_SESSIONS:1" in s.flags
    blk = ensemble.daily_blocks(s, CFG)
    assert blk["families"]["momentum"][-1] is not None  # 20-day lookback exists
    assert blk["mom_cols"][250][-1] is None
    snap = ensemble.snapshot(s, blk, CFG)
    assert snap["status"] == "PARTIAL" and snap["missing_families"]
    tiny = series(walk(10, 0.001))
    snap2 = ensemble.snapshot(tiny, ensemble.daily_blocks(tiny, CFG), CFG)
    assert snap2["status"] == "INSUFFICIENT_DATA" and snap2["direction"] == "NEUTRAL"


def test_cta_engine_imports_only_stdlib_and_pure_pqp_modules() -> None:
    """strategies/cta stays pure: no network, no database, no vendor SDK, no service layer."""
    import ast
    import sys
    from pathlib import Path

    import pqp.strategies.cta as pkg

    allowed_pqp = ("pqp.strategies.cta", "pqp.factors.indicators", "pqp.backtest.costs",
                   "pqp.backtest.metrics")  # fmt: skip
    root = Path(pkg.__file__).parent
    bad: list[str] = []
    for f in sorted(root.glob("*.py")):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for n in names:
                top = n.split(".")[0]
                if top == "pqp":
                    if not n.startswith(allowed_pqp):
                        bad.append(f"{f.name}: {n}")
                elif top not in sys.stdlib_module_names and top != "__future__":
                    bad.append(f"{f.name}: {n}")
    assert bad == []
