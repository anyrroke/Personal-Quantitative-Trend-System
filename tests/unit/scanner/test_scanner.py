"""R1-3 .. R1-7: scanner behaviour on SYNTHETIC TEST DATA (in-memory source, no database)."""

import json
import platform
import time
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

import pqp.scanner.scanner as scanner_module
from pqp.core.enums import AssetType, Interval
from pqp.factors import DualScore, PriceSeries, Quadrant
from pqp.scanner import (
    InMemoryBarSource,
    Scanner,
    ScanResult,
    StockStatus,
    Universe,
    to_json,
    to_plain,
)
from tests.unit.factors.synthetic import AS_OF, instrument_series

FIXED = {"scan_id": "scan-test", "created_at": datetime(2026, 11, 14, tzinfo=UTC)}
PROFILES = [  # (drift, vol) pairs cycled over the synthetic universe
    (0.003, 0.008), (0.0015, 0.01), (0.0, 0.012), (-0.0015, 0.01), (-0.003, 0.008),
    (0.001, 0.02), (0.0005, 0.006), (-0.0005, 0.015),
]  # fmt: skip


def tagged(series: dict[Interval, PriceSeries], symbol: str) -> dict[Interval, PriceSeries]:
    return {i: replace(s, manifest_id=f"SYN-{symbol}-{i.value}") for i, s in series.items()}


def synthetic_source(
    n: int, intraday: bool = True
) -> tuple[InMemoryBarSource, list[dict[str, Any]]]:
    data: dict[tuple[str, str], dict[Interval, PriceSeries]] = {}
    records: list[dict[str, Any]] = []
    for k in range(n):
        sym = f"ZZS{k:03d}"
        drift, vol = PROFILES[k % len(PROFILES)]
        data[("US", sym)] = tagged(
            instrument_series(drift=drift, vol=vol, seed=1000 + k, symbol=sym, intraday=intraday),
            sym,
        )
        records.append({"symbol": sym, "benchmark_symbol": "ZZMKT",
                        "sector": "Tech" if k % 2 else "Health",
                        "sector_benchmark_symbol": "ZZSEC" if k % 2 else None})  # fmt: skip
    for sym, drift, seed in (("ZZMKT", 0.0004, 77), ("ZZSEC", 0.0006, 78)):
        data[("US", sym)] = tagged(
            instrument_series(
                drift=drift, seed=seed, symbol=sym, asset_type=AssetType.ETF, intraday=intraday
            ),
            sym,
        )
    return InMemoryBarSource(data), records


Big = tuple[ScanResult, float, InMemoryBarSource, list[dict[str, Any]]]


@pytest.fixture(scope="module")
def big() -> Big:
    source, records = synthetic_source(32)
    start = time.perf_counter()
    result = Scanner(source).scan(records, AS_OF, **FIXED)  # type: ignore[arg-type]
    return result, time.perf_counter() - start, source, records


# ---- 1, 2, 18: single, multi and a 32-stock full scan -----------------------------------------


def test_single_stock_scan() -> None:
    source, records = synthetic_source(1)
    r = Scanner(source).scan(records, AS_OF, **FIXED)  # type: ignore[arg-type]
    assert (r.universe_size, r.processed_count, r.success_count) == (1, 1, 1)
    s = r.stocks[0]
    assert s.status is StockStatus.SUCCESS and s.dual is not None
    assert s.loaded_intervals == (Interval.M5, Interval.M15, Interval.H1, Interval.D1)


def test_32_stock_full_scan(big: Big) -> None:
    r, seconds, _, _ = big
    assert r.universe_size == 32 and r.processed_count == 32
    assert r.success_count + r.rejected_count + r.error_count == 32 and r.error_count == 0
    assert sum(r.quadrant_distribution.values()) == 32
    assert len(r.momentum_ranking) == sum(1 for s in r.stocks if s.momentum_score is not None)
    print(f"\n32-stock scan, 4 loaded intervals (+1w aggregated): {seconds:.2f}s on "
          f"{platform.platform()} / Python {platform.python_version()}")  # fmt: skip
    print("distribution:", json.dumps(r.quadrant_distribution, sort_keys=True))


