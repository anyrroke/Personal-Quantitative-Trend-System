"""R1-1: universe (watchlist) entries, validation, de-duplication, enable/disable."""

import pytest

from pqp.core.enums import AssetType
from pqp.scanner.universe import Universe, UniverseEntry, UniverseError


def test_batch_add_normalises_validates_and_deduplicates() -> None:
    u = Universe()
    report = u.add_many([
        " nvda ", {"symbol": "AMD", "benchmark_symbol": "spy", "sector": "Semis",
                   "sector_benchmark_symbol": "smh"},
        "NVDA",  # duplicate of the first (normalised)
        {"symbol": "AMD", "benchmark_symbol": "QQQ"},  # duplicate: first entry kept
        {"symbol": "bad symbol!"}, {"symbol": "X", "market": "u"}, {"symbol": "Y", "foo": 1},
        {"symbol": "Z", "enabled": "yes"}, {"symbol": "Q", "asset_type": "BOND"},
        {"symbol": "7203", "market": "JP", "exchange": "XTKS"},
    ])  # fmt: skip
    assert report.added == (("US", "NVDA"), ("US", "AMD"), ("JP", "7203"))
    assert report.duplicates == (("US", "NVDA"), ("US", "AMD"))
    assert len(report.rejected) == 5
    amd = u.get("amd")
    assert amd.benchmark_symbol == "SPY" and amd.sector_benchmark_symbol == "SMH"
    assert amd.sector == "Semis" and u.get("7203", "jp").exchange == "XTKS"


def test_enable_disable_and_reading() -> None:
    u = Universe(["AAA", "BBB", {"symbol": "CCC", "enabled": False}])
    assert [e.symbol for e in u.enabled()] == ["AAA", "BBB"]
    u.disable("aaa")
    u.enable("CCC")
    assert [e.symbol for e in u.enabled()] == ["BBB", "CCC"] and len(u) == 3
    with pytest.raises(UniverseError):
        u.disable("NOPE")


def test_single_add_raises_and_constructor_rejects_invalid() -> None:
    u = Universe(["AAA"])
    with pytest.raises(UniverseError, match="duplicate"):
        u.add("aaa")
    with pytest.raises(UniverseError):
        u.add({"symbol": ""})
    with pytest.raises(UniverseError):
        Universe(["OK", "not ok"])


def test_benchmarks_are_data_not_code() -> None:
    u = Universe([{"symbol": "MU", "benchmark_symbol": "SPY", "sector": "Semis"},
                  {"symbol": "TSLA"}])  # fmt: skip
    m = u.benchmark_mapping()
    assert m["US:MU"]["benchmark_symbol"] == "SPY" and m["US:MU"]["sector_benchmark_symbol"] is None
    assert m["US:TSLA"] == {
        "benchmark_symbol": None,
        "sector": None,
        "sector_benchmark_symbol": None,
    }


def test_entry_parse_roundtrip_and_metadata() -> None:
    e = UniverseEntry.parse(
        {"symbol": "brk.b", "asset_type": "STOCK", "metadata": {"b": "2", "a": "1"}}
    )
    assert e.symbol == "BRK.B" and e.asset_type is AssetType.STOCK
    assert list(e.metadata) == ["a", "b"] and UniverseEntry.parse(e) == e
    with pytest.raises(UniverseError):
        UniverseEntry.parse({"symbol": "A", "metadata": {"k": 1}})
