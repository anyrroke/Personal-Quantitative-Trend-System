"""Alpha Vantage income statement + Yahoo analyst consensus parsing (SYNTHETIC, no network)."""

from datetime import UTC, date, datetime
from typing import ClassVar

import pandas as pd
import pytest

from pqp.market_data.providers.alphavantage_market import parse_income
from pqp.market_data.providers.errors import RateLimitedError

T = datetime(2026, 12, 22, tzinfo=UTC)


def test_av_income_statement_parses_annual_revenue_and_net_income() -> None:
    rows = parse_income("MU", {"annualReports": [
        {"fiscalDateEnding": "2026-09-03", "totalRevenue": "133188000000",
         "netIncome": "84969000000"},
        {"fiscalDateEnding": "bad", "totalRevenue": "1"}]}, T)  # fmt: skip
    assert len(rows) == 1 and rows[0].fiscal_date_ending == date(2026, 9, 3)
    assert float(rows[0].revenue or 0) == 133188000000.0
    with pytest.raises(RateLimitedError):
        parse_income("MU", {"Note": "rate limit reached"}, T)


def test_yahoo_consensus_reads_targets_estimates_and_ratings() -> None:
    import asyncio

    from pqp.core.config import Settings
    from pqp.market_data.providers.yahoo import YahooMarketSource

    class Fake:
        info: ClassVar[dict[str, float]] = {
            "numberOfAnalystOpinions": 58,
            "forwardPE": 8.5,
            "trailingPE": float("nan"),
        }
        analyst_price_targets: ClassVar[dict[str, float]] = {
            "mean": 231.2,
            "median": 230.0,
            "low": 135.0,
            "high": 350.0,
        }
        earnings_estimate = pd.DataFrame(
            {"avg": [9.65, 16.62], "yearAgoEps": [4.77, 9.65], "numberOfAnalysts": [53, 56]},
            index=["0y", "+1y"],
        )
        revenue_estimate = pd.DataFrame(
            {"avg": [423e9, 725e9], "yearAgoRevenue": [216e9, 423e9]}, index=["0y", "+1y"]
        )
        recommendations_summary = pd.DataFrame({"strongBuy": [11], "buy": [40], "hold": [12],
                                                "sell": [2], "strongSell": [0]})  # fmt: skip

    src = YahooMarketSource(Settings(), ticker_factory=lambda s: Fake(), clock=lambda: T)
    c = asyncio.run(src.analyst_consensus("NVDA"))
    assert (c.target_median, c.analysts, c.eps_next, c.eps_analysts) == (230.0, 58, 16.62, 56)
    assert c.revenue_year_ago == 216e9 and c.trailing_pe is None  # NaN is not a value
    assert dict(c.recommendations)["buy"] == 40
