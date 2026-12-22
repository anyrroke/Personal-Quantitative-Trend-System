"""Point-in-time source records for SEC EDGAR and FRED (P2).

These keep every as-delivered attribute needed to rebuild what was knowable at a past
instant: accession, form, taxonomy / tag / unit, the fact's own period dates, and the
conservative publication time. Storage tables are proposed in migration 0005 (not applied).
"""

import hashlib
import json
from datetime import date
from decimal import Decimal

from pydantic import Field

from pqp.core.models.base import SourcedData, UtcDatetime

CIK_PATTERN = r"^\d{10}$"


class CikTicker(SourcedData):
    """One row of the SEC ticker map, valid only as of `source_ts` (tickers change; the CIK
    is the identity)."""

    cik: str = Field(pattern=CIK_PATTERN)
    ticker: str = Field(min_length=1, max_length=32)
    title: str | None = None


class XbrlFact(SourcedData):
    """One XBRL value exactly as reported in one filing (SEC companyfacts).

    `fiscal_year` / `fiscal_period` are the FILING's labels (a 10-K also carries prior-year
    comparatives with the same labels); the fact's own period is `period_start`/`period_end`.
    `published_at` is the conservative instant the market could first see the filing.
    """

    cik: str = Field(pattern=CIK_PATTERN)
    taxonomy: str = Field(min_length=1, max_length=32)
    tag: str = Field(min_length=1, max_length=256)
    unit: str = Field(min_length=1, max_length=64)
    value: Decimal
    period_start: date | None = None  # None = instant (balance-sheet style) fact
    period_end: date
    fiscal_year: int | None = None
    fiscal_period: str | None = Field(default=None, max_length=8)
    form: str = Field(min_length=1, max_length=16)
    accession_no: str = Field(min_length=1, max_length=32)
    filed_on: date
    frame: str | None = Field(default=None, max_length=32)
    accepted_at: UtcDatetime | None = None
    accepted_at_raw: str | None = None
    published_at: UtcDatetime
    knowledge_time: UtcDatetime

    @property
    def is_amendment(self) -> bool:
        return self.form.endswith("/A")

    @property
    def fact_key(self) -> str:
        """Deterministic identity of this as-reported fact (fund.xbrl_facts.fact_key)."""
        return xbrl_fact_key(self.cik, self.taxonomy, self.tag, self.unit, self.accession_no,
                             self.period_start, self.period_end)  # fmt: skip


XBRL_FACT_KEY_VERSION = "xbrl-fact-key-v1"


def xbrl_fact_key(
    cik: str,
    taxonomy: str,
    tag: str,
    unit: str,
    accession_no: str,
    period_start: date | None,
    period_end: date,
) -> str:
    """SHA-256 (64 hex) of the natural key of an as-reported XBRL fact, `xbrl-fact-key-v1`:
    a JSON array [version, cik, taxonomy, tag, unit, accession, start-or-null, end] with ISO
    dates and no whitespace. The value is NOT part of the key: the same key with another
    value is a conflict (fund.fact_conflicts), not a second fact."""
    start = None if period_start is None else period_start.isoformat()
    parts = [XBRL_FACT_KEY_VERSION, cik, taxonomy, tag, unit, accession_no, start,
             period_end.isoformat()]  # fmt: skip
    payload = json.dumps(parts, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class MacroVintageValue(SourcedData):
    """One FRED/ALFRED observation row: the value of `observation_date` that was current
    from `realtime_start` until `realtime_end` (None = still current)."""

    source_series_id: str = Field(min_length=1, max_length=64)
    observation_date: date
    realtime_start: date
    realtime_end: date | None = None
    value: Decimal | None = None  # None: FRED reported the value as missing (".")
    raw_value: str
    published_at: UtcDatetime  # conservative availability of the realtime_start vintage
    knowledge_time: UtcDatetime


class MacroSeriesInfo(SourcedData):
    """FRED series metadata as delivered (fred/series)."""

    source_series_id: str = Field(min_length=1, max_length=64)
    title: str
    frequency: str
    frequency_short: str
    units: str
    units_short: str | None = None
    seasonal_adjustment: str
    seasonal_adjustment_short: str | None = None
    observation_start: date | None = None
    observation_end: date | None = None
    last_updated: str | None = None
    notes: str | None = None
