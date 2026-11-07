"""seed reference data: data sources, US exchanges, default source priority

Configuration only (no market data). Priorities are defaults; change them in
ref.source_priority, not in code.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-07 09:40:00+00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DATA_SOURCES = [
    ("longbridge", "Longbridge OpenAPI", "BROKER", "https://open.longportapp.com",
     "Primary real-time quote source"),
    ("ibkr", "Interactive Brokers API", "BROKER", "https://www.interactivebrokers.com",
     "Interface reserved; requires TWS / IB Gateway"),
    ("yfinance", "Yahoo Finance (yfinance)", "VENDOR", "https://finance.yahoo.com",
     "Free historical data; unofficial API, rate limited"),
    ("fmp", "Financial Modeling Prep", "VENDOR", "https://financialmodelingprep.com",
     "Fundamentals and financial statements"),
    ("alpha_vantage", "Alpha Vantage", "VENDOR", "https://www.alphavantage.co",
     "Backup source"),
    ("fred", "FRED (Federal Reserve Bank of St. Louis)", "GOVERNMENT",
     "https://fred.stlouisfed.org", "Macroeconomic series"),
    ("sec_edgar", "SEC EDGAR", "GOVERNMENT", "https://www.sec.gov/edgar",
     "Regulatory filings and XBRL financial data"),
    ("internal", "PersonalQuantPlatform (derived)", "INTERNAL", None,
     "Values computed inside the platform"),
]  # fmt: skip

EXCHANGES = [
    ("XNYS", "New York Stock Exchange"),
    ("XNAS", "Nasdaq"),
    ("ARCX", "NYSE Arca"),
    ("BATS", "Cboe BZX Exchange"),
    ("XASE", "NYSE American"),
]

# (data_category, [sources in priority order])
DEFAULT_PRIORITY = [
    ("QUOTE", ["longbridge", "ibkr", "yfinance", "alpha_vantage"]),
    ("BAR", ["longbridge", "yfinance", "ibkr", "alpha_vantage"]),
    ("CORPORATE_ACTION", ["longbridge", "fmp", "yfinance"]),
    ("FUNDAMENTAL", ["fmp", "sec_edgar", "alpha_vantage"]),
    ("FILING", ["sec_edgar", "fmp"]),
    ("MACRO", ["fred", "alpha_vantage"]),
]


def upgrade() -> None:
    data_sources = sa.table(
        "data_sources",
        sa.column("code"),
        sa.column("name"),
        sa.column("kind"),
        sa.column("website"),
        sa.column("notes"),
        schema="ref",
    )
    op.bulk_insert(
        data_sources,
        [
            dict(zip(("code", "name", "kind", "website", "notes"), r, strict=True))
            for r in DATA_SOURCES
        ],
    )

    exchanges = sa.table(
        "exchanges",
        sa.column("mic"),
        sa.column("name"),
        sa.column("country"),
        sa.column("timezone"),
        sa.column("calendar_code"),
        schema="ref",
    )
    op.bulk_insert(
        exchanges,
        [
            {"mic": mic, "name": name, "country": "US", "timezone": "America/New_York",
             "calendar_code": "NYSE"}
            for mic, name in EXCHANGES
        ],
    )  # fmt: skip

    priority = sa.table(
        "source_priority",
        sa.column("data_category"),
        sa.column("source"),
        sa.column("priority"),
        schema="ref",
    )
    op.bulk_insert(
        priority,
        [
            {"data_category": category, "source": source, "priority": rank}
            for category, sources in DEFAULT_PRIORITY
            for rank, source in enumerate(sources, start=1)
        ],
    )


def downgrade() -> None:
    op.execute("DELETE FROM ref.source_priority")
    op.execute(
        sa.text("DELETE FROM ref.exchanges WHERE mic = ANY(:mics)").bindparams(
            mics=[mic for mic, _ in EXCHANGES]
        )
    )
    op.execute(
        sa.text("DELETE FROM ref.data_sources WHERE code = ANY(:codes)").bindparams(
            codes=[r[0] for r in DATA_SOURCES]
        )
    )
