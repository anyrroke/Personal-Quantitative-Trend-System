"""Symbol search (design section B). TEST DATA: the ticker rows below are hand-made, not a
copy of the SEC file; no network."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from pqp.services.symbol_search import (
    MAX_ADHOC,
    SeedSymbol,
    SymbolSearchService,
    adhoc_ref,
    parse_adhoc_ref,
)


@dataclass(frozen=True)
class Row:
    cik: str
    ticker: str
    title: str | None


ROWS = [
    Row("0000000001", "ZZA", "Zeta Alpha Corp"),
    Row("0000000002", "ZZAB", "Zeta Alpha Bio Inc"),
    Row("0000000003", "QQQX", "Quux Holdings"),
    Row("0000000004", "ZZB", "Beta Zeta Ltd"),
]
SEED = [SeedSymbol("ZZB", "Beta Zeta (seed)", 7), SeedSymbol("SEEDONLY", "Seed Only Co", 3)]


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 19, 12, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def service(rows: list[Row] | None = None, fail: bool = False, clock: Clock | None = None
            ) -> tuple[SymbolSearchService, list[int]]:  # fmt: skip
    calls: list[int] = []

    async def loader() -> list[Row]:
        calls.append(1)
        if fail:
            raise RuntimeError("offline")
        return rows if rows is not None else ROWS

    return SymbolSearchService(SEED, loader, clock or Clock()), calls


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def test_exact_then_prefix_then_name() -> None:
    svc, _ = service()
    out = run(svc.search("zza"))
    assert [r["ticker"] for r in out["results"]] == ["ZZA", "ZZAB"]
    assert [r["match"] for r in out["results"]] == ["EXACT", "PREFIX"]
    by_name = run(svc.search("alpha"))
    assert {r["ticker"] for r in by_name["results"]} == {"ZZA", "ZZAB"}
    assert all(r["match"] == "NAME" for r in by_name["results"])
    assert out["flags"] == []


def test_seed_symbols_keep_their_id_and_others_are_adhoc() -> None:
    svc, _ = service()
    hits = {r["ticker"]: r for r in run(svc.search("zz"))["results"]}
    assert hits["ZZB"]["in_watchlist"] is True and hits["ZZB"]["instrument_ref"] == "7"
    assert hits["ZZB"]["cik"] == "0000000004"  # CIK from the SEC map, joined to the seed row
    assert hits["ZZA"]["in_watchlist"] is False and hits["ZZA"]["instrument_ref"] == "adhoc:ZZA"


def test_without_the_sec_map_only_the_seed_is_searched_and_flagged() -> None:
    svc, _ = service(fail=True)
    out = run(svc.search("only"))
    assert out["flags"] == ["SEC_TICKER_MAP_UNAVAILABLE"]
    assert [r["ticker"] for r in out["results"]] == ["SEEDONLY"]
    assert run(svc.search("zza"))["results"] == []
    no_loader = SymbolSearchService(SEED)
    assert run(no_loader.search("zzb"))["flags"] == ["SEC_TICKER_MAP_UNAVAILABLE"]


def test_map_is_cached_for_24_hours_and_failures_are_not_retried_at_once() -> None:
    clock = Clock()
    svc, calls = service(clock=clock)
    run(svc.search("a"))
    run(svc.search("b"))
    assert len(calls) == 1
    clock.now += timedelta(hours=25)
    run(svc.search("c"))
    assert len(calls) == 2
    bad, bad_calls = service(fail=True, clock=clock)
    run(bad.search("a"))
    run(bad.search("b"))
    assert len(bad_calls) == 1  # retried only after 10 minutes
    clock.now += timedelta(minutes=11)
    run(bad.search("c"))
    assert len(bad_calls) == 2


def test_limit_and_empty_query() -> None:
    rows = [Row(f"{i:010d}", f"ZZ{i:03d}", f"Name {i}") for i in range(1, 60)]
    svc, _ = service(rows)
    assert len(run(svc.search("zz"))["results"]) == 20
    assert len(run(svc.search("zz", limit=5))["results"]) == 5
    assert run(svc.search("   "))["results"] == []


@pytest.mark.parametrize(("ref", "ticker"), [
    ("adhoc:zza", "ZZA"), ("adhoc:BRK.B", "BRK.B"), ("adhoc:", None), ("7", None),
    ("adhoc:../etc", None), ("adhoc:TOOLONGTICKER1", None),
])  # fmt: skip
def test_parse_adhoc_ref(ref: str, ticker: str | None) -> None:
    assert parse_adhoc_ref(ref) == ticker


def test_resolve_adhoc_only_for_known_non_seed_tickers() -> None:
    svc, _ = service()
    inst = run(svc.resolve("adhoc:ZZA"))
    assert inst is not None and inst.cik == "0000000001"
    assert inst.mapping_verification == "UNVERIFIED"
    assert run(svc.resolve("adhoc:ZZB")) is None  # seed instrument: use its id instead
    assert run(svc.resolve("adhoc:NOPE")) is None
    assert run(svc.resolve("ZZA")) is None


def test_adhoc_cache_is_bounded_lru() -> None:
    rows = [Row(f"{i:010d}", f"Z{i:04d}", None) for i in range(MAX_ADHOC + 5)]
    svc, _ = service(rows)
    for r in rows:
        assert run(svc.resolve(adhoc_ref(r.ticker))) is not None
    assert svc.adhoc_count() == MAX_ADHOC


def test_seed_id_maps_a_watch_list_ticker_only() -> None:
    svc, _ = service()
    assert svc.seed_id("adhoc:ZZB") is not None
    assert svc.seed_id("adhoc:ZZA") is None and svc.seed_id("ZZB") is None
