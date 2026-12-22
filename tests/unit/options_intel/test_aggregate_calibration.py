"""Cross-asset aggregation without duplicate exposure, the eight market answers, and
point-in-time calibration (2026-12-19). SYNTHETIC inputs; covers large tech, semiconductor,
financial, healthcare, small cap (IWM), SPX / SPY, NDX / QQQ and an underlying without
options."""

from __future__ import annotations

import math
import random
from typing import Any

import pytest

from pqp.options_intel import aggregate as agg
from pqp.options_intel import calibration as cal
from pqp.options_intel import sentiment
from tests.unit.options_intel.helpers import NOW, R, chain, closes


def unit(
    sym: str,
    iid: int,
    asset: str,
    *,
    put_skew: float = 0.6,
    call_oi: float = 1000,
    put_oi: float = 1000,
    sector: str | None = None,
    industry: str | None = None,
    tracks: str | None = None,
    cap: float | None = None,
    scale: float = 1.0,
    no_options: bool = False,
) -> agg.Unit:
    snap = (
        None
        if no_options
        else chain(sym, put_skew=put_skew, call_oi=call_oi * scale, put_oi=put_oi * scale)
    )
    rep = sentiment.analyse(
        snap, underlying=sym, instrument_id=iid, asset_type=asset, now=NOW, r=R, closes=closes(300)
    ).as_dict()
    return agg.Unit(sym, iid, asset, rep, sector, industry, "test profile", tracks, cap)


@pytest.fixture(scope="module")
def universe() -> list[agg.Unit]:
    return [
        unit(
            "AAPL",
            8,
            "STOCK",
            sector="Technology",
            industry="Consumer Electronics",
            cap=3e12,
            put_skew=0.1,
            call_oi=3000,
            put_oi=500,
        ),
        unit(
            "NVDA",
            2,
            "STOCK",
            sector="Technology",
            industry="Semiconductors",
            cap=4e12,
            put_skew=0.0,
            call_oi=4000,
            put_oi=400,
        ),
        unit("MU", 1, "STOCK", sector="Technology", industry="Semiconductors", cap=1e11),
        unit(
            "BRK.B",
            7,
            "STOCK",
            sector="Financial Services",
            cap=None,
            put_skew=1.0,
            call_oi=400,
            put_oi=2000,
        ),
        unit("MRNA", 6, "STOCK", sector="Healthcare", cap=2e10),
        unit("SPX", 14, "INDEX", no_options=True),
        unit("SPY", 21, "ETF", tracks="SPX", scale=10, put_skew=1.2, call_oi=500, put_oi=3000),
        unit("NDX", 15, "INDEX", scale=1),
        unit("QQQ", 22, "ETF", tracks="NDX", scale=5),
        unit("IWM", 24, "ETF", tracks="RUT", scale=2),
        unit("COMP", 16, "INDEX", no_options=True),
    ]


def test_index_clusters_count_once_and_name_their_representative(universe: Any) -> None:
    gs = agg.groups(universe)
    sp = gs["sp500"]
    assert sp.members == ["SPX", "SPY"] and sp.kind == "INDEX_CLUSTER"
    assert sp.components["tail_risk"]["representative"] == "SPY"
    assert any("PROXY_VIA_TRACKING_ETF" in n for n in sp.notes)
    nd = gs["nasdaq"]  # NDX and QQQ both have data -> most liquid is the representative
    assert nd.components["call_crowding"]["representative"] == "QQQ"
    assert set(nd.components["call_crowding"]["cross_check"]) == {"NDX"}
    assert gs["russell2000"].components["tail_risk"]["representative"] == "IWM"
    assert gs["nasdaq_composite"].status == "DATA_UNAVAILABLE"  # COMP: no options, no ETF


def test_stock_groups_never_mix_indices_or_etfs_and_report_each_weighting(universe: Any) -> None:
    gs = agg.groups(universe)
    us = gs["us_equity"]
    assert set(us.members) == {"AAPL", "NVDA", "MU", "BRK.B", "MRNA"}
    c = us.components["directional_optimism"]
    assert c["equal"]["n"] == 5 and c["market_cap"]["n"] == 4
    assert c["market_cap"]["excluded_no_weight"] == ["BRK.B"]
    assert c["equal"]["value"] != c["market_cap"]["value"]  # different weightings, not merged
    assert gs["semiconductor"].members == ["NVDA", "MU"]
    assert gs["financial"].members == ["BRK.B"] and gs["healthcare"].members == ["MRNA"]
    assert gs["energy"].status == "DATA_UNAVAILABLE" and gs["energy"].members == []
    assert us.breadth["members_with_data"] == 5


