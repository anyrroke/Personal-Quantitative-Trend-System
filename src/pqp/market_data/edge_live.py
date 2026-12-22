"""Live inputs for one stock's one-page view (design: options-edge-and-one-page-research-design.md):
the Yahoo option chain (~15 min delayed), daily closes, the FRED 3-month bill rate, FMP earnings
dates, FINRA short data, SEC filings and PR Newswire releases - then pqp.options_edge on top.

Adapters are loaded by "module:Class" strings (architecture rule: business code imports only
the provider contract modules). Every input that could not be fetched is listed in `errors`
and its part of the result says so; nothing is substituted silently. Run it in ONE event loop
(the HTTP rate limiters are loop-bound)."""

from __future__ import annotations

import asyncio
import importlib
import statistics
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pqp.core.config import Settings
from pqp.market_data.options.normalize import from_yahoo
from pqp.market_data.providers.base import BarsRequest, SymbolRef
from pqp.market_data.providers.errors import ProviderError
from pqp.options_edge.quotes import scrub

YAHOO = "pqp.market_data.providers.yahoo:YahooMarketSource"
FRED = "pqp.market_data.providers.fred:FredProvider"
FMP = "pqp.market_data.providers.fmp:FmpProvider"
FINRA = "pqp.market_data.providers.finra_short:FinraShortProvider"
SEC = "pqp.market_data.providers.sec_latest:SecLatestFilingsProvider"
PRN = "pqp.market_data.providers.press_wire_rss:PrNewswireRssProvider"
DEFAULT_RATE = 0.04
MAX_DAYS = 70  # chains up to ~2 months: covers the 7-60 day sell-put window and IV30


def load(path: str) -> Any:
    mod, _, cls = path.partition(":")
    return getattr(importlib.import_module(mod), cls)


def _err(errors: dict[str, str], key: str, exc: BaseException) -> None:
    errors[key] = f"{type(exc).__name__}: {str(exc)[:160]}"


async def daily_closes(yahoo: Any, symbol: str, now: datetime, days: int = 400
                       ) -> list[tuple[date, float]]:  # fmt: skip
    from pqp.core.enums import AssetType, Interval, VerificationStatus

    ref = SymbolRef(instrument_id=0, vendor_symbol=symbol, asset_type=AssetType.STOCK,
                    verification=VerificationStatus.UNVERIFIED)  # fmt: skip
    req = BarsRequest(symbol=ref, interval=Interval.D1, start=now - timedelta(days=days), end=now)
    series = await yahoo.get_historical_bars(req)
    out = []
    for b in series.bars:  # daily bars start at the regular open (UTC date = session date)
        if b.close is not None:
            out.append((b.bar_start_ts.date(), float(b.close)))
    return sorted(out)


async def rate(settings: Settings, errors: dict[str, str]) -> tuple[float, str]:
    if not settings.fred_api_key:
        return DEFAULT_RATE, "ASSUMED 4 % (FRED_API_KEY empty)"
    from pqp.market_data.providers.base import MacroRequest

    try:
        fred = load(FRED)(settings)
        end = datetime.now(UTC).date()
        res = await fred.fetch_macro(
            MacroRequest(source_series_id="DTB3", start=end - timedelta(days=30), end=end)
        )
        obs = sorted((r.observation_date, r.value) for b in res.batches for r in b.records
                     if r.value is not None)  # fmt: skip
        if obs:
            return float(obs[-1][1]) / 100.0, f"FRED DTB3 {obs[-1][0].isoformat()}"
    except Exception as exc:  # any failure -> labelled assumption
        _err(errors, "fred", exc)
    return DEFAULT_RATE, "ASSUMED 4 % (FRED unavailable)"


def _typical_move(past: Sequence[date], closes: Sequence[tuple[date, float]]) -> list[float]:
    """Per past report: max |close-to-close| of the report day and the next session (the
    before / after market timing is not relied on)."""
    px = dict(closes)
    days = sorted(px)
    moves = []
    for d in past:
        i = next((k for k, x in enumerate(days) if x >= d), None)
        if i is None or i == 0 or i + 1 >= len(days):
            continue
        a, b, c = px[days[i - 1]], px[days[i]], px[days[i + 1]]
        moves.append(max(abs(b / a - 1), abs(c / b - 1)))
    return moves