def test_large_daily_only_batch() -> None:
    source, records = synthetic_source(120, intraday=False)
    start = time.perf_counter()
    scanner = Scanner(source, intervals=(Interval.D1,))
    r = scanner.scan(records, AS_OF, **FIXED)  # type: ignore[arg-type]
    seconds = time.perf_counter() - start
    assert r.processed_count == 120 and r.error_count == 0
    print(f"\n120-stock daily-only scan: {seconds:.2f}s")


# ---- 3, 4, 5, 17: universe handling -----------------------------------------------------------


def test_duplicates_and_disabled_are_not_scanned() -> None:
    source, records = synthetic_source(3)
    u = Universe(records)
    report = u.add_many([records[0], {"symbol": "zzs001"}])
    assert len(report.duplicates) == 2
    u.disable("ZZS002")
    source.calls.clear()
    r = Scanner(source).scan(u, AS_OF, **FIXED)  # type: ignore[arg-type]
    assert (r.universe_size, r.disabled_count, r.processed_count) == (3, 1, 2)
    assert not any(sym == "ZZS002" for _, sym, _ in source.calls)


def test_same_symbol_in_two_markets_is_two_instruments() -> None:
    """Keyed by (market, symbol). JP has no configured calendar by default, so the JP line is
    refused as UNSUPPORTED_CALENDAR without loading data - it is never scored on NYSE."""
    source, _ = synthetic_source(1)
    jp = tagged(instrument_series(drift=-0.002, seed=55, symbol="ZZS000"), "ZZS000-JP")
    source.series = {**source.series, ("JP", "ZZS000"): jp}  # type: ignore[misc]
    source.calls.clear()
    universe = ["ZZS000", {"symbol": "ZZS000", "market": "JP"}]
    r = Scanner(source).scan(universe, AS_OF, **FIXED)  # type: ignore[arg-type]
    by = {(s.market, s.symbol): s for s in r.stocks}
    assert set(by) == {("US", "ZZS000"), ("JP", "ZZS000")}
    assert by[("US", "ZZS000")].status is StockStatus.SUCCESS
    assert by[("JP", "ZZS000")].status is StockStatus.UNSUPPORTED_CALENDAR
    assert not any(m == "JP" for m, _, _ in source.calls)


def test_empty_universe() -> None:
    source, _ = synthetic_source(0)
    r = Scanner(source).scan([], AS_OF, **FIXED)  # type: ignore[arg-type]
    assert (r.universe_size, r.processed_count, r.success_count, r.error_count) == (0, 0, 0, 0)
    assert r.momentum_ranking == () and sum(r.quadrant_distribution.values()) == 0
    json.loads(to_json(r))


# ---- 6, 7: benchmarks -------------------------------------------------------------------------


def test_benchmark_mapping_is_used_and_recorded(
    big: Big,
) -> None:
    r, _, _, _ = big
    with_sector = next(s for s in r.stocks if s.sector_benchmark_symbol == "ZZSEC")
    assert with_sector.dual is not None
    rs = {(f.name, f.period): f.status.value for f in with_sector.dual.momentum.factors}
    assert rs[("RS_mkt", Interval.D1)] == "OK" and rs[("RS_sec", Interval.D1)] == "OK"
    assert r.parameters["benchmark_mapping"]["US:ZZS001"]["sector_benchmark_symbol"] == "ZZSEC"


def test_missing_benchmarks_do_not_fail_the_batch() -> None:
    source, _ = synthetic_source(2)
    r = Scanner(source).scan(
        ["ZZS000",
         {"symbol": "ZZS001", "benchmark_symbol": "NOPE", "sector_benchmark_symbol": "NADA"}],
        AS_OF, **FIXED,  # type: ignore[arg-type]
    )  # fmt: skip
    a, b = r.stocks
    assert a.status is b.status is StockStatus.SUCCESS
    assert "no market benchmark configured" in a.notes
    assert any("NOPE has no admitted bars" in n for n in b.notes)
    assert b.dual is not None and "MARKET_BENCHMARK_MISSING" in b.dual.entry_safety.flags


# ---- 8, 9, 10, 11, 16: insufficient / stale / bad data / failures -----------------------------


