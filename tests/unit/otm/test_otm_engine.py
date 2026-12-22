"""otm-scan-v1 engine on HAND-MADE contracts: every expected number is worked out by hand in the
test (spot 100 unless stated). No network, no database, no orders."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from pqp.options_edge.otm import (
    DEFAULT_CONFIG,
    HistoryPoint,
    OtmFilter,
    adjusted_root,
    classify,
    delta_class,
    dte,
    dte_bucket,
    keep,
    moneyness,
    order,
    otm_pct,
    price_state,
    scan,
    timestamp_flags,
)
from pqp.options_intel.contracts import Basis, OptionContract, validate

NOW = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)  # 10:00 New York, session 2026-12-22
SPOT = 100.0


def opt(strike: float, kind: str = "CALL", days: int = 30, *, delta: float | None = 0.3,
        iv: float | None = 0.4, bid: float | None = 1.0, ask: float | None = 1.1,
        last: float | None = 1.05, volume: float | None = 100.0, oi: float | None = 1000.0,
        code: str | None = None, provider: str = "cboe") -> OptionContract:  # fmt: skip
    exp = date(2026, 12, 22) + timedelta(days=days)
    right = "C" if kind == "CALL" else "P"
    code = code or f"TEST{exp:%y%m%d}{right}{int(strike * 1000):08d}"
    c = OptionContract(
        underlying_symbol="TEST", contract_symbol=code, expiration_date=exp, strike=strike,
        option_type=kind, provider=provider, source_timestamp=NOW - timedelta(minutes=15),
        ingestion_timestamp=NOW, bid=bid, ask=ask, last=last, volume=volume, open_interest=oi,
        implied_volatility=iv, delta=delta, gamma=0.01 if delta is not None else None,
        greeks_basis=Basis.VENDOR if delta is not None else Basis.NOT_PROVIDED,
        trade_timestamp=NOW - timedelta(hours=1),
    )  # fmt: skip
    return validate(c, NOW)


def row(c: OptionContract, **kw: object):  # type: ignore[no-untyped-def]
    r = classify(c, SPOT, NOW, **kw)  # type: ignore[arg-type]
    assert r is not None
    return r


# 1 / 2: price state, OTM %, moneyness for calls and puts --------------------------------------


@pytest.mark.parametrize(
    ("kind", "strike", "state", "pct", "money"),
    [
        ("CALL", 90.0, "ITM", 0.0, 100 / 90),  # call below spot: in the money, OTM% 0
        ("CALL", 100.5, "ATM", 0.5, 100 / 100.5),  # within the 1 % band
        ("CALL", 120.0, "OTM", 20.0, 100 / 120),  # (120 - 100) / 100 = 20 %
        ("PUT", 110.0, "ITM", 0.0, 110 / 100),
        ("PUT", 99.5, "ATM", 0.5, 99.5 / 100),
        ("PUT", 80.0, "OTM", 20.0, 80 / 100),  # (100 - 80) / 100 = 20 %
    ],
)
def test_price_state_otm_pct_and_moneyness(kind: str, strike: float, state: str, pct: float,
                                           money: float) -> None:  # fmt: skip
    call = kind == "CALL"
    assert price_state(call, strike, SPOT, 0.01) == state
    assert otm_pct(call, strike, SPOT) == pytest.approx(pct)
    assert moneyness(call, strike, SPOT) == pytest.approx(money)


def test_an_itm_contract_is_never_classified_otm_even_with_an_otm_delta() -> None:
    r = row(opt(90.0, "CALL", delta=0.15))  # ITM by price, vendor delta says deep OTM
    assert r.price_state == "ITM" and r.otm_pct == 0.0
    assert r.classification == "ITM" and r.delta_class == "DEEP_OTM"
    assert "DELTA_DISAGREES_WITH_PRICE_STATE" in r.flags
    assert r.classification_confidence == "LOW"


# 3 / 4: delta classes ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("delta", "state", "dc", "final"),
    [
        (0.50, "ATM", "NEAR_ATM", "NEAR_ATM"),
        (0.30, "OTM", "OTM", "OTM"),
        (0.15, "OTM", "DEEP_OTM", "DEEP_OTM"),
        (-0.15, "OTM", "DEEP_OTM", "DEEP_OTM"),  # put delta: absolute value
        (0.07, "OTM", "VERY_DEEP_OTM", "VERY_DEEP_OTM"),
        (0.03, "OTM", "EXTREME_OTM", "EXTREME_OTM"),
        (0.85, "ITM", "DEEP_ITM", "DEEP_ITM"),  # 1 - 0.85 = 0.15
        (-0.97, "ITM", "EXTREME_ITM", "EXTREME_ITM"),  # 1 - 0.97 = 0.03
        (0.70, "ITM", "ITM", "ITM"),  # 1 - 0.70 = 0.30
    ],
)
def test_delta_bands(delta: float, state: str, dc: str, final: str) -> None:
    got_dc, got_final, flags = delta_class(delta, state)
    assert (got_dc, got_final, flags) == (dc, final, [])


def test_deep_and_extreme_otm_rows() -> None:
    deep = row(opt(130.0, "CALL", delta=0.12, iv=None))  # no IV: vendor delta still used
    assert deep.classification == "DEEP_OTM" and deep.otm_pct == pytest.approx(30.0)
    extreme = row(opt(60.0, "PUT", delta=-0.02, iv=None))
    assert extreme.classification == "EXTREME_OTM" and extreme.otm_pct == pytest.approx(40.0)


# 5 / 6: missing delta, missing IV -------------------------------------------------------------


def test_missing_delta_and_iv_is_unclassified_not_guessed_from_the_strike() -> None:
    r = row(opt(150.0, "CALL", delta=None, iv=None))
    assert r.delta is None and r.delta_class == "DELTA_UNAVAILABLE"
    assert r.classification == "UNCLASSIFIED"
    assert {"DELTA_UNAVAILABLE", "IV_UNAVAILABLE"} <= set(r.flags)
    assert r.price_state == "OTM" and r.otm_pct == pytest.approx(50.0)  # price facts still shown


def test_missing_vendor_delta_with_an_iv_uses_black_scholes_labelled_model_computed() -> None:
    r = row(opt(110.0, "CALL", delta=None, iv=0.40))
    assert r.delta is not None and 0.0 < r.delta < 0.5
    assert r.greeks_basis == "MODEL_COMPUTED" and "DELTA_MODEL_COMPUTED" in r.flags
    assert r.classification_confidence == "MEDIUM"


def test_vendor_delta_far_from_the_model_delta_at_our_spot_is_flagged() -> None:
    r = row(opt(110.0, "CALL", delta=0.60, iv=0.40))  # BS delta at spot 100 is about 0.25
    assert r.model_delta is not None and abs(r.model_delta - 0.60) > 0.10
    assert "VENDOR_DELTA_INCONSISTENT_WITH_SPOT" in r.flags
    assert r.delta == 0.60  # the vendor's real delta is kept, not overwritten


# 7 / 8: zero OI, zero volume ------------------------------------------------------------------


def test_zero_open_interest_and_zero_volume() -> None:
    r = row(opt(120.0, delta=0.1, volume=0.0, oi=0.0))
    assert {"ZERO_OPEN_INTEREST", "NO_VOLUME_TODAY"} <= set(r.flags)
    assert r.volume_oi is None and r.day_premium == 0.0
    assert r.risk["liquidity_risk"] == "HIGH"  # low OI and low volume


# 9: crossed quote -----------------------------------------------------------------------------


def test_bid_above_ask_is_invalid_has_no_mid_and_raises_no_signal() -> None:
    r = row(opt(130.0, delta=0.05, bid=2.0, ask=1.0, last=1.5, volume=5000.0, oi=100.0))
    assert r.quality == "INVALID" and r.mid is None and "CROSSED_QUOTE" in r.flags
    scan([r])
    assert r.signals == []


# 10 / 11: expired, 0 DTE ----------------------------------------------------------------------


def test_expired_contract_is_excluded_and_0dte_is_flagged() -> None:
    assert classify(opt(110.0, days=-1), SPOT, NOW) is None
    r = row(opt(110.0, days=0, delta=0.2))
    assert r.dte == 0 and r.dte_bucket == "0-7"
    assert {"ZERO_DTE", "DELTA_UNSTABLE_NEAR_EXPIRY"} <= set(r.flags)
    assert r.classification_confidence == "LOW"


def test_dte_uses_new_york_dates() -> None:
    late = datetime(2026, 12, 23, 3, 0, tzinfo=UTC)  # 22:00 on the 22nd in New York
    assert dte(date(2026, 12, 23), late) == 1
    assert [dte_bucket(d) for d in (0, 7, 8, 30, 31, 60, 61, 90, 91)] == [
        "0-7", "0-7", "8-30", "8-30", "31-60", "31-60", "61-90", "61-90", "90+"]  # fmt: skip


# 12: non-standard multiplier ------------------------------------------------------------------


def test_premium_breakeven_and_a_non_standard_multiplier() -> None:
    c = opt(110.0, "CALL", delta=0.2, bid=2.0, ask=2.2, last=2.1, volume=300.0)
    std = row(c)
    assert std.unit_price == pytest.approx(2.1)  # mid of 2.0 / 2.2
    assert std.day_premium == pytest.approx(300 * 2.1 * 100)  # volume x last x 100
    assert std.risk["max_loss_per_contract"] == pytest.approx(210.0)
    assert std.risk["breakeven"] == pytest.approx(112.1)  # strike + premium
    assert std.risk["breakeven_distance_pct"] == pytest.approx(12.1)
    assert std.risk["spread_pct"] == pytest.approx(0.2 / 2.1 * 100, abs=1e-4)
    odd = row(c, multiplier=10.0)
    assert odd.day_premium == pytest.approx(300 * 2.1 * 10)
    assert odd.risk["max_loss_per_contract"] == pytest.approx(21.0)
    assert "NON_STANDARD_MULTIPLIER" in odd.flags
    put = row(opt(90.0, "PUT", delta=-0.2, bid=1.0, ask=1.2))
    assert put.risk["breakeven"] == pytest.approx(88.9)  # strike - premium
    assert put.risk["move_to_itm_pct"] == pytest.approx(-10.0)


def test_adjusted_root_is_flagged_when_no_multiplier_is_known() -> None:
    assert adjusted_root("B1VDA261224C00105000", "NVDA")
    assert not adjusted_root("NVDA261224C00105000", "NVDA")
    r = row(opt(110.0, code="NVDA1261224C00110000"))
    assert "ADJUSTED_CONTRACT_MULTIPLIER_UNVERIFIED" in r.flags


# 13: multi-leg direction ----------------------------------------------------------------------


def test_matching_volumes_on_related_strikes_are_a_possible_multi_leg_direction_unknown() -> None:
    a = row(opt(110.0, "CALL", delta=0.25, volume=1000.0))
    b = row(opt(115.0, "CALL", delta=0.15, volume=1005.0))  # same expiry, 0.5 % apart
    far = row(opt(200.0, "CALL", delta=0.01, volume=1002.0))  # 90 % away: not a structure
    scan([a, b, far], aggressor={a.contract: "BUY", far.contract: "BUY"})
    assert "POSSIBLE_MULTI_LEG" in a.tags and b.contract in a.multi_leg_partners
    assert "POSSIBLE_MULTI_LEG" not in far.tags
    assert a.direction == "UNKNOWN" and "MULTI_LEG_DIRECTION_UNCONFIRMED" in a.flags
    assert far.direction == "BUY"  # a real aggressor side on a single leg is kept
    assert b.direction == "UNKNOWN"  # no aggressor data: never inferred from call / put


# 14: timestamps from different sources --------------------------------------------------------


def test_spot_and_option_data_from_different_times() -> None:
    spot_at = datetime(2026, 12, 22, 15, 4, tzinfo=UTC)
    yesterday = datetime(2026, 12, 21, 20, 59, tzinfo=UTC)
    assert timestamp_flags(spot_at, yesterday) == [
        "SOURCE_TIMESTAMP_MISMATCH", "OPTION_DATA_FROM_EARLIER_SESSION"]  # fmt: skip
    assert timestamp_flags(spot_at, spot_at + timedelta(hours=1)) == ["SOURCE_TIMESTAMP_MISMATCH"]
    assert timestamp_flags(spot_at, spot_at - timedelta(minutes=5)) == []
    assert timestamp_flags(None, spot_at) == ["SPOT_TIME_UNKNOWN"]


# scanner rules ---------------------------------------------------------------------------------


def test_low_delta_large_trades_and_volume_surge() -> None:
    call = row(opt(130.0, "CALL", delta=0.05, last=0.5, volume=5000.0, oi=1000.0))
    put = row(opt(70.0, "PUT", delta=-0.04, last=0.4, volume=5000.0, oi=10000.0))
    small = row(opt(130.0, "CALL", 60, delta=0.05, last=0.5, volume=100.0, oi=1000.0))
    out = scan([call, put, small])
    assert call.day_premium == pytest.approx(250_000.0)  # 5000 x 0.5 x 100
    assert {"LOW_DELTA_LARGE_CALL", "OTM_VOLUME_SURGE"} <= set(call.signals)
    assert call.activity == "LARGE"
    assert put.signals == ["LOW_DELTA_LARGE_PUT"]  # vol / OI 0.5: no surge
    assert small.signals == [] and small.activity == "NORMAL"
    assert out["history_rules"] == "NOT_EVALUATED_NO_HISTORY"
    assert {"VOLUME_ABOVE_HISTORY", "OI_CHANGE", "IV_JUMP"} <= set(small.not_evaluated)


def test_history_rules_use_only_the_given_earlier_sessions() -> None:
    r = row(opt(120.0, delta=0.15, iv=0.60, volume=3000.0, oi=4000.0))
    hist = [{r.contract: HistoryPoint(date(2026, 12, 21 - i), 500.0, 2000.0, 0.40)}
            for i in range(3)]  # fmt: skip
    scan([r], hist)
    # 3000 >= 3 x mean 500; OI +2000 >= 500 and >= 50 % of 2000; IV 0.60 - 0.40 >= 0.10
    assert {"VOLUME_ABOVE_HISTORY", "OI_CHANGE", "IV_JUMP"} <= set(r.signals)
    assert r.not_evaluated == []


def test_strike_cluster_consecutive_strikes_and_price_volume_spike() -> None:
    rows = [row(opt(k, delta=0.15, volume=1000.0 + k, oi=100.0)) for k in (110.0, 115.0, 120.0)]
    spike = row(opt(140.0, "CALL", 60, delta=0.08, bid=0.9, ask=1.1, volume=400.0, oi=300.0),
                prev_close=0.5)  # fmt: skip
    out = scan([*rows, spike])
    kinds = {c["kind"] for c in out["clusters"]}
    assert kinds == {"STRIKE_CLUSTER", "CONSECUTIVE_STRIKES"}
    assert all("STRIKE_CLUSTER" in r.signals for r in rows)
    assert "PRICE_AND_VOLUME_SPIKE" in spike.signals  # 1.0 >= 1.5 x 0.5, vol / OI 1.33


def test_filters_and_sorting() -> None:
    a = row(opt(130.0, "CALL", 20, delta=0.12, iv=0.5, last=1.0, volume=2000.0, oi=1000.0))
    b = row(opt(80.0, "PUT", 45, delta=-0.04, iv=0.7, last=0.2, volume=100.0, oi=1000.0))
    c = row(opt(101.0, "CALL", 10, delta=0.5, iv=0.3, last=3.0, volume=500.0, oi=1000.0))
    rows = [a, b, c]
    assert [r.contract for r in rows if keep(r, OtmFilter(option_type="PUT"))] == [b.contract]
    assert [r for r in rows if keep(r, OtmFilter(classes=("DEEP_OTM",)))] == [a]
    assert [r for r in rows if keep(r, OtmFilter(delta_max=0.1))] == [b]
    assert [r for r in rows if keep(r, OtmFilter(dte_min=15, dte_max=30))] == [a]
    assert [r for r in rows if keep(r, OtmFilter(iv_min=0.6))] == [b]
    assert [r for r in rows if keep(r, OtmFilter(min_premium=100_000))] == [a, c]
    assert [r for r in rows if keep(r, OtmFilter(min_vol_oi=1.0))] == [a]
    assert order(rows, "premium")[0] is a  # 200 000 > 150 000 > 2 000
    assert order(rows, "delta")[0] is c and order(rows, "otm")[0] is a
    assert order(rows, "volume", descending=False)[0] is b


def test_every_row_says_delta_is_not_a_probability_and_direction_defaults_unknown() -> None:
    r = row(opt(120.0, delta=0.2))
    scan([r])
    assert "DELTA_IS_NOT_PROBABILITY" in r.flags and r.direction == "UNKNOWN"
    assert r.single_trade_premium is None and "TRADE_LEVEL_DATA_UNAVAILABLE" in r.flags
    assert DEFAULT_CONFIG.large_premium == 100_000.0