def _yahoo_earnings(yahoo: Any, symbol: str) -> list[date]:
    """Yahoo earnings dates (past and next, New York dates) via the adapter's ticker factory -
    FMP's earnings calendar is not in its free plan (HTTP 402, checked 2026-12-20)."""
    frame = yahoo._ticker(symbol).get_earnings_dates(limit=12)
    return sorted({ts.date() for ts in frame.index}) if frame is not None else []


async def earnings(settings: Settings, yahoo: Any, symbol: str,
                   closes: Sequence[tuple[date, float]], now: datetime, errors: dict[str, str]
                   ) -> tuple[date | None, float | None, int, str]:  # fmt: skip
    """Next earnings date, the median absolute earnings reaction (about the last 2 years) and
    the source; FMP first when its plan allows, otherwise Yahoo."""
    today = now.date()
    dates: list[date] = []
    source = "none"
    if settings.fmp_api_key:
        try:
            rows = await load(FMP)(settings).earnings_calendar(
                today - timedelta(days=740), today + timedelta(days=120)
            )
            dates = sorted(
                {
                    date.fromisoformat(str(r["date"])[:10])
                    for r in rows
                    if str(r.get("symbol", "")).upper() == symbol and r.get("date")
                }
            )
            source = "fmp earnings-calendar"
        except Exception as exc:
            _err(errors, "fmp_earnings", exc)
    if not dates:
        try:
            dates = await asyncio.to_thread(_yahoo_earnings, yahoo, symbol)
            source = "yahoo earnings dates (unofficial)"
        except Exception as exc:
            _err(errors, "yahoo_earnings", exc)
    nxt = next((d for d in dates if d >= today), None)
    moves = _typical_move([d for d in dates if d < today], closes)
    return nxt, (statistics.median(moves) if moves else None), len(moves), source


async def yahoo_chains(yahoo: Any, sym: str, closes: Sequence[tuple[date, float]],
                       now: datetime, errors: dict[str, str]
                       ) -> tuple[list[Any], float | None, str]:  # fmt: skip
    """Yahoo chains for every expiry within MAX_DAYS and the spot (fast_info, else the last
    daily close - labelled)."""
    vendor = sym.replace(".", "-")  # Yahoo spells share classes with "-" (BRK-B)
    first = await yahoo.get_option_chain(vendor)
    exps = [e for e in first.expirations_available
            if 0 <= (date.fromisoformat(e) - now.date()).days <= MAX_DAYS]  # fmt: skip
    chains = [first] + [await yahoo.get_option_chain(vendor, e) for e in exps
                        if e != first.expiry.isoformat()]  # fmt: skip
    spot = closes[-1][1] if closes else None
    spot_src = "yahoo last daily close"
    try:
        q = await asyncio.to_thread(yahoo._fast, vendor)  # the runtime quote's source (fast_info)
        if q.get("lastPrice"):
            spot, spot_src = float(q["lastPrice"]), "yahoo fast_info lastPrice"
    except Exception as exc:
        _err(errors, "quote", exc)
    return chains, spot, spot_src


async def iv_snapshot(symbol: str, settings: Settings | None = None,
                      now: datetime | None = None) -> dict[str, Any]:  # fmt: skip
    """The daily IV archive row (no FMP / FRED calls: rate assumed, it hardly moves IV30)."""
    from pqp.options_edge.report import summary

    settings = settings or Settings()
    now = now or datetime.now(UTC)
    errors: dict[str, str] = {}
    yahoo = load(YAHOO)(settings)
    sym = symbol.upper()
    closes = await daily_closes(yahoo, sym.replace(".", "-"), now, days=120)
    chains, spot, spot_src = await yahoo_chains(yahoo, sym, closes, now, errors)
    snap, _ = scrub(from_yahoo(chains, spot=spot, spot_source=spot_src, now=now,
                               r=DEFAULT_RATE))  # fmt: skip
    row = summary(snap, now, [c for _, c in closes])
    row.update(
        symbol=sym,
        session_date=closes[-1][0].isoformat() if closes else None,
        as_of=now.isoformat(),
        contracts=len(snap.contracts),
        flags=";".join(snap.flags),
        errors=";".join(f"{k}={v}" for k, v in errors.items()),
    )
    return row


