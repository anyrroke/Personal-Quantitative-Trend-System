"""options_edge (edge-v1) on SYNTHETIC Black-Scholes chains (tests/unit/options_intel/helpers):
every expected value is derived independently of the code under test."""

from __future__ import annotations

import ast
import json
import math
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from pqp.options_edge import deep_otm, sell_put
from pqp.options_edge.common import prob_above, years_to
from pqp.options_edge.iv_rich import rich_iv, smile_points
from pqp.options_edge.report import analyze
from pqp.options_intel import bs
from pqp.options_intel.contracts import ChainSnapshot, OptionContract
from tests.unit.options_intel.helpers import NOW, R, chain, closes

PKG = Path(__file__).resolve().parents[3] / "src" / "pqp" / "options_edge"


def test_depends_only_on_stdlib_core_and_options_intel() -> None:
    allowed = ("pqp.core", "pqp.options_intel", "pqp.options_edge")
    for f in PKG.glob("*.py"):
        for node in ast.walk(ast.parse(f.read_text())):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods = [node.module]
            for m in mods:
                if m.startswith("pqp"):
                    assert m.startswith(allowed), f"{f.name} imports {m}"
                else:
                    assert m.split(".")[0] in {
                        "__future__",
                        "math",
                        "re",
                        "statistics",
                        "collections",
                        "dataclasses",
                        "datetime",
                        "typing",
                        "itertools",  # otm-scan-v1
                        "zoneinfo",  # otm-scan-v1: New York session dates
                    }, m


def _with(snap: ChainSnapshot, symbol: str, **kw: object) -> ChainSnapshot:
    cs = tuple(replace(c, **kw) if c.contract_symbol == symbol else c for c in snap.contracts)
    return replace(snap, contracts=cs)


def _pick(snap: ChainSnapshot, call: bool, strike: float, days: int) -> OptionContract:
    e = (NOW + timedelta(days=days)).date()
    return next(
        c
        for c in snap.contracts
        if c.is_call == call and c.expiration_date == e and abs(c.strike - strike) < 1e-6
    )


# ---- rich IV ------------------------------------------------------------------------------


def test_smooth_smile_flags_nothing_and_wings_are_not_extrapolated() -> None:
    snap = chain()
    rows = rich_iv(snap, NOW, iv30=0.30, rv20=0.30)
    assert rows and not [r for r in rows if "IV_RICH" in r.flags]
    pts = smile_points(snap)
    e = (NOW + timedelta(days=30)).date()
    puts = sorted(
        (p for p in pts if p.contract.expiration_date == e and not p.contract.is_call),
        key=lambda p: p.contract.strike,
    )
    assert puts[0].fair_iv is None and puts[-1].fair_iv is None
    # interior: smile is smooth, residual tiny
    assert all(abs(p.residual or 0) < 0.01 for p in puts[1:-1])


def test_one_bumped_contract_is_flagged_rich_and_ranked_first() -> None:
    snap = chain()
    c = _pick(snap, call=False, strike=96.0, days=30)
    bumped = (c.implied_volatility or 0) + 0.10
    snap = _with(snap, c.contract_symbol, implied_volatility=bumped)
    rows = rich_iv(snap, NOW, iv30=0.30, rv20=0.30)
    assert rows[0].contract == c.contract_symbol
    assert "IV_RICH" in rows[0].flags
    assert rows[0].residual == pytest.approx(0.10, abs=0.01)
    assert rows[0].iv_over_iv30 == pytest.approx(bumped / 0.30)


def test_in_the_money_contract_is_never_flagged_rich() -> None:
    snap = chain()
    c = _pick(snap, call=False, strike=104.0, days=30)  # put above spot 100 = ITM
    snap = _with(snap, c.contract_symbol, implied_volatility=(c.implied_volatility or 0) + 0.15)
    row = next(r for r in rich_iv(snap, NOW, 0.30, 0.30) if r.contract == c.contract_symbol)
    assert "IN_THE_MONEY" in row.flags and "IV_RICH" not in row.flags
    assert row.smile_z is not None and row.smile_z > 2  # the anomaly is still shown


