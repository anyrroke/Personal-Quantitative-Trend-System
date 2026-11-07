"""Importing the approved 24-instrument seed into the registry (test DB, rolled back)."""

from collections import Counter
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pqp.core.enums import AssetType, IdentifierType, RelationType, ValueUnit, VerificationStatus
from pqp.core.models import InstrumentSpec, MappingSpec
from pqp.instruments import InstrumentRegistry, import_seed, load_seed
from pqp.instruments.seed import SeedFile
from pqp.storage.models import ref

pytestmark = pytest.mark.integration

SEED = Path(__file__).resolve().parents[2] / "config" / "watchlist.seed.yaml"


@pytest.fixture(scope="module")
def seed() -> SeedFile:
    return load_seed(SEED)


@pytest.fixture
def reg(session: Session) -> InstrumentRegistry:
    return InstrumentRegistry(session, actor="pytest-seed")


@pytest.fixture
def imported(reg: InstrumentRegistry, seed: SeedFile) -> InstrumentRegistry:
    report = import_seed(reg, seed)
    assert report.ok, report.conflicts
    return reg


def test_import_creates_24_instruments(reg: InstrumentRegistry, seed: SeedFile) -> None:
    report = import_seed(reg, seed)
    assert report.ok, report.conflicts
    assert len(report.created) == 24 and report.unchanged == []
    assert report.mappings_added == 24 * 5  # longbridge, yfinance, fmp, alpha_vantage, ibkr
    assert report.identifiers_added == 13  # one CIK per stock
    assert report.relations_added == 4
    assert report.watch_added == 24


def test_classification(imported: InstrumentRegistry) -> None:
    counts = Counter(i.asset_type for i in imported.list_instruments())
    assert counts == {AssetType.STOCK: 13, AssetType.ETF: 5, AssetType.INDEX: 6}


def test_index_and_etf_semantics(imported: InstrumentRegistry) -> None:
    for i in imported.list_instruments(asset_type=AssetType.INDEX):
        assert (i.value_unit, i.is_tradable, i.has_financial_statements) == (
            ValueUnit.INDEX_POINTS, False, False,
        )  # fmt: skip
        assert i.primary_exchange_mic is None
        assert imported.identifiers(i.instrument_id) == []
    for i in imported.list_instruments(asset_type=AssetType.ETF):
        assert (i.value_unit, i.is_tradable, i.has_financial_statements) == (
            ValueUnit.PRICE, True, False,
        )  # fmt: skip
    for i in imported.list_instruments(asset_type=AssetType.STOCK):
        assert i.has_financial_statements and i.is_tradable


def test_exchanges(imported: InstrumentRegistry) -> None:
    mic = {i.canonical_symbol: i.primary_exchange_mic for i in imported.list_instruments()}
    assert mic["BRK.B"] == "XNYS"
    assert {mic[s] for s in ("SPY", "DIA", "IWM")} == {"ARCX"}
    assert {mic[s] for s in ("SMH", "QQQ", "AAPL", "NVDA")} == {"XNAS"}


def test_vendor_mappings_and_verification(imported: InstrumentRegistry) -> None:
    spx = imported.get_live("SPX", AssetType.INDEX)
    assert imported.resolve("yfinance", "^GSPC") == spx
    brk = imported.get_live("BRK.B", AssetType.STOCK)
    assert imported.resolve("yfinance", "BRK-B") == brk
    assert imported.resolve("longbridge", "BRK.B.US") == brk
    ibkr = imported.active_mapping(brk.instrument_id, "ibkr")
    assert (
        ibkr is not None
        and ibkr.vendor_symbol == "BRK B"
        and ibkr.attributes == {"sec_type": "STK"}
    )

    rows = imported.session.execute(
        select(
            ref.SymbolMapping.source, ref.SymbolMapping.verification_status, func.count()
        ).group_by(ref.SymbolMapping.source, ref.SymbolMapping.verification_status)
    ).all()
    by_status = {(src, status): n for src, status, n in rows}
    assert by_status[("yfinance", VerificationStatus.VERIFIED)] == 24
    assert sum(n for (src, st), n in by_status.items() if st is VerificationStatus.VERIFIED) == 24
    assert by_status[("longbridge", VerificationStatus.UNKNOWN)] == 6  # index symbols
    assert by_status[("alpha_vantage", VerificationStatus.UNKNOWN)] == 6
    yf = imported.active_mapping(spx.instrument_id, "yfinance")
    assert (
        yf is not None
        and yf.verified_at is not None
        and yf.verified_at.date().isoformat() == "2026-11-07"
    )


