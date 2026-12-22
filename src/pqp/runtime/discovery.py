"""Runtime wiring for stock search and research hints (hint-v1, design section B).

* search: seed watch list + the SEC ticker map, loaded through SecEdgarProvider.fetch_ticker_map
  only when SEC_USER_AGENT is configured (SEC requires a descriptive User-Agent); without it the
  search covers the seed list and says SEC_TICKER_MAP_UNAVAILABLE.
* ad-hoc daily bars: fetched on demand through the hub's bar source (Yahoo, unofficial, no key)
  for a searched stock outside the seed list; memory only, never written to a database."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pqp.core.config import get_settings
from pqp.core.enums import AssetType, Interval, PriceAdjustment, VerificationStatus
from pqp.market_data.providers.base import BarsRequest, SymbolRef
from pqp.runtime.broker_data import broker_sources
from pqp.runtime.factor_data import ff_loader
from pqp.runtime.sentiment_sources import sentiment_sources
from pqp.runtime.valuation_inputs import financials_loader
from pqp.services.live_repositories import _stored, seed_entries
from pqp.services.repositories import StoredBar
from pqp.services.symbol_search import SeedSymbol, SymbolSearchService

log = logging.getLogger(__name__)

ADHOC_LOOKBACK = timedelta(days=400)  # same window as the hub's seed bars
ADHOC_VENDOR_ID = 0  # SymbolRef needs an id; ad-hoc stocks have no registry id


def yahoo_symbol(ticker: str) -> str:
    """SEC writes share classes with a dot (BRK.B); Yahoo with a dash (BRK-B)."""
    return ticker.upper().replace(".", "-")


def _search(settings: Any) -> SymbolSearchService:
    seed = [SeedSymbol(e.symbol, e.name or e.symbol, e.instrument_id) for e in seed_entries()]
    if not settings.sec_user_agent:
        log.info("symbol search: SEC_USER_AGENT not set - seed watch list only")
        return SymbolSearchService(seed)
    from pqp.runtime.data_sources import _adapter, _limits  # registry-style lazy import

    provider = _adapter("sec_edgar")(settings, limits=_limits("sec_edgar"))

    async def loader() -> Sequence[Any]:
        rows, _ = await provider.fetch_ticker_map()
        try:  # funds / ETFs (VOO, TQQQ, XLF); companies win on a shared symbol
            funds, _ = await provider.fetch_fund_tickers()
        except Exception as exc:  # the company map alone still serves stocks
            log.warning("SEC fund ticker map unavailable: %s", type(exc).__name__)
            funds = ()
        have = {r.ticker for r in rows}
        return tuple(rows) + tuple(f for f in funds if f.ticker not in have)

    return SymbolSearchService(seed, loader)


def _adhoc_bars(hub: Any) -> Any:
    source = getattr(hub, "bars_source", None) if hub is not None else None
    if source is None:
        return None

    async def load(ticker: str) -> tuple[Sequence[StoredBar], str]:
        end = hub.clock()
        ref = SymbolRef(instrument_id=ADHOC_VENDOR_ID, vendor_symbol=yahoo_symbol(ticker),
                        asset_type=AssetType.STOCK,
                        verification=VerificationStatus.UNVERIFIED)  # fmt: skip
        series = await source.get_historical_bars(
            BarsRequest(symbol=ref, interval=Interval.D1, start=end - ADHOC_LOOKBACK, end=end)
        )
        label = (f"{series.source} (unofficial, on demand for a searched stock; "
                 f"{series.feed.value})")  # fmt: skip
        return _stored(series), label

    return load


RISK_HISTORY_START = datetime(2007, 1, 1, tzinfo=UTC)  # covers the 2008 stress scenario
NY = ZoneInfo("America/New_York")


def _risk_closes(hub: Any) -> Any:
    """factor-risk-etf-v1: split + dividend adjusted daily closes (Yahoo "Adj Close") since 2007,
    keyed by New York session date. Unofficial, delayed; memory only."""
    source = getattr(hub, "bars_source", None) if hub is not None else None
    if source is None:
        return None

    async def load(symbol: str) -> tuple[dict[date, float], str]:
        ref = SymbolRef(instrument_id=ADHOC_VENDOR_ID, vendor_symbol=yahoo_symbol(symbol),
                        asset_type=AssetType.STOCK,
                        verification=VerificationStatus.UNVERIFIED)  # fmt: skip
        series = await source.get_historical_bars(BarsRequest(
            symbol=ref, interval=Interval.D1, start=RISK_HISTORY_START, end=hub.clock(),
            adjustment=PriceAdjustment.SPLIT,
            also_adjustments=(PriceAdjustment.SPLIT_DIVIDEND,)))  # fmt: skip
        adjusted = [
            b
            for b in series.bars
            if b.adjustment is PriceAdjustment.SPLIT_DIVIDEND and b.close is not None
        ]
        closes = {b.bar_start_ts.astimezone(NY).date(): float(b.close) for b in adjusted}
        return closes, f"{series.source} (unofficial, delayed; adjusted close)"

    return load


def _risk_symbols() -> tuple[str, ...]:
    """The hypothetical default portfolio: the watch list's individual stocks."""
    return tuple(e.symbol for e in seed_entries() if e.asset_type is AssetType.STOCK)


HINT_VALUATION_ENV = "PQP_HINT_USE_VALUATION"


def hint_use_valuation(env: Mapping[str, str] | None = None) -> bool:
    """Server-side opt-in (exactly "1") to feed the UNVERIFIED Phase 6 valuation into the
    research hint. Default off (CLAUDE.md: UNVERIFIED, default DISABLED); no API parameter."""
    value = (os.environ if env is None else env).get(HINT_VALUATION_ENV, "")
    return value.strip() == "1"


def discovery_wiring(hub: Any) -> dict[str, Any]:
    """Extra build_container arguments: `search` (always), `adhoc_bars` (with a hub) and the
    valuation opt-in."""
    use = hint_use_valuation()
    if use:
        log.warning("research hint: UNVERIFIED Phase 6 valuation opted in (%s=1)",
                    HINT_VALUATION_ENV)  # fmt: skip
    broker = broker_sources()  # one set of broker connections (IBKR client ids are exclusive)
    return {"search": _search(get_settings()), "adhoc_bars": _adhoc_bars(hub),
            "hint_use_valuation": use, "risk_closes": _risk_closes(hub),
            "risk_symbols": _risk_symbols(),
            "sentiment_sources": sentiment_sources(hub), "ff_factors": ff_loader(hub),
            "broker_backend": broker, "financials": financials_loader(bars=broker)}  # fmt: skip


__all__ = ["discovery_wiring", "yahoo_symbol"]
