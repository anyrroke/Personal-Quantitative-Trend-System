"""Instrument Registry against PostgreSQL (TEST_DATABASE_URL, rolled back per test).

Instruments here are fictitious ("ZZ*" symbols) and exist only inside the test transaction.
"""

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from pqp.core.enums import (
    AssetType,
    IdentifierType,
    InstrumentStatus,
    RegistryAction,
    RelationType,
    ValueUnit,
    VerificationStatus,
)
from pqp.core.models import InstrumentSpec, MappingSpec
from pqp.instruments import InstrumentNotFoundError, InstrumentRegistry, RegistryConflictError
from pqp.instruments.registry import OPEN_START, RegistryError
from pqp.storage.models import ref

pytestmark = pytest.mark.integration

D1, D2, D3 = date(2020, 1, 1), date(2022, 6, 1), date(2024, 3, 1)


@pytest.fixture
def reg(session: Session) -> InstrumentRegistry:
    return InstrumentRegistry(session, actor="pytest")


def spec(
    symbol: str = "ZZA", asset_type: AssetType = AssetType.STOCK, **kw: object
) -> InstrumentSpec:
    return InstrumentSpec(canonical_symbol=symbol, asset_type=asset_type, currency="USD", **kw)  # type: ignore[arg-type]


def events(reg: InstrumentRegistry, instrument_id: int) -> list[RegistryAction]:
    return list(
        reg.session.scalars(
            select(ref.RegistryEvent.action)
            .where(ref.RegistryEvent.instrument_id == instrument_id)
            .order_by(ref.RegistryEvent.event_id)
        )
    )


# ---- CRUD ------------------------------------------------------------------------------------


def test_register_and_get(reg: InstrumentRegistry) -> None:
    i = reg.register(spec("zza", name="ZZ Alpha", primary_exchange_mic="XNAS"))
    assert i.instrument_id > 0 and i.canonical_symbol == "ZZA"
    assert i.status is InstrumentStatus.ACTIVE and i.is_live
    assert (i.value_unit, i.is_tradable, i.has_financial_statements) == (
        ValueUnit.PRICE,
        True,
        True,
    )
    assert reg.get(i.instrument_id) == i
    assert reg.get_live("ZZA", AssetType.STOCK).instrument_id == i.instrument_id
    assert [s.canonical_symbol for s in reg.symbol_history(i.instrument_id)] == ["ZZA"]
    assert len(reg.listing_history(i.instrument_id)) == 1
    assert events(reg, i.instrument_id) == [RegistryAction.CREATE]


def test_index_registered_with_index_semantics(reg: InstrumentRegistry) -> None:
    i = reg.register(spec("ZZIDX", AssetType.INDEX))
    assert i.value_unit is ValueUnit.INDEX_POINTS
    assert not i.is_tradable and not i.has_financial_statements
    assert i.primary_exchange_mic is None


def test_get_unknown_raises(reg: InstrumentRegistry) -> None:
    with pytest.raises(InstrumentNotFoundError):
        reg.get(999_999_999)
    with pytest.raises(InstrumentNotFoundError):
        reg.get_live("ZZNONE", AssetType.STOCK)


def test_duplicate_live_symbol_same_type_rejected(reg: InstrumentRegistry) -> None:
    reg.register(spec("ZZA"))
    with pytest.raises(RegistryConflictError, match="already exists"):
        reg.register(spec("ZZA"))


def test_same_symbol_different_asset_types_coexist(reg: InstrumentRegistry) -> None:
    stock = reg.register(spec("ZZX", AssetType.STOCK))
    index = reg.register(spec("ZZX", AssetType.INDEX))
    etf = reg.register(spec("ZZX", AssetType.ETF))
    assert len({stock.instrument_id, index.instrument_id, etf.instrument_id}) == 3
    found = reg.find("ZZX")
    assert {i.asset_type for i in found} == {AssetType.STOCK, AssetType.INDEX, AssetType.ETF}
    assert reg.find("ZZX", asset_type=AssetType.INDEX) == [index]