def problem_source() -> InMemoryBarSource:
    source, _ = synthetic_source(2)
    good = source.series[("US", "ZZS000")]
    short = {Interval.D1: replace(good[Interval.D1], bars=good[Interval.D1].bars[-100:])}
    stale = {Interval.D1: replace(good[Interval.D1], bars=good[Interval.D1].bars[:-5])}
    nan = {Interval.D1: replace(good[Interval.D1], bars=tuple(
        replace(b, close=float("nan")) for b in good[Interval.D1].bars))}  # fmt: skip
    data = {**source.series, ("US", "ZZSHORT"): short, ("US", "ZZSTALE"): stale,
            ("US", "ZZNAN"): nan}  # fmt: skip
    return InMemoryBarSource(data, failing=frozenset({("US", "ZZFEED")}))


def test_bad_instruments_are_isolated_and_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    real = scanner_module.evaluate

    def flaky(inp: Any, *a: Any) -> DualScore:
        if any(s.symbol == "ZZS001" for s in inp.series.values()):
            raise RuntimeError("evaluation exploded")
        return real(inp, *a)

    monkeypatch.setattr(scanner_module, "evaluate", flaky)
    universe = ["ZZS000", "ZZS001", "ZZSHORT", "ZZSTALE", "ZZNAN", "ZZFEED", "ZZNODATA"]
    r = Scanner(problem_source()).scan(universe, AS_OF, **FIXED)  # type: ignore[arg-type]
    by = {s.symbol: s for s in r.stocks}
    assert by["ZZS000"].status is StockStatus.SUCCESS
    assert by["ZZS001"].status is StockStatus.ERROR and "evaluation exploded" in (
        by["ZZS001"].error or ""
    )
    assert by["ZZFEED"].status is StockStatus.ERROR and "ScanDataError" in (
        by["ZZFEED"].error or ""
    )
    for sym, reason in (("ZZSHORT", "daily history 100 < 270"), ("ZZSTALE", "daily data STALE"),
                        ("ZZNAN", "daily data MISSING"),
                        ("ZZNODATA", "daily data MISSING")):  # fmt: skip
        st = by[sym]
        assert st.status is StockStatus.REJECTED and st.quadrant is Quadrant.INSUFFICIENT_DATA
        assert any(reason in x for x in st.rejection_reasons), (sym, st.rejection_reasons)
    assert (r.success_count, r.rejected_count, r.error_count) == (1, 4, 2)
    ranked = {e.symbol for e in r.momentum_ranking} | {e.symbol for e in r.safety_ranking}
    assert not ranked & {"ZZS001", "ZZFEED", "ZZNODATA", "ZZNAN"}
    assert set(r.lists["insufficient_data"]) == {
        f"US:{s}" for s in ("ZZSHORT", "ZZSTALE", "ZZNAN", "ZZNODATA")
    }
    assert r.data_quality_summary["errors"].keys() == {"US:ZZS001", "US:ZZFEED"}
    assert r.quadrant_distribution["ERROR"] == 2


# ---- 12, 13, 14, 15: rankings, ties, quadrants (crafted scores on real P1 results) ------------


def crafted(
    monkeypatch: pytest.MonkeyPatch, scores: dict[str, tuple[float | None, float | None]]
) -> ScanResult:
    source, _ = synthetic_source(1)
    template = scanner_module.evaluate(scanner_module.FactorInput(
        as_of=AS_OF, series=source.series[("US", "ZZS000")]))  # fmt: skip
    from pqp.factors import quadrant as p1_quadrant

    def fake(inp: Any, *a: Any) -> DualScore:
        sym = next(iter(inp.series.values())).symbol
        m, s = scores[sym]
        dual = replace(template,
                       momentum=replace(template.momentum, score=m),
                       entry_safety=replace(template.entry_safety, score=s))  # fmt: skip
        return replace(dual, quadrant=p1_quadrant(dual.momentum, dual.entry_safety))

    monkeypatch.setattr(scanner_module, "evaluate", fake)
    data = {("US", sym): source.series[("US", "ZZS000")] for sym in scores}
    for sym in scores:
        data[("US", sym)] = {i: replace(sv, symbol=sym) for i, sv in data[("US", sym)].items()}
    return Scanner(InMemoryBarSource(data)).scan(list(scores), AS_OF, **FIXED)  # type: ignore[arg-type]


