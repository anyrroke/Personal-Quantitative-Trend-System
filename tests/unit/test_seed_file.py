"""The approved 33-instrument seed: 24 + R10-3 regime inputs (applied 2026-12-22).

(config/watchlist.seed.yaml) - structure only, no DB."""

from collections import Counter
from pathlib import Path

import pytest

from pqp.core.enums import AssetType, RelationType, ValueUnit, VerificationStatus
from pqp.instruments import SeedError, load_seed
from pqp.instruments.seed import SeedFile

SEED = Path(__file__).resolve().parents[2] / "config" / "watchlist.seed.yaml"

STOCKS = {
    "MU", "NVDA", "AMD", "MRVL", "WDC", "MRNA", "BRK.B",
    "AAPL", "MSFT", "GOOGL", "AMZN", "META", "TSLA",
}  # fmt: skip
ETFS = {"SMH", "SPY", "QQQ", "DIA", "IWM", "XLK", "XLF", "XLE", "XLU", "XLP", "XLY", "XLV", "XLI"}
INDICES = {"SPX", "NDX", "COMP", "DJI", "RUT", "SOX", "VIX"}
YFINANCE = {
    "MU": "MU", "NVDA": "NVDA", "AMD": "AMD", "MRVL": "MRVL", "WDC": "WDC", "MRNA": "MRNA",
    "BRK.B": "BRK-B", "AAPL": "AAPL", "MSFT": "MSFT", "GOOGL": "GOOGL", "AMZN": "AMZN",
    "META": "META", "TSLA": "TSLA",
    "SPX": "^GSPC", "NDX": "^NDX", "COMP": "^IXIC", "DJI": "^DJI", "RUT": "^RUT", "SOX": "^SOX",
    "SMH": "SMH", "SPY": "SPY", "QQQ": "QQQ", "DIA": "DIA", "IWM": "IWM",
    "VIX": "^VIX", "XLK": "XLK", "XLF": "XLF", "XLE": "XLE", "XLU": "XLU", "XLP": "XLP",
    "XLY": "XLY", "XLV": "XLV", "XLI": "XLI",
}  # fmt: skip


@pytest.fixture(scope="module")
def seed() -> SeedFile:
    return load_seed(SEED)


def test_exactly_the_approved_33(seed: SeedFile) -> None:
    by_type: dict[AssetType, set[str]] = {}
    for i in seed.instruments:
        by_type.setdefault(i.asset_type, set()).add(i.symbol)
    assert by_type == {AssetType.STOCK: STOCKS, AssetType.ETF: ETFS, AssetType.INDEX: INDICES}
    assert seed.watchlist.name == "core"


def test_yfinance_symbols_are_the_verified_ones(seed: SeedFile) -> None:
    assert {i.symbol: i.mappings["yfinance"].symbol for i in seed.instruments} == YFINANCE
    for i in seed.instruments:
        assert i.mappings["yfinance"].verification is VerificationStatus.VERIFIED
        assert i.mappings["yfinance"].verified_on is not None


def test_only_yfinance_is_marked_verified(seed: SeedFile) -> None:
    verified = Counter(
        source
        for i in seed.instruments
        for source, m in i.mappings.items()
        if m.verification is VerificationStatus.VERIFIED
    )
    assert verified == {"yfinance": 33}
    for i in seed.instruments:
        for ident in i.identifiers:
            assert ident.verification is not VerificationStatus.VERIFIED


def test_indices_have_no_exchange_and_no_fundamentals(seed: SeedFile) -> None:
    for i in seed.instruments:
        if i.asset_type is AssetType.INDEX:
            assert i.exchange is None
            assert i.attributes.tradable is False
            assert i.attributes.has_financial_statements is False
            assert i.attributes.value_unit is ValueUnit.INDEX_POINTS
            assert i.identifiers == []  # no SEC CIK for an index
            assert i.mappings["longbridge"].verification is VerificationStatus.UNKNOWN
            if "alpha_vantage" in i.mappings:  # VIX (R10-3) carries no Alpha Vantage mapping
                assert i.mappings["alpha_vantage"].symbol is None


def test_etf_index_links(seed: SeedFile) -> None:
    links = {
        i.symbol: [(r.type, r.target, r.target_asset_type) for r in i.relations]
        for i in seed.instruments
        if i.relations
    }
    assert links == {
        "SPY": [(RelationType.TRACKS, "SPX", AssetType.INDEX)],
        "QQQ": [(RelationType.TRACKS, "NDX", AssetType.INDEX)],
        "DIA": [(RelationType.TRACKS, "DJI", AssetType.INDEX)],
        "IWM": [(RelationType.TRACKS, "RUT", AssetType.INDEX)],
    }  # SMH tracks an index outside the list -> no link


def test_stocks_have_unverified_cik(seed: SeedFile) -> None:
    for i in seed.instruments:
        if i.asset_type is AssetType.STOCK:
            assert [(x.type, x.verification) for x in i.identifiers] == [
                ("CIK", VerificationStatus.UNVERIFIED)
            ]
            assert len(i.identifiers[0].value) == 10


def test_duplicate_seed_entries_rejected(tmp_path: Path) -> None:
    text = SEED.read_text()
    first = text.index("  - symbol: MU")
    block_end = text.index("  - symbol: NVDA")
    bad = text[:block_end] + text[first:block_end] + text[block_end:]
    path = tmp_path / "dup.yaml"
    path.write_text(bad)
    with pytest.raises(SeedError, match="duplicate"):
        load_seed(path)


def test_invalid_seed_reports_error(tmp_path: Path) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text("watchlist: {name: x}\ninstruments: [{symbol: X}]\n")
    with pytest.raises(SeedError, match="invalid seed"):
        load_seed(path)