def test_list_filters(reg: InstrumentRegistry) -> None:
    a = reg.register(spec("ZZA"))
    b = reg.register(spec("ZZB", AssetType.ETF))
    reg.delist(a.instrument_id, D3, "test")
    etfs = reg.list_instruments(asset_type=AssetType.ETF)
    assert b.instrument_id in {i.instrument_id for i in etfs}
    assert a.instrument_id not in {i.instrument_id for i in reg.list_instruments()}
    assert a.instrument_id in {i.instrument_id for i in reg.list_instruments(include_delisted=True)}


def test_update_descriptive_fields_only(reg: InstrumentRegistry) -> None:
    i = reg.register(spec("ZZA", name="Old"))
    updated = reg.update(i.instrument_id, name="New", attributes={"sector": "test"})
    assert updated.name == "New" and updated.attributes == {"sector": "test"}
    assert updated.updated_at >= i.updated_at
    with pytest.raises(RegistryError, match="not updatable"):
        reg.update(i.instrument_id, canonical_symbol="ZZB")
    with pytest.raises(RegistryError, match="not updatable"):
        reg.update(i.instrument_id, asset_type=AssetType.ETF)
    assert events(reg, i.instrument_id) == [RegistryAction.CREATE, RegistryAction.UPDATE]


def test_delete_unreferenced_instrument(reg: InstrumentRegistry) -> None:
    i = reg.register(spec("ZZA"))
    reg.add_mapping(i.instrument_id, MappingSpec(source="yfinance", vendor_symbol="ZZA"))
    reg.delete(i.instrument_id, reason="created by mistake")
    with pytest.raises(InstrumentNotFoundError):
        reg.get(i.instrument_id)
    # The audit trail survives the deletion.
    assert events(reg, i.instrument_id)[-1] is RegistryAction.DELETE


def test_delete_refused_when_market_data_exists(reg: InstrumentRegistry) -> None:
    i = reg.register(spec("ZZA"))
    now = datetime.now(UTC)
    reg.session.execute(
        text(
            "INSERT INTO md.quotes (instrument_id, source, source_ts, received_at) "
            "VALUES (:i, 'internal', :t, :t)"
        ),
        {"i": i.instrument_id, "t": now},
    )
    with pytest.raises(RegistryConflictError, match="delist it instead"):
        reg.delete(i.instrument_id, reason="test")
    assert reg.get(i.instrument_id).instrument_id == i.instrument_id


# ---- vendor mappings -------------------------------------------------------------------------


def test_mappings_are_per_source_and_resolvable(reg: InstrumentRegistry) -> None:
    i = reg.register(spec("ZZB.B"))
    reg.add_mapping(
        i.instrument_id,
        MappingSpec(
            source="yfinance",
            vendor_symbol="ZZB-B",
            verification_status=VerificationStatus.VERIFIED,
        ),
    )
    reg.add_mapping(i.instrument_id, MappingSpec(source="longbridge", vendor_symbol="ZZB.B.US"))
    assert reg.resolve("yfinance", "ZZB-B") == reg.get(i.instrument_id)
    assert reg.resolve("longbridge", "ZZB.B.US") == reg.get(i.instrument_id)
    assert reg.resolve("yfinance", "ZZB.B.US") is None  # vendor symbols are per source
    yf = reg.active_mapping(i.instrument_id, "yfinance")
    assert yf is not None and yf.verified_at is not None
    lb = reg.active_mapping(i.instrument_id, "longbridge")
    assert lb is not None and lb.verification_status is VerificationStatus.UNVERIFIED
    assert lb.verified_at is None and lb.valid_from == OPEN_START


def test_one_active_mapping_per_instrument_and_source(reg: InstrumentRegistry) -> None:
    i = reg.register(spec("ZZA"))
    reg.add_mapping(i.instrument_id, MappingSpec(source="yfinance", vendor_symbol="ZZA"))
    with pytest.raises(RegistryConflictError, match="ex_symbol_mappings_instrument_period"):
        reg.add_mapping(i.instrument_id, MappingSpec(source="yfinance", vendor_symbol="ZZA2"))


