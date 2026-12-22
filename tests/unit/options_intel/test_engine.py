"""Options engine (2026-12-19): Black-Scholes / IV, data quality, volatility metrics, positioning,
flow, sentiment components. SYNTHETIC inputs with known answers; no network."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import date, timedelta

import pytest

from pqp.options_intel import bs, positioning, sentiment, vol
from pqp.options_intel.contracts import (
    Basis,
    ChainSnapshot,
    Quality,
    merge_conflicts,
    validate,
)
from pqp.options_intel.positioning import OptionTrade
from tests.unit.options_intel.helpers import NOW, R, chain, closes

# ---- Black-Scholes ----------------------------------------------------------------------------


def test_reference_price_and_put_call_parity() -> None:
    c = bs.price(True, 100, 100, 1.0, 0.05, 0.0, 0.2)
    p = bs.price(False, 100, 100, 1.0, 0.05, 0.0, 0.2)
    assert c == pytest.approx(10.4506, abs=1e-4)  # textbook value
    assert c - p == pytest.approx(100 - 100 * math.exp(-0.05), abs=1e-9)


def test_greeks_match_finite_differences() -> None:
    args = (100.0, 105.0, 0.5, 0.03, 0.01, 0.3)
    for call in (True, False):
        g = bs.greeks(call, *args)
        h = 1e-3
        up = bs.price(call, args[0] + h, *args[1:])
        dn = bs.price(call, args[0] - h, *args[1:])
        assert g.delta == pytest.approx((up - dn) / (2 * h), rel=1e-5)
        assert g.gamma == pytest.approx((up - 2 * g.price + dn) / h**2, rel=1e-3)
        vu = bs.price(call, *args[:5], args[5] + 0.01)
        assert g.vega == pytest.approx(vu - g.price, rel=1e-2)  # per 1 vol point


def test_implied_vol_round_trips_and_refuses_impossible_prices() -> None:
    for sigma in (0.08, 0.35, 1.2):
        p = bs.price(False, 50, 45, 0.25, 0.04, 0.0, sigma)
        assert bs.implied_vol(False, p, 50, 45, 0.25, 0.04, 0.0) == pytest.approx(sigma, abs=1e-6)
    assert bs.implied_vol(True, 0.0, 100, 100, 0.5, 0.0, 0.0) is None
    assert bs.implied_vol(True, 150.0, 100, 100, 0.5, 0.0, 0.0) is None  # above the upper bound
    with pytest.raises(ValueError):
        bs.price(True, 100, 100, 0.0, 0.0, 0.0, 0.2)


# ---- data quality -----------------------------------------------------------------------------


def test_quality_states_and_model_greeks_are_labelled() -> None:
    snap = chain()
    c = snap.contracts[0]
    assert c.data_quality_status is Quality.VALID and c.greeks_basis is Basis.MODEL_COMPUTED
    crossed = validate(replace(c, bid=2.0, ask=1.0, quality_flags=()), NOW)
    assert (
        crossed.data_quality_status is Quality.INVALID and "CROSSED_QUOTE" in crossed.quality_flags
    )
    no_quote = validate(replace(c, bid=None, ask=None, quality_flags=()), NOW)
    assert no_quote.data_quality_status is Quality.PARTIAL_DATA
    stale = validate(replace(c, source_timestamp=NOW - timedelta(days=5), quality_flags=()), NOW)
    assert stale.data_quality_status is Quality.STALE_DATA
    assert (
        validate(replace(c, implied_volatility=7.0, quality_flags=()), NOW).data_quality_status
        is Quality.INVALID
    )


def test_provider_conflicts_are_reported_not_merged() -> None:
    a = chain(provider="orats").contracts[:4]
    b = [
        replace(x, provider="longbridge", implied_volatility=(x.implied_volatility or 0) + 0.05)
        for x in a
    ]
    out = merge_conflicts(a, b)
    assert len(out) == 4 and all(r["field"] == "implied_volatility" for r in out)
    assert a[0].implied_volatility != b[0].implied_volatility  # nothing overwritten


# ---- volatility -------------------------------------------------------------------------------


def test_atm_iv_term_structure_and_constant_maturity() -> None:
    snap = chain(iv_for_days={9: 0.40, 30: 0.32, 58: 0.30, 93: 0.28})
    ts = vol.term_structure(snap, NOW)
    assert [round(v, 2) for *_, v in ts] == [0.40, 0.32, 0.30, 0.28]
    iv30 = vol.constant_maturity_iv(ts, 30)
    assert iv30 == pytest.approx(0.32, abs=0.01)
    assert vol.constant_maturity_iv(ts, 200) is None  # no extrapolation
    slope = vol.term_slope(snap, NOW)
    assert slope.value is not None and slope.value < 0  # inverted (falling) curve


def test_skews_reflect_the_smile() -> None:
    put_heavy = vol.skews(chain(put_skew=0.9), NOW)
    assert put_heavy["put_skew_25d"].value > 0 and put_heavy["risk_reversal_25d"].value < 0
    flatter = vol.skews(chain(put_skew=0.0), NOW)
    assert flatter["put_skew_25d"].value < put_heavy["put_skew_25d"].value
    assert "MODEL_COMPUTED" in put_heavy["put_skew_25d"].inputs["greeks_basis"]


def test_realized_vol_iv_rv_and_iv_rank() -> None:
    assert vol.realized_vol([100.0] * 30, 20) == 0.0
    assert vol.realized_vol([100.0] * 10, 20) is None
    rv = vol.realized_vol(closes(400, vol=0.25), 252)
    assert rv == pytest.approx(0.25, rel=0.2)
    m = vol.iv_rv(0.5, closes(60, vol=0.25))
    assert m.value is not None and m.value > 1.3
    _, tie = vol.iv_rank_percentile(0.3, [0.3] * 40 + [0.2] * 40 + [0.4] * 20)
    assert tie.value == pytest.approx(0.4)  # strictly below only (ties are not "below")
    rank, pct = vol.iv_rank_percentile(0.3, [0.2 + i * 0.001 for i in range(100)])
    assert rank.value == pytest.approx((0.3 - 0.2) / 0.099) and pct.value == pytest.approx(1.0)
    r2, _ = vol.iv_rank_percentile(0.3, [0.2] * 10)
    assert r2.value is None and "INSUFFICIENT_IV_HISTORY" in r2.flags


# ---- positioning / flow ------------------------------------------------------------------------


def test_put_call_ratios_walls_and_implied_move() -> None:
    snap = chain(call_oi=500, put_oi=1500)
    pcr = positioning.put_call_ratios(snap)
    assert pcr["put_call_oi_ratio"].value == pytest.approx(3.0, rel=0.01)
    w = positioning.walls(snap, NOW)
    assert w["call_wall"].value == pytest.approx(100.0) and w["put_wall"].value == pytest.approx(
        100.0
    )
    im = positioning.implied_move(snap, NOW)
    assert im.value is not None and 0.05 < im.value < 0.15  # ~ 0.8 * 0.30 * sqrt(30/365)


def test_gamma_exposure_sign_and_flip_are_proxies() -> None:
    calls = chain(call_oi=3000, put_oi=100)
    g = positioning.gamma_exposure(calls, NOW, R)
    assert g.value is not None and g.value > 0 and "POSITIONING_PROXY" in g.flags
    puts = chain(call_oi=100, put_oi=3000)
    assert positioning.gamma_exposure(puts, NOW, R).value < 0
    flip = positioning.gamma_flip(chain(call_oi=1000, put_oi=1000), NOW, R)
    assert "POSITIONING_PROXY" in flip.flags


def test_earnings_move_and_event_premium() -> None:
    snap = chain(iv_for_days={9: 0.30, 30: 0.55, 58: 0.40, 93: 0.36})
    e = (NOW + timedelta(days=20)).date()
    out = positioning.earnings_move(snap, NOW, e)
    assert out["earnings_implied_move"].value is not None
    assert out["event_premium"].value is not None and out["event_premium"].value > 0
    none = positioning.earnings_move(snap, NOW, None)
    assert none["event_premium"].value is None and "NO_EARNINGS_DATE" in none["event_premium"].flags


def trade(
    side: str | None,
    call: bool,
    price: float = 2.0,
    size: float = 10,
    bid: float | None = None,
    ask: float | None = None,
) -> OptionTrade:
    return OptionTrade(
        "X", "CALL" if call else "PUT", 100.0, date(2027, 1, 15), price, size, NOW, side, bid, ask
    )


def test_flow_signs_known_sides_and_never_guesses_unknown_ones() -> None:
    f = positioning.flow(
        [
            trade("BUY", True),
            trade("SELL", False),
            trade("SELL", False),
            trade("BUY", False),
            trade(None, True, bid=1.9, ask=2.1),  # inside the spread
            trade(None, True, price=2.1, bid=1.9, ask=2.1),
        ]
    )  # at the ask -> BUY
    assert f["classified"] == 5 and f["unclassified"] == 1
    # +2000 (buy call) +2000 +2000 (sell puts) -2000 (buy put) +2100 (buy call at ask)
    assert f["signed_premium_flow"] == pytest.approx(6100.0)
    assert f["net_put_premium"] == pytest.approx(-2000.0)
    assert "FLOW_DIRECTION_UNCERTAIN" in f["flags"]  # type: ignore[operator]
    assert positioning.flow([])["flags"] == ["NO_TRADES"]


def test_unusual_activity_flags_direction_uncertain() -> None:
    snap = chain(volume_scale=20)
    rows = positioning.unusual_activity(snap, ratio=3.0, min_volume=100)
    assert rows and all("FLOW_DIRECTION_UNCERTAIN" in r["flags"] for r in rows)  # type: ignore[operator]


# ---- sentiment ---------------------------------------------------------------------------------


def test_no_chain_is_not_available_and_scores_are_never_invented() -> None:
    r = sentiment.analyse(
        None, underlying="COMP", instrument_id=16, asset_type="INDEX", now=NOW, r=R
    )
    assert r.status == "NOT_AVAILABLE" and r.components == {}
    empty = ChainSnapshot("X", "yahoo_market", NOW, 100.0, "q", ())
    assert (
        sentiment.analyse(
            empty, underlying="X", instrument_id=1, asset_type="STOCK", now=NOW, r=R
        ).status
        == "NOT_AVAILABLE"
    )


def test_components_follow_the_data_and_missing_inputs_lower_confidence() -> None:
    heavy_puts = sentiment.analyse(
        chain(put_skew=1.2, call_oi=300, put_oi=3000),
        underlying="SPY",
        instrument_id=21,
        asset_type="ETF",
        now=NOW,
        r=R,
        closes=closes(300),
    )
    light_puts = sentiment.analyse(
        chain(put_skew=0.0, call_oi=3000, put_oi=300),
        underlying="NVDA",
        instrument_id=2,
        asset_type="STOCK",
        now=NOW,
        r=R,
        closes=closes(300),
    )
    hp, lp = heavy_puts.components, light_puts.components
    assert hp["downside_protection_demand"]["score"] > lp["downside_protection_demand"]["score"]
    assert lp["call_crowding"]["score"] > hp["call_crowding"]["score"]
    assert hp["gamma_fragility"]["score"] > lp["gamma_fragility"]["score"]
    assert "POSITIONING_PROXY" in hp["gamma_fragility"]["flags"]
    # no IV history and no earnings date -> those inputs are missing, not zero
    assert hp["volatility_pricing"]["inputs_present"] == 1
    assert hp["event_premium"]["score"] is None
    assert heavy_puts.status == "PARTIAL_DATA"
    assert "FLOW_DIRECTION_UNCERTAIN" not in heavy_puts.flags and "NO_TRADES" in heavy_puts.flags