def test_answers_are_rule_based_and_say_when_data_is_insufficient(universe: Any) -> None:
    gs = agg.groups(universe)
    a = agg.answers(universe, gs)
    assert set(a) == {
        "q1_market_overly_optimistic",
        "q2_call_crowded_underlyings",
        "q3_sector_flow_divergence",
        "q4_downside_tail_underpriced",
        "q5_iv_well_above_rv",
        "q6_index_rally_supported_by_single_stocks",
        "q7_nonlinear_feedback_risk",
    }
    assert "NVDA" in a["q2_call_crowded_underlyings"]["answer"]
    assert all("UNCALIBRATED" in v["flags"] for v in a.values())
    empty = agg.groups([unit("COMP", 16, "INDEX", no_options=True)])
    e = agg.answers([], empty)
    assert e["q1_market_overly_optimistic"]["answer"] == "INSUFFICIENT_DATA"
    assert e["q7_nonlinear_feedback_risk"]["answer"] == "INSUFFICIENT_DATA"


# ---- calibration -------------------------------------------------------------------------------


def series(n: int, seed: int = 1) -> tuple[list[float], list[float]]:
    """Persistent regimes (20-day blocks): a high feature means a negative drift over the
    following days, so the feature at t carries real information about t+1..t+5."""
    rng = random.Random(seed)
    feat: list[float] = []
    while len(feat) < n:
        level = rng.random()
        feat += [min(1.0, max(0.0, level + rng.gauss(0, 0.05))) for _ in range(20)]
    feat = feat[:n]
    px = [100.0]
    for i in range(1, n):
        drift = -0.006 if feat[i - 1] > 0.7 else 0.001
        px.append(px[-1] * math.exp(drift + rng.gauss(0, 0.01)))
    return feat, px


def test_walk_forward_finds_real_signal_out_of_sample() -> None:
    feat, px = series(3000)
    fwd = cal.forward_returns(px, 5)
    event = [None if r is None else r < -0.01 for r in fwd]
    c = cal.walk_forward(
        feat, event, 5, event="5d drop > 1%", feature_name="synthetic", min_train=500
    )
    assert c.sample_size > 400 and c.brier is not None and c.climatology_brier is not None
    assert c.brier_skill is not None and c.brier_skill > 0.02
    assert c.calibration_error is not None and c.calibration_error < 0.1
    lo, hi = c.brier_ci90  # type: ignore[misc]
    assert lo <= c.brier <= hi


def test_no_look_ahead_future_information_cannot_be_exploited() -> None:
    """The event at t is decided by the FEATURE at t+5 (pure future information). A point-in-
    time model must not beat climatology - if the training window leaked future rows it
    would."""
    rng = random.Random(9)
    feat = [rng.random() for _ in range(3000)]
    event: list[bool | None] = [
        feat[i + 5] > 0.7 if i + 5 < len(feat) else None for i in range(len(feat))
    ]
    c = cal.walk_forward(feat, event, 5, event="future", feature_name="noise", min_train=500)
    assert c.brier_skill is not None and c.brier_skill < 0.02


def test_state_distribution_and_rolling_rv_are_point_in_time() -> None:
    px = closes(800, vol=0.2)
    rv = cal.rolling_rv(px, 20)
    assert rv[19] is None and rv[20] is not None
    assert rv[100] == pytest.approx(cal.rolling_rv(px[:101], 20)[100])  # no later data used
    d = cal.state_distribution(rv, px)
    assert d["bucket"] in range(5) and d["20d"]["n"] > 50  # type: ignore[index]
    assert cal.state_distribution([None, 1.0], [1.0, 2.0])["status"] == "INSUFFICIENT_HISTORY"


def test_vendor_decimal_weights_are_accepted(universe: Any) -> None:
    """Real FMP marketCap arrives as Decimal (found in the first live run)."""
    from dataclasses import replace
    from decimal import Decimal

    us = [
        replace(u, market_cap=Decimal(str(u.market_cap))) if u.market_cap else u for u in universe
    ]
    g = agg.groups(us)["us_equity"].components["directional_optimism"]["market_cap"]
    assert g["n"] == 4 and g["value"] is not None


def test_training_rows_never_include_an_open_outcome_window() -> None:
    for t, h in ((100, 5), (750, 20), (3, 5)):
        idx = cal.training_indices(t, h)
        assert all(j + h <= t for j in idx)
        assert (len(idx) == t - h + 1) if t >= h else len(idx) == 0