def test_vendor_symbol_cannot_point_to_two_instruments(reg: InstrumentRegistry) -> None:
    a, b = reg.register(spec("ZZA")), reg.register(spec("ZZB"))
    reg.add_mapping(a.instrument_id, MappingSpec(source="fmp", vendor_symbol="ZZSAME"))
    with pytest.raises(RegistryConflictError, match="ex_symbol_mappings_vendor_symbol_period"):
        reg.add_mapping(b.instrument_id, MappingSpec(source="fmp", vendor_symbol="ZZSAME"))


def test_mapping_validity_periods(reg: InstrumentRegistry) -> None:
    i = reg.register(spec("ZZA"))
    first = reg.add_mapping(
        i.instrument_id, MappingSpec(source="fmp", vendor_symbol="ZZOLD", valid_from=D1)
    )
    second = reg.remap(i.instrument_id, MappingSpec(source="fmp", vendor_symbol="ZZNEW"), D2)
    history = reg.mappings(i.instrument_id, source="fmp")
    assert [(m.vendor_symbol, m.valid_from, m.valid_to) for m in history] == [
        ("ZZOLD", D1, D2),
        ("ZZNEW", D2, None),
    ]
    assert first.mapping_id != second.mapping_id
    # Half-open [valid_from, valid_to)
    assert reg.resolve("fmp", "ZZOLD", D2 - timedelta(days=1)) is not None
    assert reg.resolve("fmp", "ZZOLD", D2) is None
    assert reg.resolve("fmp", "ZZNEW", D2) is not None
    assert reg.resolve("fmp", "ZZOLD", date(2019, 12, 31)) is None
    assert reg.mappings(i.instrument_id, as_of=D1)[0].vendor_symbol == "ZZOLD"


def test_released_vendor_symbol_can_be_reused_by_another_instrument(
    reg: InstrumentRegistry,
) -> None:
    a, b = reg.register(spec("ZZA")), reg.register(spec("ZZB"))
    m = reg.add_mapping(
        a.instrument_id, MappingSpec(source="fmp", vendor_symbol="ZZT", valid_from=D1)
    )
    reg.close_mapping(m.mapping_id, D2)
    reg.add_mapping(b.instrument_id, MappingSpec(source="fmp", vendor_symbol="ZZT", valid_from=D2))
    assert reg.resolve("fmp", "ZZT", D1).instrument_id == a.instrument_id  # type: ignore[union-attr]
    assert reg.resolve("fmp", "ZZT", D3).instrument_id == b.instrument_id  # type: ignore[union-attr]


def test_overlapping_reuse_rejected(reg: InstrumentRegistry) -> None:
    a, b = reg.register(spec("ZZA")), reg.register(spec("ZZB"))
    m = reg.add_mapping(
        a.instrument_id, MappingSpec(source="fmp", vendor_symbol="ZZT", valid_from=D1)
    )
    reg.close_mapping(m.mapping_id, D3)
    with pytest.raises(RegistryConflictError):
        reg.add_mapping(
            b.instrument_id, MappingSpec(source="fmp", vendor_symbol="ZZT", valid_from=D2)
        )


def test_unknown_mapping_may_have_no_symbol(reg: InstrumentRegistry) -> None:
    i = reg.register(spec("ZZIDX", AssetType.INDEX))
    m = reg.add_mapping(
        i.instrument_id,
        MappingSpec(source="alpha_vantage", verification_status=VerificationStatus.UNKNOWN),
    )
    assert m.vendor_symbol is None
    with pytest.raises(RegistryConflictError, match="symbol_known"):
        reg.add_mapping(i.instrument_id, MappingSpec(source="fmp", vendor_symbol=None))


def test_verification_status_change_is_audited(reg: InstrumentRegistry) -> None:
    i = reg.register(spec("ZZA"))
    m = reg.add_mapping(i.instrument_id, MappingSpec(source="longbridge", vendor_symbol="ZZA.US"))
    verified = reg.set_verification(m.mapping_id, VerificationStatus.VERIFIED, note="api ok")
    assert verified.verification_status is VerificationStatus.VERIFIED
    assert verified.verified_at is not None and verified.verification_note == "api ok"
    failed = reg.set_verification(m.mapping_id, VerificationStatus.FAILED, note="404")
    assert failed.verified_at is None
    assert events(reg, i.instrument_id) == [
        RegistryAction.CREATE, RegistryAction.MAP, RegistryAction.VERIFY, RegistryAction.VERIFY,
    ]  # fmt: skip


