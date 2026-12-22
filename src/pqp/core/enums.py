"""Vendor-neutral enumerations shared by every layer.

Values are persisted as text (with CHECK constraints), so never rename an existing value;
add new members instead.
"""

from datetime import timedelta
from enum import StrEnum


class AssetType(StrEnum):
    STOCK = "STOCK"
    ETF = "ETF"
    INDEX = "INDEX"
    # Reserved: registry and schema accept them; no provider supports them yet.
    OPTION = "OPTION"
    FUTURE = "FUTURE"


class ValueUnit(StrEnum):
    """What a price-like number means for an instrument."""

    PRICE = "PRICE"  # currency per share / contract
    INDEX_POINTS = "INDEX_POINTS"  # calculated level, not a tradable price


class InstrumentStatus(StrEnum):
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    DELISTED = "DELISTED"


class MarketSession(StrEnum):
    PRE = "PRE"
    REGULAR = "REGULAR"
    POST = "POST"
    OVERNIGHT = "OVERNIGHT"
    CLOSED = "CLOSED"


class Interval(StrEnum):
    M1 = "1m"
    M5 = "5m"
    M15 = "15m"
    H1 = "1h"
    D1 = "1d"
    W1 = "1w"
    MO1 = "1mo"

    @property
    def is_intraday(self) -> bool:
        return self in _INTRADAY

    @property
    def duration(self) -> timedelta:
        """Fixed length of an intraday bar. Undefined for daily and longer."""
        try:
            return _INTRADAY[self]
        except KeyError:
            raise ValueError(f"{self.value} bars have no fixed duration") from None


_INTRADAY = {
    Interval.M1: timedelta(minutes=1),
    Interval.M5: timedelta(minutes=5),
    Interval.M15: timedelta(minutes=15),
    Interval.H1: timedelta(hours=1),
}


class PriceAdjustment(StrEnum):
    """How a vendor's prices were adjusted. Raw (NONE) is the canonical stored form."""

    NONE = "NONE"
    SPLIT = "SPLIT"
    SPLIT_DIVIDEND = "SPLIT_DIVIDEND"


class QualityStatus(StrEnum):
    UNCHECKED = "UNCHECKED"
    VALID = "VALID"
    SUSPECT = "SUSPECT"
    INVALID = "INVALID"


class DataCategory(StrEnum):
    QUOTE = "QUOTE"
    BAR = "BAR"
    FUNDAMENTAL = "FUNDAMENTAL"
    FILING = "FILING"
    MACRO = "MACRO"
    CORPORATE_ACTION = "CORPORATE_ACTION"


class SourceKind(StrEnum):
    BROKER = "BROKER"
    VENDOR = "VENDOR"
    GOVERNMENT = "GOVERNMENT"
    INTERNAL = "INTERNAL"


class ProviderState(StrEnum):
    OK = "OK"
    MISSING_CREDENTIALS = "MISSING_CREDENTIALS"
    NO_PERMISSION = "NO_PERMISSION"
    RATE_LIMITED = "RATE_LIMITED"
    UNREACHABLE = "UNREACHABLE"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    ERROR = "ERROR"


class CheckType(StrEnum):
    MISSING = "MISSING"
    DUPLICATE = "DUPLICATE"
    PRICE_ANOMALY = "PRICE_ANOMALY"
    TIMESTAMP = "TIMESTAMP"
    LATENCY = "LATENCY"
    CROSS_SOURCE = "CROSS_SOURCE"
    CONNECTION = "CONNECTION"


class Severity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class CorporateActionType(StrEnum):
    SPLIT = "SPLIT"
    CASH_DIVIDEND = "CASH_DIVIDEND"
    STOCK_DIVIDEND = "STOCK_DIVIDEND"
    SPINOFF = "SPINOFF"
    SYMBOL_CHANGE = "SYMBOL_CHANGE"


class FiscalPeriod(StrEnum):
    Q1 = "Q1"
    Q2 = "Q2"
    Q3 = "Q3"
    Q4 = "Q4"
    H1 = "H1"
    H2 = "H2"
    FY = "FY"
    TTM = "TTM"