def test_illiquid_contract_is_never_flagged() -> None:
    snap = chain()
    c = _pick(snap, call=False, strike=96.0, days=30)
    snap = _with(
        snap,
        c.contract_symbol,
        implied_volatility=(c.implied_volatility or 0) + 0.10,
        open_interest=5.0,
    )
    row = next(r for r in rich_iv(snap, NOW, 0.30, 0.30) if r.contract == c.contract_symbol)
    assert not row.liquid and "IV_RICH" not in row.flags and "LOW_OPEN_INTEREST" in row.flags


def test_rich_vs_realised_and_earnings_flags() -> None:
    snap = chain(base_iv=0.45)
    e = (NOW + timedelta(days=20)).date()
    rows = rich_iv(snap, NOW, iv30=0.45, rv20=0.20, earnings=e)
    otm = [r for r in rows if r.liquid and "IN_THE_MONEY" not in r.flags]
    assert otm and all("IV_RICH_VS_RV" in r.flags for r in otm)
    assert not [r for r in rows if "IN_THE_MONEY" in r.flags and "IV_RICH_VS_RV" in r.flags]
    assert all(("EARNINGS_IN_WINDOW" in r.flags) == (r.expiry >= e) for r in rows)


# ---- sell put -----------------------------------------------------------------------------


def test_prob_above_equals_the_black_scholes_digital() -> None:
    # independent: risk-neutral P(S_T > K) = -e^{rT} dC/dK (finite difference of BS prices)
    s, k, t, sig = 100.0, 95.0, 0.1, 0.3
    h = 1e-3
    dig = -(bs.price(True, s, k + h, t, R, 0, sig) - bs.price(True, s, k - h, t, R, 0, sig)) / (
        2 * h
    )
    assert prob_above(s, k, t, sig, R) == pytest.approx(math.exp(R * t) * dig, abs=1e-6)


def test_iv_above_realised_gives_higher_win_rate_and_positive_ev() -> None:
    snap = chain(base_iv=0.30)
    c = _pick(snap, call=False, strike=96.0, days=30)
    row = sell_put.judge(c, NOW, 100.0, R, 0.0, vol_forecast=0.15)
    assert row.verdict == "WIN_RATE_HIGHER"
    assert row.p_rv is not None and row.p_iv is not None and row.p_rv > row.p_iv
    assert row.ev_per_contract is not None and row.ev_per_contract > 0
    # EV independently: premium - BS put at 15 % vol, x100
    t = years_to(c.expiration_date, NOW)
    exp = ((c.mid or 0) - bs.price(False, 100.0, c.strike, t, R, 0.0, 0.15)) * 100
    assert row.ev_per_contract == pytest.approx(exp)


def test_realised_above_implied_gives_lower_win_rate() -> None:
    c = _pick(chain(base_iv=0.30), call=False, strike=96.0, days=30)
    row = sell_put.judge(c, NOW, 100.0, R, 0.0, vol_forecast=0.60)
    assert row.verdict == "WIN_RATE_LOWER" and (row.edge or 0) < -0.03


def test_earnings_without_typical_move_is_no_call_and_with_move_lowers_p_rv() -> None:
    c = _pick(chain(), call=False, strike=96.0, days=30)
    e = (NOW + timedelta(days=10)).date()
    blind = sell_put.judge(c, NOW, 100.0, R, 0.0, 0.20, earnings=e)
    assert blind.verdict == "NO_CALL" and "EARNINGS_MOVE_UNKNOWN" in blind.reasons
    plain = sell_put.judge(c, NOW, 100.0, R, 0.0, 0.20)
    jump = sell_put.judge(c, NOW, 100.0, R, 0.0, 0.20, earnings=e, earnings_move=0.06)
    assert jump.p_rv is not None and plain.p_rv is not None and jump.p_rv < plain.p_rv


def test_outside_days_window_and_missing_rv_are_no_call() -> None:
    snap = chain()
    near = _pick(snap, call=False, strike=96.0, days=9)
    far = _pick(snap, call=False, strike=96.0, days=93)
    assert "OUTSIDE_7_60_DAYS" not in sell_put.judge(near, NOW, 100.0, R, 0, 0.2).reasons
    assert sell_put.judge(far, NOW, 100.0, R, 0, 0.2).verdict == "NO_CALL"
    assert "NO_REALISED_VOL" in sell_put.judge(near, NOW, 100.0, R, 0, None).reasons