def test_unknown_alpha_vantage_index_mapping_has_no_symbol(imported: InstrumentRegistry) -> None:
    sox = imported.get_live("SOX", AssetType.INDEX)
    av = imported.active_mapping(sox.instrument_id, "alpha_vantage")
    assert av is not None and av.vendor_symbol is None
    assert av.verification_status is VerificationStatus.UNKNOWN


def test_cik_identifiers(imported: InstrumentRegistry) -> None:
    aapl = imported.get_live("AAPL", AssetType.STOCK)
    assert imported.find_by_identifier(IdentifierType.CIK, "0000320193") == [aapl]
    assert (
        imported.identifiers(aapl.instrument_id)[0].verification_status
        is VerificationStatus.UNVERIFIED
    )


def test_etf_index_relations(imported: InstrumentRegistry) -> None:
    pairs = set()
    for etf in imported.list_instruments(asset_type=AssetType.ETF):
        for r in imported.relations(etf.instrument_id, RelationType.TRACKS):
            pairs.add(
                (etf.canonical_symbol, imported.get(r.related_instrument_id).canonical_symbol)
            )
    assert pairs == {("SPY", "SPX"), ("QQQ", "NDX"), ("DIA", "DJI"), ("IWM", "RUT")}
    spx = imported.get_live("SPX", AssetType.INDEX)
    trackers = imported.relations(spx.instrument_id, RelationType.TRACKS, incoming=True)
    assert [imported.get(r.instrument_id).canonical_symbol for r in trackers] == ["SPY"]


def test_watchlist(imported: InstrumentRegistry) -> None:
    core = imported.watchlist("core")
    assert len(core) == 24
    assert Counter(e.asset_type for e in core) == {
        AssetType.STOCK: 13,
        AssetType.ETF: 5,
        AssetType.INDEX: 6,
    }


def test_reimport_is_idempotent(imported: InstrumentRegistry, seed: SeedFile) -> None:
    again = import_seed(imported, seed)
    assert again.ok and again.created == []
    assert len(again.unchanged) == 24
    assert (
        again.mappings_added,
        again.identifiers_added,
        again.relations_added,
        again.watch_added,
    ) == (0, 0, 0, 0)
    assert len(imported.list_instruments()) == 24


def test_conflicting_existing_instrument_is_not_merged(
    imported: InstrumentRegistry, seed: SeedFile
) -> None:
    aapl = imported.get_live("AAPL", AssetType.STOCK)
    imported.update(aapl.instrument_id, name="Different Company Inc.")
    report = import_seed(imported, seed)
    assert not report.ok
    assert any("STOCK:AAPL" in c and "not merged" in c for c in report.conflicts)
    assert len(imported.find("AAPL")) == 1


def test_conflicting_vendor_symbol_reported(imported: InstrumentRegistry, seed: SeedFile) -> None:
    mu = imported.get_live("MU", AssetType.STOCK)
    imported.remap(
        mu.instrument_id, MappingSpec(source="fmp", vendor_symbol="MU-X"), date(2026, 1, 1)
    )
    report = import_seed(imported, seed)
    assert any("STOCK:MU fmp" in c for c in report.conflicts)


def test_new_instruments_need_no_model_change(imported: InstrumentRegistry) -> None:
    """Adding further stocks / ETFs / indices is data, not schema or code."""
    new_index = imported.register(
        InstrumentSpec(canonical_symbol="VIX", asset_type=AssetType.INDEX, currency="USD")
    )
    new_etf = imported.register(
        InstrumentSpec(
            canonical_symbol="SOXX",
            asset_type=AssetType.ETF,
            currency="USD",
            primary_exchange_mic="XNAS",
        )
    )
    imported.link(
        new_etf.instrument_id,
        imported.get_live("SOX", AssetType.INDEX).instrument_id,
        RelationType.TRACKS,
    )
    imported.watch("core", new_index.instrument_id)
    assert new_index.value_unit is ValueUnit.INDEX_POINTS and not new_index.is_tradable
    assert len(imported.watchlist("core")) == 25
