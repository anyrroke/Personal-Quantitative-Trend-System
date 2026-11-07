import pytest
from pydantic import ValidationError

from pqp.core.asset_profiles import TRADED_QUOTE_FIELDS, profile_for
from pqp.core.enums import AssetType, ValueUnit
from pqp.core.models import InstrumentSpec


@pytest.mark.parametrize("asset_type", list(AssetType))
def test_every_asset_type_has_a_profile(asset_type: AssetType) -> None:
    assert profile_for(asset_type).asset_type is asset_type


def test_index_profile() -> None:
    p = profile_for(AssetType.INDEX)
    assert not p.tradable
    assert p.value_unit is ValueUnit.INDEX_POINTS
    assert not p.has_financial_statements  # no PE / EPS / statements
    assert not p.has_corporate_actions
    assert not (p.expects_volume or p.expects_bid_ask or p.expects_trades or p.expects_order_book)
    assert not TRADED_QUOTE_FIELDS & p.expected_quote_fields


def test_etf_is_not_an_index() -> None:
    etf, index = profile_for(AssetType.ETF), profile_for(AssetType.INDEX)
    assert etf.tradable and not index.tradable
    assert etf.value_unit is ValueUnit.PRICE
    assert etf.expects_bid_ask and etf.has_corporate_actions
    assert not etf.has_financial_statements  # a fund, not an operating company


def test_stock_profile() -> None:
    p = profile_for(AssetType.STOCK)
    assert p.tradable and p.has_financial_statements and p.has_corporate_actions
    assert p.expected_quote_fields >= TRADED_QUOTE_FIELDS


@pytest.mark.parametrize("asset_type", [AssetType.OPTION, AssetType.FUTURE])
def test_derivatives_reserved(asset_type: AssetType) -> None:
    p = profile_for(asset_type)
    assert p.has_expiry and p.tradable and not p.has_financial_statements


def test_spec_takes_profile_defaults() -> None:
    spec = InstrumentSpec(canonical_symbol="spx", asset_type=AssetType.INDEX, currency="usd")
    resolved = spec.with_profile_defaults()
    assert resolved.canonical_symbol == "SPX" and resolved.currency == "USD"
    assert resolved.value_unit is ValueUnit.INDEX_POINTS
    assert resolved.is_tradable is False and resolved.has_financial_statements is False


def test_spec_explicit_values_override_profile() -> None:
    spec = InstrumentSpec(
        canonical_symbol="X", asset_type=AssetType.STOCK, currency="USD", is_tradable=False
    ).with_profile_defaults()
    assert spec.is_tradable is False and spec.has_financial_statements is True


@pytest.mark.parametrize("symbol", ["^GSPC", "BRK B", "", "A" * 33, "brk/b"])
def test_canonical_symbol_rejects_vendor_formats(symbol: str) -> None:
    with pytest.raises(ValidationError):
        InstrumentSpec(canonical_symbol=symbol, asset_type=AssetType.STOCK, currency="USD")


def test_canonical_symbol_allows_share_class_dot() -> None:
    assert InstrumentSpec(canonical_symbol="BRK.B", asset_type="STOCK", currency="USD")  # type: ignore[arg-type]