def test_scan_only_puts_at_or_below_spot_best_edge_first() -> None:
    rows = sell_put.scan(chain(), NOW, R, 0.0, rv20=0.15, rv60=0.17)
    assert rows and all(70 <= r.strike <= 100 for r in rows)
    edges = [r.edge for r in rows if r.edge is not None]
    assert edges == sorted(edges, reverse=True)


# ---- deep OTM calls -----------------------------------------------------------------------


def test_deep_otm_calls_selection_and_speculation_flag() -> None:
    snap = chain()
    rows = deep_otm.scan(snap, NOW, R)
    assert rows and all(r.strike > 100 for r in rows)
    assert all((r.delta or 0) <= 0.10 or "SELECTED_BY_SIGMA_DISTANCE" in r.flags for r in rows)
    assert all("FLOW_DIRECTION_UNCERTAIN" in r.flags for r in rows)
    assert not [r for r in rows if "DEEP_OTM_CALL_SPECULATION" in r.flags]
    c = _pick(snap, call=True, strike=124.0, days=30)
    hot = _with(snap, c.contract_symbol, volume=20_000.0, open_interest=100.0, bid=0.30, ask=0.34)
    top = deep_otm.scan(hot, NOW, R)[0]
    assert top.contract == c.contract_symbol and "DEEP_OTM_CALL_SPECULATION" in top.flags
    assert top.premium_traded == pytest.approx(20_000 * 0.32 * 100)


def test_near_the_money_call_is_not_deep_otm() -> None:
    rows = deep_otm.scan(chain(), NOW, R)
    assert not [r for r in rows if r.strike <= 104 and r.days > 20]


# ---- report -------------------------------------------------------------------------------


def test_report_is_json_ready_and_history_gate() -> None:
    snap = chain(base_iv=0.30)
    px = closes(vol=0.15)
    rep = analyze(snap, NOW, R, px)
    json.dumps(rep)
    s = rep["summary"]
    assert s["iv30"] == pytest.approx(0.30, abs=0.01)
    assert s["iv_history_status"] == "INSUFFICIENT_IV_HISTORY"
    assert rep["flags"] == ["UNVERIFIED_SIGNAL", "NO_ADVICE"]
    full = analyze(snap, NOW, R, px, iv30_history=[0.2 + i / 100 for i in range(25)])
    assert full["summary"]["iv_history_status"] == "OK"
    assert full["summary"]["iv30_percentile"] == pytest.approx(10 / 25)


def test_iv_without_a_quote_is_dropped() -> None:
    from dataclasses import replace as dc_replace

    from pqp.options_edge.quotes import has_quote, scrub
    from tests.unit.options_intel.helpers import chain

    snap = chain()
    quoted = [c for c in snap.contracts if has_quote(c) and c.implied_volatility]
    assert quoted
    a, b = quoted[0], quoted[1]
    dead = dc_replace(a, bid=0.0, ask=0.0, implied_volatility=0.0625)
    tiny = dc_replace(b, implied_volatility=0.00001)
    others = tuple(c for c in snap.contracts if c not in (a, b))
    _, base = scrub(snap)  # the synthetic chain has some unquoted far strikes of its own
    out, note = scrub(dc_replace(snap, contracts=(dead, tiny, *others)))
    by = {c.contract_symbol: c for c in out.contracts}
    assert by[a.contract_symbol].implied_volatility is None
    assert by[a.contract_symbol].delta is None
    assert "IV_DROPPED_NO_QUOTE" in by[a.contract_symbol].quality_flags
    assert by[b.contract_symbol].implied_volatility is None
    assert note["iv_dropped_no_quote"] == int(str(base["iv_dropped_no_quote"])) + 1
    assert note["iv_dropped_below_1pct"] == int(str(base["iv_dropped_below_1pct"])) + 1
    assert "QUOTES_MISSING_MOST_CHAIN" not in out.flags
    all_dead = tuple(dc_replace(c, bid=0.0, ask=0.0) for c in snap.contracts)
    stale, note2 = scrub(dc_replace(snap, contracts=all_dead))
    assert "QUOTES_MISSING_MOST_CHAIN" in stale.flags and note2["chain_quotes_missing"] is True
