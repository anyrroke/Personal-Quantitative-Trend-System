"""What each asset type can and cannot have.

Quality checks, fundamentals, valuation and execution code must consult these profiles
instead of assuming every instrument behaves like a common stock. Profiles are defaults;
per-instrument facts (is_tradable, value_unit, has_financial_statements) are stored on
ref.instruments, initialised from here, and may be overridden for exceptions.
"""

from dataclasses import dataclass

from pqp.core.enums import AssetType, ValueUnit

# Quote fields that only make sense when a market actually trades the instrument.
TRADED_QUOTE_FIELDS = frozenset({"bid", "bid_size", "ask", "ask_size", "volume", "turnover"})
LEVEL_QUOTE_FIELDS = frozenset(
    {"last_price", "open", "high", "low", "prev_close", "change", "change_pct"}
)


@dataclass(frozen=True, slots=True)
class AssetProfile:
    asset_type: AssetType
    tradable: bool
    value_unit: ValueUnit
    has_financial_statements: bool  # issuer files company financials (PE / EPS are meaningful)
    has_corporate_actions: bool  # splits / dividends affect its own price history
    expects_volume: bool
    expects_bid_ask: bool
    expects_trades: bool
    expects_order_book: bool
    has_extended_hours: bool
    has_expiry: bool

    @property
    def expected_quote_fields(self) -> frozenset[str]:
        """Quote fields a complete feed should populate for this asset type."""
        return LEVEL_QUOTE_FIELDS | (TRADED_QUOTE_FIELDS if self.expects_bid_ask else frozenset())


_PROFILES = {
    AssetType.STOCK: AssetProfile(
        AssetType.STOCK, tradable=True, value_unit=ValueUnit.PRICE,
        has_financial_statements=True, has_corporate_actions=True, expects_volume=True,
        expects_bid_ask=True, expects_trades=True, expects_order_book=True,
        has_extended_hours=True, has_expiry=False,
    ),
    AssetType.ETF: AssetProfile(
        AssetType.ETF, tradable=True, value_unit=ValueUnit.PRICE,
        # A fund, not an operating company: no income statement / EPS of its own.
        has_financial_statements=False, has_corporate_actions=True, expects_volume=True,
        expects_bid_ask=True, expects_trades=True, expects_order_book=True,
        has_extended_hours=True, has_expiry=False,
    ),
    AssetType.INDEX: AssetProfile(
        AssetType.INDEX, tradable=False, value_unit=ValueUnit.INDEX_POINTS,
        has_financial_statements=False, has_corporate_actions=False, expects_volume=False,
        expects_bid_ask=False, expects_trades=False, expects_order_book=False,
        has_extended_hours=False, has_expiry=False,
    ),
    AssetType.OPTION: AssetProfile(
        AssetType.OPTION, tradable=True, value_unit=ValueUnit.PRICE,
        has_financial_statements=False, has_corporate_actions=False, expects_volume=True,
        expects_bid_ask=True, expects_trades=True, expects_order_book=True,
        has_extended_hours=False, has_expiry=True,
    ),
    AssetType.FUTURE: AssetProfile(
        AssetType.FUTURE, tradable=True, value_unit=ValueUnit.PRICE,
        has_financial_statements=False, has_corporate_actions=False, expects_volume=True,
        expects_bid_ask=True, expects_trades=True, expects_order_book=True,
        has_extended_hours=True, has_expiry=True,
    ),
}  # fmt: skip


def profile_for(asset_type: AssetType) -> AssetProfile:
    return _PROFILES[asset_type]
