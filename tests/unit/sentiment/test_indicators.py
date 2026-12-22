"""fear-greed-v1 and the VIX snapshot. Hand-made TEST DATA with known answers; no network."""

from __future__ import annotations

import ast
import math
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from pqp.sentiment import indicators as si


def days(n: int, end: date = date(2026, 12, 18)) -> list[date]:
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


D = days(400)


def series(values: list[float], ds: list[date] = D) -> list[tuple[date, float]]:
    return list(zip(ds[-len(values) :], values, strict=True))


def ramp(n: int, start: float, step: float) -> list[float]:
    return [start + i * step for i in range(n)]


def shape(base: float, amp: float, shift: float, n: int = 400, tail: int = 30) -> list[float]:
    """Oscillates around `base` (no trend), then moves by `shift` over the last `tail` days."""
    return [base + amp * math.sin(0.7 * i) + shift * max(0, i - (n - tail - 1)) / tail
            for i in range(n)]  # fmt: skip


def mood(sign: float) -> dict[str, list[tuple[date, float]]]:
    """sign=+1: the last month turns greedy on every component; sign=-1: fearful."""
    return {
        "gspc": series(shape(5000, 50, 600 * sign)),
        "vix": series(shape(20, 2, -8 * sign)),
        "equity_pc": series(shape(0.7, 0.05, -0.25 * sign)),
        "hy_oas": series(shape(4.0, 0.2, -1.5 * sign)),
        "ig_oas": series([1.0] * 400),
        "spy": series(shape(100, 1, 15 * sign)),
        "ief": series(shape(100, 1, 0)),
        "rsp": series(shape(100, 1, 25 * sign)),
    }


def calm_inputs() -> dict[str, list[tuple[date, float]]]:
    return mood(1.0)


# ---- building blocks ------------------------------------------------------------------------


def test_percentile_rank_counts_ties_half() -> None:
    assert si.percentile_rank([1, 2, 3, 4], 3) == pytest.approx(62.5)
    assert si.percentile_rank([5, 5, 5, 5], 5) == pytest.approx(50.0)
    assert si.percentile_rank([1, 2, 3], 10) == 100.0


def test_ratio_to_sma_and_return_spread_by_hand() -> None:
    s = series([1, 2, 3, 4], D[:4])
    assert si.ratio_to_sma(s, 2)[-1][1] == pytest.approx(4 / 3.5 - 1)
    a = series([100, 110, 121], D[:3])
    b = series([100, 100, 100], D[:3])
    assert si.return_spread(a, b, 2)[-1][1] == pytest.approx(0.21)


def test_return_spread_aligns_dates_first() -> None:
    a = series([100, 105, 110, 120], D[:4])
    b = [(D[0], 100.0), (D[2], 100.0), (D[3], 110.0)]  # no value on D[1]
    out = si.return_spread(a, b, 1)
    assert [d for d, _ in out] == [D[2], D[3]]
    assert out[-1][1] == pytest.approx(120 / 110 - 1 - 0.10)


@pytest.mark.parametrize(("score", "code"), [(0, "EXTREME_FEAR"), (24.9, "EXTREME_FEAR"),
                                             (25, "FEAR"), (50, "NEUTRAL"), (55, "GREED"),
                                             (74.9, "GREED"), (75, "EXTREME_GREED"),
                                             (100, "EXTREME_GREED")])  # fmt: skip
def test_bands(score: float, code: str) -> None:
    assert si.band(score) == code


# ---- index ----------------------------------------------------------------------------------


def test_calm_market_reads_greed_and_directions_are_right() -> None:
    out = si.fear_greed(calm_inputs())
    assert out["status"] == "OK" and out["components_used"] == 6
    assert out["score"] > 75 and out["band"] == "EXTREME_GREED"
    by = {c["key"]: c for c in out["components"]}
    assert by["volatility"]["score"] > 75  # VIX falling: low fear
    assert by["put_call"]["score"] > 75
    assert by["breadth_proxy"]["proxy"] is True
    assert out["rule_version"] == "fear-greed-v1" and out["parameters"]["state"] == "UNVALIDATED"
    assert len(out["history"]) == si.HISTORY_DAYS


def test_panic_reads_fear() -> None:
    out = si.fear_greed(mood(-1.0))
    assert out["score"] < 25 and out["band"] == "EXTREME_FEAR"


