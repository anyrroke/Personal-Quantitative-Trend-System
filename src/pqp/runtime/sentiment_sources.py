"""Runtime data for the market sentiment service (docs/project/market-sentiment-design.md).

* Yahoo (hub bar source, unofficial, ~15 min delayed): ^VIX quote; adjusted daily closes of
  ^GSPC, SPY, IEF, RSP.
* Cboe public index CSVs (official daily closes): VIX, VIX9D, VIX3M, VVIX, SKEW.
* Equity put/call ratio: the local Cboe daily archive (data/cboe/cboe_put_call_daily.csv,
  refreshed Tue-Sat by launchd), topped up live from the Cboe daily statistics page for the
  sessions after the archive's last date. Without an archive the last ~4 months are fetched.
* FRED (needs FRED_API_KEY): ICE BofA option-adjusted spreads.
Every value is real vendor data; a failure raises and the service reports it as unavailable."""

from __future__ import annotations

import csv
import logging
import os
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pqp.core.enums import AssetType, Interval, PriceAdjustment, VerificationStatus
from pqp.market_data.providers.base import BarsRequest, MacroRequest, SymbolRef

log = logging.getLogger(__name__)

NY = ZoneInfo("America/New_York")
CLOSES_LOOKBACK = timedelta(days=800)
FRED_LOOKBACK = timedelta(days=1200)
ARCHIVE_ENV = "PQP_CBOE_ARCHIVE"
ARCHIVE = Path(__file__).resolve().parents[3] / "data" / "cboe" / "cboe_put_call_daily.csv"
SECTION = "EQUITY OPTIONS"
TOPUP_MAX_DAYS = 14  # live top-up after the archive (calendar days)
NO_ARCHIVE_DAYS = 120
VIX_INDICES = ("VIX", "VIX9D", "VIX3M", "VVIX", "SKEW")
Points = list[tuple[date, float]]


def read_archive(path: Path, section: str = SECTION) -> Points:
    """(session date, put/call) for one section of the archive CSV; [] when absent."""
    if not path.is_file():
        return []
    out: dict[date, float] = {}
    with path.open(newline="") as f:
        for row in csv.DictReader(f):
            if row.get("section", "").strip().upper() != section:
                continue
            try:
                out[date.fromisoformat(row["date"])] = float(row["put_call"])
            except (KeyError, TypeError, ValueError):
                continue
    return sorted(out.items())


class RuntimeSentimentSources:
    def __init__(self, hub: Any, *, archive: Path | None = None) -> None:
        self._hub = hub
        self._bars = getattr(hub, "bars_source", None)
        self._macro = getattr(hub, "macro_source", None)
        env = os.environ.get(ARCHIVE_ENV)
        self._archive = archive or (Path(env) if env else ARCHIVE)
        self._cboe: Any = None

    def _now(self) -> datetime:
        clock = getattr(self._hub, "clock", None)
        return clock() if callable(clock) else datetime.now(UTC)

    def _cboe_provider(self) -> Any:
        if self._cboe is None:
            from pqp.market_data.vol_sentiment.source import make_provider

            self._cboe = make_provider()
        return self._cboe

    @staticmethod
    def _ref(symbol: str) -> SymbolRef:
        return SymbolRef(instrument_id=0, vendor_symbol=symbol, asset_type=AssetType.STOCK,
                         verification=VerificationStatus.UNVERIFIED)  # fmt: skip

    async def closes(self, symbol: str) -> tuple[Mapping[date, float], str]:
        if self._bars is None:
            raise RuntimeError("no bar source")
        now = self._now()
        series = await self._bars.get_historical_bars(BarsRequest(
            symbol=self._ref(symbol), interval=Interval.D1, start=now - CLOSES_LOOKBACK,
            end=now, adjustment=PriceAdjustment.SPLIT,
            also_adjustments=(PriceAdjustment.SPLIT_DIVIDEND,)))  # fmt: skip
        adjusted = [
            b
            for b in series.bars
            if b.adjustment is PriceAdjustment.SPLIT_DIVIDEND and b.close is not None
        ]
        label = "adjusted close"
        if not adjusted:  # an index has no dividends: Yahoo may send only the plain close
            adjusted = [b for b in series.bars if b.close is not None]
            label = "close"
        closes = {b.bar_start_ts.astimezone(NY).date(): float(b.close) for b in adjusted}
        return closes, f"{series.source} (unofficial, delayed; {label})"

    async def vix_quote(self) -> dict[str, Any] | None:
        if self._bars is None or not hasattr(self._bars, "get_quotes"):
            return None
        batch = await self._bars.get_quotes((self._ref("^VIX"),))
        if not batch.observations:
            return None
        q = batch.observations[0].quote
        if q.last_price is None:
            return None
        return {"last": float(q.last_price),
                "prev_close": float(q.prev_close) if q.prev_close is not None else None,
                "high": float(q.high) if q.high is not None else None,
                "low": float(q.low) if q.low is not None else None,
                "time": q.source_ts.isoformat(),
                "source": f"{q.source} ^VIX (unofficial, ~15 min delayed)"}  # fmt: skip

    async def cboe_indices(self) -> tuple[dict[str, Points], str]:
        from pqp.market_data.vol_sentiment.source import fetch_indices

        raw = await fetch_indices(self._cboe_provider(), VIX_INDICES)
        out = {name: [(b.session_date, float(b.close)) for b in bars]
               for name, bars in raw.items() if bars}  # fmt: skip
        return out, "cboe index history (official daily closes)"

    async def put_call(self) -> tuple[Points, str]:
        archived = read_archive(self._archive)
        today = self._now().astimezone(NY).date()
        if archived:
            start = max(archived[-1][0] + timedelta(days=1), today - timedelta(TOPUP_MAX_DAYS))
            label = "cboe daily statistics (local archive + live top-up)"
        else:
            log.info("market sentiment: no Cboe archive at %s - fetching %d days live",
                     self._archive, NO_ARCHIVE_DAYS)  # fmt: skip
            start = today - timedelta(days=NO_ARCHIVE_DAYS)
            label = "cboe daily statistics (live)"
        merged = dict(archived)
        provider = self._cboe_provider()
        d = start
        while d <= today:
            if d.weekday() < 5:
                try:
                    stats = await provider.daily_stats(d)
                except Exception as exc:  # one missing page is reported by its absence
                    log.info("cboe daily stats %s unavailable (%s)", d, type(exc).__name__)
                    stats = None
                cp = stats.volume.get(SECTION) if stats is not None else None
                if cp is not None and cp.put_call is not None:
                    merged[stats.session_date] = float(cp.put_call)
            d += timedelta(days=1)
        return sorted(merged.items()), label

    async def fred(self, series_id: str) -> tuple[Points, str]:
        if self._macro is None:
            raise RuntimeError("FRED not configured")
        now = self._now()
        result = await self._macro.fetch_macro(MacroRequest(
            source_series_id=series_id, start=(now - FRED_LOOKBACK).date(),
            end=now.date()))  # fmt: skip
        latest: dict[date, tuple[date, float]] = {}
        for batch in result.batches:
            for r in batch.records:
                if r.value is None:
                    continue
                prev = latest.get(r.observation_date)
                if prev is None or r.vintage_date >= prev[0]:
                    latest[r.observation_date] = (r.vintage_date, float(r.value))
        return sorted((d, v) for d, (_, v) in latest.items()), f"fred {series_id}"


def sentiment_sources(hub: Any) -> RuntimeSentimentSources | None:
    return RuntimeSentimentSources(hub) if hub is not None else None


__all__ = ["RuntimeSentimentSources", "read_archive", "sentiment_sources"]