async def options_edge(symbol: str, settings: Settings | None = None,
                       iv30_history: Sequence[float] = (), now: datetime | None = None
                       ) -> dict[str, Any]:  # fmt: skip
    from pqp.options_edge.report import analyze

    settings = settings or Settings()
    now = now or datetime.now(UTC)
    errors: dict[str, str] = {}
    yahoo = load(YAHOO)(settings)
    sym = symbol.upper()
    closes = await daily_closes(yahoo, sym.replace(".", "-"), now)
    chains, spot, spot_src = await yahoo_chains(yahoo, sym, closes, now, errors)
    r, r_basis = await rate(settings, errors)
    snap, quote_note = scrub(from_yahoo(chains, spot=spot, spot_source=spot_src, now=now, r=r))
    nxt, move, n_moves, e_src = await earnings(settings, yahoo, sym, closes, now, errors)
    rep = analyze(snap, now, r, [c for _, c in closes], earnings=nxt, earnings_move=move,
                  iv30_history=iv30_history)  # fmt: skip
    rep["inputs"] = {
        "spot_source": spot_src, "risk_free_rate": r, "rate_basis": r_basis,
        "expiries": sorted({c.expiry.isoformat() for c in chains}),
        "contracts": len(snap.contracts), "daily_closes": len(closes), "quote_check": quote_note,
        "earnings_next": nxt, "earnings_typical_move": move, "earnings_history_n": n_moves,
        "earnings_source": e_src,
    }  # fmt: skip
    rep["errors"] = errors
    from pqp.options_edge.report import _clean

    return dict(_clean(rep))


async def short_data(symbol: str, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    finra = load(FINRA)()
    sym = symbol.upper()
    out: dict[str, Any] = {"flags": ["FINRA_FACILITIES_ONLY"], "errors": {}}
    try:
        rows = await finra.short_volume_history({sym}, now.date(), sessions=20)
        ratios = [float(r.short_ratio) for r in rows if r.short_ratio is not None]
        out["daily"] = [{"day": r.day.isoformat(), "short_volume": float(r.short_volume),
                         "total_volume": float(r.total_volume),
                         "short_ratio": float(r.short_ratio) if r.short_ratio else None}
                        for r in rows]  # fmt: skip
        out["short_ratio_last"] = ratios[-1] if ratios else None
        out["short_ratio_avg20"] = statistics.fmean(ratios) if ratios else None
    except ProviderError as exc:
        _err(out["errors"], "regsho", exc)
    try:
        si = await finra.short_interest(sym, now.date() - timedelta(days=200), now.date())
        out["short_interest"] = [{k: (v.isoformat() if isinstance(v, date) else v)
                                  for k, v in asdict(x).items()} for x in si]  # fmt: skip
    except ProviderError as exc:
        _err(out["errors"], "short_interest", exc)
    return out


async def first_news(symbol: str, settings: Settings | None = None, limit: int = 10
                     ) -> dict[str, Any]:  # fmt: skip
    settings = settings or Settings()
    out: dict[str, Any] = {"errors": {}}
    for key, path, kw in (("sec", SEC, {"settings": settings}), ("prnewswire", PRN, {})):
        try:
            batch = await load(path)(**kw).fetch_news([symbol.upper()], limit)
            out[key] = [{"published_at": a.published_at.isoformat() if a.published_at else None,
                         "headline": a.headline, "url": a.article_url,
                         "topics": list(a.related_topics)} for a in batch.articles]  # fmt: skip
        except Exception as exc:
            _err(out["errors"], key, exc)
    return out