def test_mapping_attributes_kept(reg: InstrumentRegistry) -> None:
    i = reg.register(spec("ZZIDX", AssetType.INDEX))
    m = reg.add_mapping(
        i.instrument_id,
        MappingSpec(source="ibkr", vendor_symbol="ZZIDX", attributes={"sec_type": "IND"}),
    )
    assert m.attributes == {"sec_type": "IND"}


# ---- lifecycle: delist / relist / rename -------------------------------------------------------


def test_delist_closes_mappings_and_keeps_history(reg: InstrumentRegistry) -> None:
    i = reg.register(spec("ZZA"))
    reg.add_mapping(i.instrument_id, MappingSpec(source="yfinance", vendor_symbol="ZZA"))
    delisted = reg.delist(i.instrument_id, D3, reason="acquired")
    assert delisted.status is InstrumentStatus.DELISTED and delisted.delisted_on == D3
    assert reg.mappings(i.instrument_id)[0].valid_to == D3
    assert reg.resolve("yfinance", "ZZA", D3) is None
    assert reg.resolve("yfinance", "ZZA", D2).instrument_id == i.instrument_id  # type: ignore[union-attr]
    period = reg.listing_history(i.instrument_id)[-1]
    assert (period.delisted_on, period.delisting_reason) == (D3, "acquired")
    with pytest.raises(RegistryConflictError, match="already delisted"):
        reg.delist(i.instrument_id, D3, reason="again")


def test_ticker_reuse_after_delisting_is_a_new_instrument(reg: InstrumentRegistry) -> None:
    old = reg.register(spec("ZZA", name="Old Co"))
    reg.delist(old.instrument_id, D2, reason="bankrupt")
    new = reg.register(spec("ZZA", name="New Co"))
    assert new.instrument_id != old.instrument_id
    assert [i.instrument_id for i in reg.find("ZZA")] == [new.instrument_id]
    assert {i.instrument_id for i in reg.find("ZZA", include_delisted=True)} == {
        old.instrument_id,
        new.instrument_id,
    }


def test_relist_keeps_instrument_id(reg: InstrumentRegistry) -> None:
    i = reg.register(spec("ZZA", primary_exchange_mic="XNAS", listed_on=D1))
    reg.delist(i.instrument_id, D2, reason="went private")
    relisted = reg.relist(i.instrument_id, D3, primary_exchange_mic="XNYS")
    assert relisted.instrument_id == i.instrument_id
    assert relisted.status is InstrumentStatus.ACTIVE and relisted.delisted_on is None
    assert relisted.primary_exchange_mic == "XNYS"
    periods = reg.listing_history(i.instrument_id)
    assert [(p.primary_exchange_mic, p.listed_on, p.delisted_on) for p in periods] == [
        ("XNAS", D1, D2),
        ("XNYS", D3, None),
    ]
    assert events(reg, i.instrument_id)[-2:] == [RegistryAction.DELIST, RegistryAction.RELIST]


def test_relist_blocked_when_symbol_taken(reg: InstrumentRegistry) -> None:
    old = reg.register(spec("ZZA"))
    reg.delist(old.instrument_id, D2, reason="x")
    reg.register(spec("ZZA"))
    with pytest.raises(RegistryConflictError, match="rename one of them"):
        reg.relist(old.instrument_id, D3)


def test_relist_requires_delisted(reg: InstrumentRegistry) -> None:
    i = reg.register(spec("ZZA"))
    with pytest.raises(RegistryConflictError, match="not delisted"):
        reg.relist(i.instrument_id, D3)


