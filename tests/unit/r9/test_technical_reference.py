"""R9 audit D: every indicator against an INDEPENDENT textbook implementation (written here from
the definitions, not from pqp code), 4h buckets across the DST change, and multi-benchmark RS.
TEST DATA only (seeded random walk)."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime, timedelta

import pytest

from pqp.calendar import get_calendar
from pqp.factors.technical import compute, derive_4h
from pqp.factors.types import BarPoint

CAL = get_calendar("NYSE")


def walk(n: int = 300, seed: int = 7) -> list[BarPoint]:
    rnd = random.Random(seed)
    c, out = 100.0, []
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    for i in range(n):
        o = c
        c = max(1.0, c * (1 + rnd.gauss(0, 0.02)))
        h, lo = max(o, c) * (1 + rnd.random() * 0.01), min(o, c) * (1 - rnd.random() * 0.01)
        out.append(BarPoint(t0 + timedelta(days=i), o, h, lo, c, 1000 + rnd.random() * 500))
    return out


def ref_sma(x: list[float], n: int, i: int) -> float:
    return sum(x[i - n + 1 : i + 1]) / n


def ref_ema(x: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(x)
    k = 2 / (n + 1)
    e = sum(x[:n]) / n  # SMA seed (documented convention)
    out[n - 1] = e
    for i in range(n, len(x)):
        e = x[i] * k + e * (1 - k)
        out[i] = e
    return out


def ref_rsi(x: list[float], n: int = 14) -> float:
    gains = [max(x[i] - x[i - 1], 0) for i in range(1, len(x))]
    losses = [max(x[i - 1] - x[i], 0) for i in range(1, len(x))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for g, lo in zip(gains[n:], losses[n:], strict=True):
        ag, al = (ag * (n - 1) + g) / n, (al * (n - 1) + lo) / n
    return 100 - 100 / (1 + ag / al)


def ref_atr(b: list[BarPoint], n: int = 14) -> float:
    tr = [b[0].high - b[0].low] + [
        max(b[i].high - b[i].low, abs(b[i].high - b[i - 1].close), abs(b[i].low - b[i - 1].close))
        for i in range(1, len(b))
    ]
    a = sum(tr[1 : n + 1]) / n
    for t in tr[n + 1 :]:
        a = (a * (n - 1) + t) / n
    return a


def test_all_indicators_match_independent_reference() -> None:
    b = walk()
    c = [x.close for x in b]
    out = compute(b, bench={x.ts: 50.0 + i * 0.1 for i, x in enumerate(b)})
    i = len(b) - 1
    for n in (5, 10, 20, 50, 200):
        assert out[f"ma{n}"][i] == pytest.approx(ref_sma(c, n, i))
    w = c[i - 19 : i + 1]
    mid = sum(w) / 20
    sd = (sum((v - mid) ** 2 for v in w) / 20) ** 0.5
    assert out["bb_upper"][i] == pytest.approx(mid + 2 * sd)
    assert out["bb_lower"][i] == pytest.approx(mid - 2 * sd)
    assert out["rsi14"][i] == pytest.approx(ref_rsi(c))
    hh, ll = max(x.high for x in b[i - 13 :]), min(x.low for x in b[i - 13 :])
    assert out["wr14"][i] == pytest.approx((hh - c[i]) / (hh - ll) * -100)
    assert out["mtm12"][i] == pytest.approx(c[i] - c[i - 12])
    mtm = [c[j] - c[j - 12] for j in range(i - 5, i + 1)]
    assert out["ma_mtm6"][i] == pytest.approx(sum(mtm) / 6)
    e12, e26 = ref_ema(c, 12), ref_ema(c, 26)
    line = [
        a - b_ if a is not None and b_ is not None else None for a, b_ in zip(e12, e26, strict=True)
    ]
    defined = [v for v in line if v is not None]
    sig = ref_ema(defined, 9)[-1]
    assert out["macd"][i] == pytest.approx(line[i])
    assert out["macd_signal"][i] == pytest.approx(sig)
    assert out["macd_hist"][i] == pytest.approx(line[i] - sig)  # type: ignore[operator]
    assert out["atr14"][i] == pytest.approx(ref_atr(b))
    assert out["volume_ma20"][i] == pytest.approx(sum(x.volume for x in b[i - 19 :]) / 20)  # type: ignore[misc]
    bench0 = 50.0
    assert out["rs"][i] == pytest.approx((c[i] / (50.0 + i * 0.1)) / (c[0] / bench0) * 100)


def h1(day: date) -> list[BarPoint]:
    s = CAL.session(day)
    assert s is not None
    out, t = [], s.regular_open
    while t < s.regular_close:
        out.append(BarPoint(t, 1, 2, 0.5, 1.5, 10.0))
        t += timedelta(hours=1)
    return out


def session_of(d: date) -> tuple[datetime, datetime] | None:
    s = CAL.session(d)
    return None if s is None else (s.regular_open, s.regular_close)


def test_4h_buckets_follow_local_open_across_dst() -> None:
    """DST ends 2026-11-01: 09:30 ET is 13:30 UTC on Oct 30 and 14:30 UTC on Nov 2."""
    before, after = date(2026, 10, 30), date(2026, 11, 2)
    d = derive_4h(h1(before) + h1(after), session_of, CAL.local_date)
    starts = [b.ts for b in d.bars]
    assert starts == [datetime(2026, 10, 30, 13, 30, tzinfo=UTC),
                      datetime(2026, 10, 30, 17, 30, tzinfo=UTC),
                      datetime(2026, 11, 2, 14, 30, tzinfo=UTC),
                      datetime(2026, 11, 2, 18, 30, tzinfo=UTC)]  # fmt: skip
    assert d.incomplete == 0


def test_gap_inside_a_bucket_is_flagged_not_filled() -> None:
    bars = h1(date(2026, 12, 16))
    del bars[2]  # 11:30 bar missing
    d = derive_4h(bars, session_of, CAL.local_date)
    assert d.incomplete == 1 and not d.bars[0].is_final and d.bars[0].volume == 30.0
