"""R9-5 technical indicators: hand-checked values, alignment, 4h derivation on the NYSE grid,
finality, and the service view (TEST DATA only, no network)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from pqp.calendar import get_calendar
from pqp.core.enums import Interval
from pqp.factors.technical import (
    bollinger,
    compute,
    derive_4h,
    macd,
    momentum,
    relative_strength,
    sma_defined,
    williams_r,
)
from pqp.factors.types import BarPoint

CAL = get_calendar("NYSE")
DAY = date(2026, 12, 16)  # a regular Wednesday session (09:30-16:00 ET)


def session_of(d: date) -> tuple[datetime, datetime] | None:
    s = CAL.session(d)
    return None if s is None else (s.regular_open, s.regular_close)


def bars_from(closes: list[float]) -> list[BarPoint]:
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    return [
        BarPoint(t0 + timedelta(days=i), c, c + 1, c - 1, c, 100.0) for i, c in enumerate(closes)
    ]


def test_bollinger_hand_checked() -> None:
    closes = [float(x) for x in range(1, 21)]  # 1..20
    bb = bollinger(closes)
    mid = 10.5
    sd = (sum((x - mid) ** 2 for x in closes) / 20) ** 0.5  # population stdev
    assert bb["bb_mid"][-1] == pytest.approx(mid)
    assert bb["bb_upper"][-1] == pytest.approx(mid + 2 * sd)
    assert bb["bb_pct_b"][-1] == pytest.approx((20 - (mid - 2 * sd)) / (4 * sd))
    assert bb["bb_mid"][18] is None
    flat = bollinger([5.0] * 20)
    assert flat["bb_pct_b"][-1] is None  # zero width -> undefined, not 0 / 0


def test_williams_r_momentum_and_ma_mtm() -> None:
    h, lo, c = [10.0] * 14, [0.0] * 14, [10.0] * 13 + [2.5]
    assert williams_r(h, lo, c)[-1] == pytest.approx(-75.0)
    assert williams_r([1.0] * 14, [1.0] * 14, [1.0] * 14)[-1] is None
    m = momentum([float(i * i) for i in range(15)])
    assert m[11] is None and m[12] == 144.0 and m[14] == 196.0 - 4.0
    assert sma_defined([None, None, 1.0, 2.0, 3.0], 2) == [None, None, None, 1.5, 2.5]


def test_macd_constant_series_is_zero() -> None:
    out = macd([7.0] * 60)
    assert out["macd"][-1] == pytest.approx(0.0) and out["macd_hist"][-1] == pytest.approx(0.0)
    assert out["macd_signal"][32] is None or out["macd_signal"][33] is not None


def test_relative_strength_matches_only_common_bars() -> None:
    ts = [datetime(2026, 1, d, tzinfo=UTC) for d in (1, 2, 3)]
    rs = relative_strength(ts, [10.0, 11.0, 12.0], {ts[0]: 100.0, ts[2]: 100.0})
    assert rs["rs"] == [100.0, None, pytest.approx(120.0)]


def test_compute_lists_are_aligned_and_volume_never_zero_filled() -> None:
    bars = bars_from([100.0 + i for i in range(60)])
    out = compute(bars)
    assert all(len(v) == 60 for v in out.values())
    assert out["rsi14"][-1] == pytest.approx(100.0)  # monotonic rise
    assert out["atr14"][-1] == pytest.approx(2.0, rel=0.01)
    no_vol = [BarPoint(b.ts, b.open, b.high, b.low, b.close, None) for b in bars]
    assert compute(no_vol)["volume_ma20"][-1] is None


def h1_day(day: date, final: bool = True, drop: int | None = None) -> list[BarPoint]:
    op, cl = session_of(day)  # type: ignore[misc]
    out, t, i = [], op, 0
    while t < cl:
        if i != drop:
            out.append(BarPoint(t, 100.0 + i, 101.0 + i, 99.0 + i, 100.5 + i, 10.0, final))
        t += timedelta(hours=1)
        i += 1
    return out


def test_derive_4h_session_grid() -> None:
    bars = h1_day(DAY)  # 7 bars: 09:30 .. 15:30 ET
    pre = BarPoint(bars[0].ts - timedelta(hours=2), 1, 1, 1, 1, 1.0)  # pre-market: ignored
    d = derive_4h([pre, *bars], session_of, CAL.local_date)
    assert len(d.bars) == 2 and d.incomplete == 0
    a, b = d.bars
    assert a.ts == bars[0].ts and b.ts == bars[4].ts  # 09:30 and 13:30 ET
    assert (a.open, a.high, a.low, a.close, a.volume) == (100.0, 104.0, 99.0, 103.5, 40.0)
    assert (b.close, b.volume) == (106.5, 30.0)  # last bucket: 13:30-16:00 (3 bars)


def test_derive_4h_marks_missing_or_forming_buckets_non_final() -> None:
    d = derive_4h(h1_day(DAY, drop=1), session_of, CAL.local_date)
    assert d.incomplete == 1 and not d.bars[0].is_final and d.bars[1].is_final
    forming = h1_day(DAY)
    forming[-1] = BarPoint(
        *[getattr(forming[-1], f) for f in ("ts", "open", "high", "low", "close", "volume")],
        is_final=False,
    )
    assert not derive_4h(forming, session_of, CAL.local_date).bars[1].is_final


def test_derive_4h_early_close_day() -> None:
    early = date(2026, 11, 27)  # day after Thanksgiving: 13:00 ET close
    op, cl = session_of(early)  # type: ignore[misc]
    assert (cl - op) == timedelta(hours=3, minutes=30)
    d = derive_4h(h1_day(early), session_of, CAL.local_date)
    assert len(d.bars) == 1 and d.bars[0].is_final and d.incomplete == 0


def test_technical_service_view_on_repositories() -> None:
    from pqp.core.enums import PriceAdjustment
    from pqp.services.container import build_services
    from pqp.services.live_repositories import live_research_repositories
    from tests.unit.r9.test_research_data import FakeHub, series

    hub = FakeHub(
        bars_cache={
            "NVDA": series("NVDA", 2, [100.0 + i for i in range(80)], PriceAdjustment.SPLIT),
            "^GSPC": series("^GSPC", 14, [6000.0 + i for i in range(80)], PriceAdjustment.NONE),
            "SMH": series("SMH", 20, [300.0 + i for i in range(80)], PriceAdjustment.SPLIT),
        }
    )
    s = build_services(live_research_repositories(hub), auth_store="IN_MEMORY_NON_PRODUCTION")
    as_of = datetime(2026, 12, 18, 23, tzinfo=UTC)
    r = s.instruments.technical(2, "1d", as_of)
    assert r.value is not None and r.value["benchmark"] == "SPX"
    assert r.value["benchmarks"] == ["SPX", "SMH"]  # index + sector ETF (multi-benchmark RS)
    assert r.value["latest"]["rs_SMH"] is not None
    assert r.value["latest"]["rsi14"] == pytest.approx(100.0)
    assert r.value["latest"]["ma200"] is None and "ma200" in r.value.get("latest", {})
    assert any(f.startswith("UNDEFINED_AT_LATEST") for f in r.flags)  # 80 bars < 200 -> PARTIAL
    assert s.instruments.technical(2, "4h", as_of).status.value == "INSUFFICIENT_DATA"
    assert s.instruments.technical(2, "2h", as_of).status.value == "INVALID_INPUT"
    w = s.instruments.technical(2, "1w", as_of)
    assert w.value is not None and w.value["bars_used"] <= 17
    _ = Interval  # imported for readers: 4h is not an Interval member (derived)
