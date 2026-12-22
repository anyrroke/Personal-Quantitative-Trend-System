"""Cross-source price check (2026-12-19): the same symbol and dates from several free providers,
normalised and compared, so no single vendor is trusted on its own.

sources  - which providers take part, loaded lazily from "module:Class" strings (business code
           never imports a vendor module); every source reports a status (OK / NO_KEY /
           NOT_SUPPORTED / ERROR) instead of failing the whole run.
compare  - consensus (median) per session and field, outliers in basis points, missing days,
           volume checks among consolidated feeds only.
"""

from pqp.market_data.crosscheck.compare import (
    DayCheck,
    QuoteCheck,
    Verdict,
    compare_daily,
    compare_quotes,
)
from pqp.market_data.crosscheck.sources import (
    SOURCES,
    DailyObs,
    QuoteObs,
    SourceResult,
    SourceStatus,
    fetch_daily,
    fetch_quotes,
)

__all__ = [
    "SOURCES",
    "DailyObs",
    "DayCheck",
    "QuoteCheck",
    "QuoteObs",
    "SourceResult",
    "SourceStatus",
    "Verdict",
    "compare_daily",
    "compare_quotes",
    "fetch_daily",
    "fetch_quotes",
]