def test_rankings_are_independent_and_ties_are_deterministic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    r = crafted(monkeypatch, {"BBB": (70.0, 30.0), "AAA": (70.0, 50.0), "CCC": (20.0, 90.0),
                              "DDD": (None, 80.0)})  # fmt: skip
    assert [(e.rank, e.symbol, e.score) for e in r.momentum_ranking] == [
        (1, "AAA", 70.0),
        (2, "BBB", 70.0),
        (3, "CCC", 20.0),
    ]  # tie -> symbol order
    assert [e.symbol for e in r.safety_ranking] == ["CCC", "DDD", "AAA", "BBB"]
    assert all(e.confidence is not None and e.level for e in r.momentum_ranking)


def test_every_quadrant_category(monkeypatch: pytest.MonkeyPatch) -> None:
    r = crafted(monkeypatch, {"HH": (60.0, 60.0), "HL": (75.0, 40.0), "LH": (40.0, 61.0),
                              "LL": (10.0, 5.0), "MX": (59.99, 80.0),
                              "NA": (None, 70.0)})  # fmt: skip
    d = r.quadrant_distribution
    assert d == {"HIGH_MOMENTUM_HIGH_SAFETY": 1, "HIGH_MOMENTUM_LOW_SAFETY": 1,
                 "LOW_MOMENTUM_HIGH_SAFETY": 1, "LOW_MOMENTUM_LOW_SAFETY": 1, "MIXED": 1,
                 "INSUFFICIENT_DATA": 1, "ERROR": 0, "UNSUPPORTED_CALENDAR": 0}  # fmt: skip
    assert r.lists["double_high"] == ("US:HH",) and r.lists["high_momentum_low_safety"] == (
        "US:HL",
    )
    assert r.lists["low_momentum_high_safety"] == ("US:LH",) and r.lists["double_low"] == ("US:LL",)
    assert r.lists["high_momentum"] == ("US:HL", "US:HH")  # ranking order
    assert set(r.lists["high_safety"]) == {"US:MX", "US:NA", "US:LH", "US:HH"}
    assert r.lists["insufficient_data"] == ("US:NA",)


# ---- 19, 20: JSON and traceability ------------------------------------------------------------


def test_json_roundtrip_and_completeness(big: Big) -> None:
    r, _, _, _ = big
    full = json.loads(to_json(r))
    for key in ("scan_id", "evaluation_time", "universe_size", "processed_count", "success_count",
                "rejected_count", "error_count", "momentum_ranking", "safety_ranking",
                "quadrant_distribution", "stocks", "data_quality_summary", "parameters",
                "versions"):  # fmt: skip
        assert key in full
    assert full["evaluation_time"] == AS_OF.isoformat() and len(full["stocks"]) == 32
    assert "dual" in full["stocks"][0] and full["stocks"][0]["dual"]["momentum"]["factors"]
    brief = json.loads(to_json(r, include_detail=False))
    assert "dual" not in brief["stocks"][0] and len(to_json(r, include_detail=False)) < len(
        to_json(r)
    )
    assert "NaN" not in to_json(r) and "Infinity" not in to_json(r)
    with pytest.raises(ValueError):
        to_plain(float("nan"))


def test_traceability_and_reproducibility(big: Big) -> None:
    r, _, source, records = big
    for s in r.stocks:
        dq = s.data_quality
        assert (
            dq["input_digest"].startswith("sha256:") and len(dq["calendar_sessions_sha256"]) == 64
        )
        assert f"SYN-{s.symbol}-1d" in dq["manifest_ids"]
    assert (
        r.versions["momentum_spec"] == "momentum-v1" and r.versions["calibration"] == "UNVALIDATED"
    )
    assert r.versions["calendar"][0]["package"] == "pandas-market-calendars"
    assert (
        r.parameters["source"]["kind"] == "in-memory" and r.parameters["execution"] == "sequential"
    )
    again = Scanner(source).scan(records, AS_OF, **FIXED)  # type: ignore[arg-type]
    assert to_json(again) == to_json(r)  # same inputs, same scan id -> byte-identical result


def test_no_trading_instruction_and_no_combined_score(
    big: Big,
) -> None:
    r, _, _, _ = big
    text = to_json(r).lower()
    for word in ('"buy"', '"sell"', '"position_size"', '"combined_score"', '"average_score"'):
        assert word not in text
    assert any("不构成买卖建议" in n for n in r.notes)


def test_naive_scan_time_is_refused() -> None:
    source, records = synthetic_source(1)
    with pytest.raises(ValueError):
        Scanner(source).scan(records, AS_OF.replace(tzinfo=None))  # type: ignore[arg-type]