def test_rename_keeps_identity_and_history(reg: InstrumentRegistry) -> None:
    i = reg.register(spec("ZZOLD", listed_on=D1))
    renamed = reg.rename(i.instrument_id, "zznew", D2)
    assert renamed.instrument_id == i.instrument_id and renamed.canonical_symbol == "ZZNEW"
    assert [
        (s.canonical_symbol, s.valid_from, s.valid_to) for s in reg.symbol_history(i.instrument_id)
    ] == [
        ("ZZOLD", D1, D2),
        ("ZZNEW", D2, None),
    ]
    assert [x.instrument_id for x in reg.find_as_of("ZZOLD", D1)] == [i.instrument_id]
    assert reg.find_as_of("ZZOLD", D3) == []
    assert reg.find("ZZOLD") == []
    with pytest.raises(RegistryConflictError, match="must be after"):
        reg.rename(i.instrument_id, "ZZNEWER", D1)


def test_rename_to_taken_symbol_rejected(reg: InstrumentRegistry) -> None:
    a = reg.register(spec("ZZA"))
    reg.register(spec("ZZB"))
    with pytest.raises(RegistryConflictError, match="already used"):
        reg.rename(a.instrument_id, "ZZB", D3)


# ---- identifiers -------------------------------------------------------------------------------


def test_issuer_identifier_shared_by_share_classes(reg: InstrumentRegistry) -> None:
    a, c = reg.register(spec("ZZCA")), reg.register(spec("ZZCC"))
    reg.add_identifier(a.instrument_id, IdentifierType.CIK, "0000000001")
    reg.add_identifier(c.instrument_id, IdentifierType.CIK, "0000000001")
    found = reg.find_by_identifier(IdentifierType.CIK, "0000000001")
    assert {i.instrument_id for i in found} == {a.instrument_id, c.instrument_id}


def test_instrument_level_identifier_is_unique(reg: InstrumentRegistry) -> None:
    a, b = reg.register(spec("ZZA")), reg.register(spec("ZZB"))
    reg.add_identifier(a.instrument_id, IdentifierType.ISIN, "ZZ0000000001")
    with pytest.raises(RegistryConflictError, match="ex_instrument_identifiers_value_period"):
        reg.add_identifier(b.instrument_id, IdentifierType.ISIN, "ZZ0000000001")
    with pytest.raises(RegistryConflictError, match="ex_instrument_identifiers_instrument_period"):
        reg.add_identifier(a.instrument_id, IdentifierType.ISIN, "ZZ0000000002")


# ---- relations ---------------------------------------------------------------------------------


def test_etf_tracks_index(reg: InstrumentRegistry) -> None:
    etf = reg.register(spec("ZZETF", AssetType.ETF))
    index = reg.register(spec("ZZIDX", AssetType.INDEX))
    rel = reg.link(etf.instrument_id, index.instrument_id, RelationType.TRACKS)
    assert [r.related_instrument_id for r in reg.relations(etf.instrument_id)] == [
        index.instrument_id
    ]
    incoming = reg.relations(index.instrument_id, RelationType.TRACKS, incoming=True)
    assert [r.instrument_id for r in incoming] == [etf.instrument_id]
    with pytest.raises(RegistryConflictError):
        reg.link(etf.instrument_id, index.instrument_id, RelationType.TRACKS)  # duplicate
    reg.unlink(rel.relation_id, D3)
    assert reg.relations(etf.instrument_id) == []


@pytest.mark.parametrize(
    ("src", "dst"),
    [
        (AssetType.STOCK, AssetType.INDEX),  # stocks do not "track"
        (AssetType.INDEX, AssetType.ETF),  # wrong direction
        (AssetType.ETF, AssetType.ETF),  # ETF tracks an index, not another ETF
    ],
)
def test_tracks_rules(reg: InstrumentRegistry, src: AssetType, dst: AssetType) -> None:
    a, b = reg.register(spec("ZZA", src)), reg.register(spec("ZZB", dst))
    with pytest.raises(RegistryConflictError, match="not allowed"):
        reg.link(a.instrument_id, b.instrument_id, RelationType.TRACKS)


def test_option_underlying_reserved(reg: InstrumentRegistry) -> None:
    stock = reg.register(spec("ZZA"))
    option = reg.register(spec("ZZA261218C00100000", AssetType.OPTION))
    assert option.has_financial_statements is False and option.is_tradable
    reg.link(option.instrument_id, stock.instrument_id, RelationType.UNDERLYING)
    reg.session.add(
        ref.DerivativeContract(
            instrument_id=option.instrument_id, underlying_instrument_id=stock.instrument_id,
            expiry_date=date(2026, 12, 18), option_right="CALL", multiplier=100,
        )
    )  # fmt: skip
    reg.session.flush()