class StatementType(StrEnum):
    INCOME = "INCOME"
    BALANCE = "BALANCE"
    CASHFLOW = "CASHFLOW"
    OTHER = "OTHER"


class VerificationStatus(StrEnum):
    """State of a vendor symbol mapping. Only VERIFIED was confirmed by a real API call."""

    VERIFIED = "VERIFIED"
    UNVERIFIED = "UNVERIFIED"  # documented format, never checked
    UNKNOWN = "UNKNOWN"  # symbol or coverage not known; vendor_symbol may be NULL
    FAILED = "FAILED"  # checked against the API and rejected


class IdentifierType(StrEnum):
    """Vendor-neutral identifiers. Used to decide identity instead of ticker symbols."""

    ISIN = "ISIN"
    CUSIP = "CUSIP"
    FIGI = "FIGI"
    COMPOSITE_FIGI = "COMPOSITE_FIGI"
    SHARE_CLASS_FIGI = "SHARE_CLASS_FIGI"
    LEI = "LEI"  # issuer level
    CIK = "CIK"  # SEC issuer level (shared by share classes, e.g. GOOG / GOOGL)


class RelationType(StrEnum):
    TRACKS = "TRACKS"  # ETF -> index it is designed to track
    UNDERLYING = "UNDERLYING"  # option / future -> underlying instrument
    CONSTITUENT_OF = "CONSTITUENT_OF"  # stock -> index membership
    SHARE_CLASS_OF = "SHARE_CLASS_OF"  # e.g. GOOG -> GOOGL
    SUCCESSOR_OF = "SUCCESSOR_OF"  # new instrument replacing an old one (merger, re-domicile)


class OptionRight(StrEnum):
    CALL = "CALL"
    PUT = "PUT"


class RegistryAction(StrEnum):
    CREATE = "CREATE"
    UPDATE = "UPDATE"
    DELETE = "DELETE"
    RENAME = "RENAME"
    DELIST = "DELIST"
    RELIST = "RELIST"
    MAP = "MAP"
    UNMAP = "UNMAP"
    VERIFY = "VERIFY"
    LINK = "LINK"
    UNLINK = "UNLINK"
    WATCH = "WATCH"
    UNWATCH = "UNWATCH"


class Purpose(StrEnum):
    SIGNAL = "SIGNAL"  # formal strategy signals (and later live trading)
    BACKTEST = "BACKTEST"  # official backtest results
    RESEARCH = "RESEARCH"  # exploratory work; may opt into quarantined data
    INTRADAY_RESEARCH = "INTRADAY_RESEARCH"  # research that may use forming (non-final) bars
    DISPLAY = "DISPLAY"  # dashboards; everything, with badges


class Admission(StrEnum):
    ADMITTED = "ADMITTED"
    ADMITTED_REVIEWED = "ADMITTED_REVIEWED"
    QUARANTINED = "QUARANTINED"
    PROVISIONAL = "PROVISIONAL"
    REJECTED = "REJECTED"


class ReviewDecision(StrEnum):
    CONFIRMED_REAL = "CONFIRMED_REAL"
    CONFIRMED_ERROR = "CONFIRMED_ERROR"
    NEEDS_SECOND_SOURCE = "NEEDS_SECOND_SOURCE"


class EvidenceType(StrEnum):
    SECOND_SOURCE = "SECOND_SOURCE"
    REGULATORY_FILING = "REGULATORY_FILING"
    PRESS_RELEASE = "PRESS_RELEASE"
    VENDOR_CORRECTION = "VENDOR_CORRECTION"
    MANUAL_NOTE = "MANUAL_NOTE"


class MaintenanceOperation(StrEnum):
    APPLY_ADJUSTED_STATUS = "APPLY_ADJUSTED_STATUS"
    ROLLBACK_ADJUSTED_STATUS = "ROLLBACK_ADJUSTED_STATUS"