def test_missing_inputs_are_reported_and_too_few_components_is_insufficient() -> None:
    inp = {k: v for k, v in calm_inputs().items() if k in ("gspc", "vix", "spy", "ief")}
    out = si.fear_greed(inp, loading=["equity_pc"])
    by = {c["key"]: c["status"] for c in out["components"]}
    assert by["put_call"] == "NO_DATA" and by["junk_bond"] == "NO_DATA"
    assert by["breadth_proxy"] == "NO_DATA"
    assert out["status"] == "INSUFFICIENT_DATA" and out["score"] is None
    assert out["loading"] == ["equity_pc"]


def test_short_history_is_not_scored() -> None:
    inp = calm_inputs()
    inp["equity_pc"] = inp["equity_pc"][-30:]
    by = {c["key"]: c for c in si.fear_greed(inp)["components"]}
    assert by["put_call"]["status"] == "INSUFFICIENT_DATA" and by["put_call"]["score"] is None


def test_stale_component_is_dropped() -> None:
    inp = calm_inputs()
    inp["hy_oas"] = inp["hy_oas"][:-20]  # four weeks old
    inp["ig_oas"] = inp["ig_oas"][:-20]
    out = si.fear_greed(inp)
    by = {c["key"]: c["status"] for c in out["components"]}
    assert by["junk_bond"] == "STALE" and out["components_used"] == 5


def test_history_uses_only_data_known_that_day() -> None:
    inp = calm_inputs()
    out_a = si.fear_greed(inp)
    inp["gspc"] = [*inp["gspc"][:-1], (D[-1], 1.0)]  # crash only on the last day
    out_b = si.fear_greed(inp)
    assert out_a["history"][:-1] == out_b["history"][:-1]
    assert out_b["history"][-1]["score"] < out_a["history"][-1]["score"]


def test_no_data_at_all() -> None:
    out = si.fear_greed({})
    assert out["status"] == "INSUFFICIENT_DATA" and out["history"] == []
    assert all(c["status"] == "NO_DATA" for c in out["components"])


# ---- VIX ------------------------------------------------------------------------------------


def vix_indices() -> dict[str, list[tuple[date, float]]]:
    return {"VIX": series(ramp(300, 25, -0.03)), "VIX3M": series(ramp(300, 26, -0.02)),
            "VIX9D": series(ramp(300, 24, -0.035)), "VVIX": series([90.0] * 300),
            "SKEW": series([140.0] * 300)}  # fmt: skip


def test_vix_snapshot_with_a_quote() -> None:
    idx = vix_indices()
    last = idx["VIX"][-1][1]
    out = si.vix_snapshot(idx, {"last": 16.2, "prev_close": last, "time": "x"})
    assert out["status"] == "OK" and out["value"] == 16.2 and out["value_source"] == "quote"
    assert out["level"] == "NORMAL"
    assert out["term_structure"]["vix_vix3m"]["state"] == "STEEP_CONTANGO"
    assert out["related"]["VVIX"]["close"] == 90.0
    assert out["flags"] == [] and len(out["history"]) == si.WINDOW


def test_vix_backwardation_and_source_disagreement() -> None:
    idx = vix_indices()
    idx["VIX3M"] = [(d, v * 0.5) for d, v in idx["VIX3M"]]
    out = si.vix_snapshot(idx, {"last": 40.0, "prev_close": 99.0})
    assert out["term_structure"]["vix_vix3m"]["state"] == "BACKWARDATION"
    assert out["level"] == "FEAR" and "VIX_SOURCE_DISAGREEMENT" in out["flags"]


def test_vix_without_quote_uses_official_close_and_says_so() -> None:
    out = si.vix_snapshot(vix_indices(), None)
    assert out["value_source"] == "official_close"
    assert "VIX_QUOTE_UNAVAILABLE_USING_OFFICIAL_CLOSE" in out["flags"]


def test_vix_nothing_available() -> None:
    assert si.vix_snapshot({}, None)["status"] == "NO_DATA"


# ---- architecture ---------------------------------------------------------------------------

PKG = Path(__file__).resolve().parents[3] / "src" / "pqp" / "sentiment"
FORBIDDEN = {"socket", "ssl", "http", "urllib", "subprocess", "shutil", "sqlite3", "tempfile",
             "os", "pathlib", "asyncio", "threading", "random", "io", "zipfile"}  # fmt: skip


def test_sentiment_package_is_pure() -> None:
    for path in PKG.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods = [node.module]
            else:
                continue
            for m in mods:
                top = m.split(".")[0]
                if top == "pqp":
                    assert m.startswith(("pqp.core", "pqp.sentiment")), (path.name, m)
                else:
                    assert top in sys.stdlib_module_names and top not in FORBIDDEN, (path, m)