# ---- watchlists ----------------------------------------------------------------------------------


def test_watchlist_add_remove_history(reg: InstrumentRegistry) -> None:
    a, b = reg.register(spec("ZZA")), reg.register(spec("ZZB", AssetType.INDEX))
    reg.ensure_watchlist("zztest", "test list")
    assert reg.watch("zztest", a.instrument_id)
    assert not reg.watch("zztest", a.instrument_id)  # idempotent
    assert reg.watch("zztest", b.instrument_id)
    assert {e.canonical_symbol for e in reg.watchlist("zztest")} == {"ZZA", "ZZB"}

    reg.unwatch("zztest", a.instrument_id, reason="no longer relevant")
    assert [e.canonical_symbol for e in reg.watchlist("zztest")] == ["ZZB"]
    with pytest.raises(RegistryConflictError, match="not in"):
        reg.unwatch("zztest", a.instrument_id, reason="again")

    reg.watch("zztest", a.instrument_id, note="back")
    history = reg.watchlist_history("zztest")
    rows_a = [e for e in history if e.instrument_id == a.instrument_id]
    assert len(rows_a) == 2
    assert rows_a[0].removed_at is not None and rows_a[0].removal_reason == "no longer relevant"
    assert rows_a[1].removed_at is None and rows_a[1].note == "back"


def test_watchlist_as_of(reg: InstrumentRegistry) -> None:
    a = reg.register(spec("ZZA"))
    reg.ensure_watchlist("zztest")
    reg.watch("zztest", a.instrument_id)
    member = reg.session.scalar(
        select(ref.WatchlistMember).where(ref.WatchlistMember.instrument_id == a.instrument_id)
    )
    assert member is not None
    # Back-date the membership so as-of queries are unambiguous within one transaction.
    member.added_at = datetime(2026, 1, 1, tzinfo=UTC)
    member.removed_at = datetime(2026, 6, 1, tzinfo=UTC)
    reg.session.flush()
    assert reg.watchlist("zztest", as_of=datetime(2025, 12, 31, tzinfo=UTC)) == []
    assert len(reg.watchlist("zztest", as_of=datetime(2026, 3, 1, tzinfo=UTC))) == 1
    assert reg.watchlist("zztest", as_of=datetime(2026, 6, 1, tzinfo=UTC)) == []


def test_delisting_removes_from_watchlists(reg: InstrumentRegistry) -> None:
    a = reg.register(spec("ZZA"))
    reg.ensure_watchlist("zztest")
    reg.watch("zztest", a.instrument_id)
    reg.delist(a.instrument_id, D3, reason="merged")
    assert reg.watchlist("zztest") == []
    assert reg.watchlist_history("zztest")[0].removal_reason == "delisted: merged"
    with pytest.raises(RegistryConflictError, match="delisted"):
        reg.watch("zztest", a.instrument_id)


def test_unknown_watchlist(reg: InstrumentRegistry) -> None:
    a = reg.register(spec("ZZA"))
    with pytest.raises(RegistryError, match="does not exist"):
        reg.watch("zz-missing", a.instrument_id)


# ---- audit ------------------------------------------------------------------------------------


def test_registry_events_are_append_only(reg: InstrumentRegistry) -> None:
    i = reg.register(spec("ZZA"))
    reg.session.flush()
    savepoint = reg.session.begin_nested()
    with pytest.raises(DBAPIError, match="append-only"):
        reg.session.execute(
            text("DELETE FROM ref.registry_events WHERE instrument_id = :i"), {"i": i.instrument_id}
        )
    savepoint.rollback()
    event = reg.session.scalar(
        select(ref.RegistryEvent).where(ref.RegistryEvent.instrument_id == i.instrument_id)
    )
    assert event is not None and event.actor == "pytest" and event.after is not None
    assert event.after["canonical_symbol"] == "ZZA"
