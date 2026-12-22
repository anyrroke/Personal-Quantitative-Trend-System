"""Real YahooFinanceProvider wired to a scripted fake yfinance (tests only)."""

from datetime import UTC, datetime

from pqp.core.config import Settings
from pqp.market_data.providers.yahoo import YahooFinanceProvider
from tests.fakes.yahoo import Script

SCRIPT = Script()
NOW = datetime(2026, 11, 7, 17, 0, tzinfo=UTC)
CLOCK = {"now": NOW}


class ScriptedYahoo(YahooFinanceProvider):
    def __init__(self, settings: Settings) -> None:
        super().__init__(settings, ticker_factory=SCRIPT.factory(), clock=lambda: CLOCK["now"])
