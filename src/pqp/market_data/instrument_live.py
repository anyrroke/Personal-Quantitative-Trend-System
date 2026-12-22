"""Vendor (Yahoo, unofficial, delayed) look-ups for search-by-code and the instrument page:
any code Yahoo knows - index (^VIX), future (ES=F, ESH27.CME), single option contract (OCC
symbol), crypto pair, ETF / fund / stock.

For an option contract the page also runs the edge-v1 checks on that one contract (smile z,
sell-put win rate for a put, deep-OTM flags for a call) against its own expiry's chain.
Research only (UNVERIFIED_SIGNAL, NO_ADVICE)."""

from __future__ import annotations

import asyncio
import math
from dataclasses import asdict
from datetime import UTC, date, datetime
from itertools import pairwise
from typing import Any

from pqp.core.config import Settings
from pqp.market_data.edge_live import (
    DEFAULT_RATE,
    YAHOO,
    _typical_move,
    _yahoo_earnings,
    daily_closes,
    load,
)
from pqp.market_data.options.normalize import from_yahoo
from pqp.options_edge.quotes import scrub

INFO_KEYS = (
    "quoteType", "shortName", "longName", "exchange", "fullExchangeName", "currency",
    "underlyingSymbol", "strikePrice", "expireDate", "openInterest", "contractSymbol",
)  # fmt: skip
_YAHOO: Any = None


def _yahoo() -> Any:
    global _YAHOO  # one adapter per process; yfinance calls run in worker threads
    if _YAHOO is None:
        _YAHOO = load(YAHOO)(Settings())
    return _YAHOO


def _info_sync(code: str) -> dict[str, Any] | None:
    try:
        raw = _yahoo()._ticker(code).get_info() or {}
    except Exception as exc:
        if "404" in str(exc) or "Not Found" in str(exc):
            return None  # the vendor does not know this code
        raise
    if not raw.get("quoteType"):
        return None  # yfinance answers an unknown symbol with an almost empty dict
    return {k: raw[k] for k in INFO_KEYS if raw.get(k) is not None}


async def info(code: str) -> dict[str, Any] | None:
    return await asyncio.to_thread(_info_sync, code)


def _ret(closes: list[tuple[date, float]], sessions: int) -> float | None:
    if len(closes) <= sessions:
        return None
    return closes[-1][1] / closes[-1 - sessions][1] - 1


def _rv(closes: list[tuple[date, float]], window: int) -> float | None:
    px = [c for _, c in closes][-(window + 1) :]
    if len(px) < window + 1:
        return None
    rets = [math.log(b / a) for a, b in pairwise(px) if a > 0 and b > 0]
    if len(rets) < 2:
        return None
    m = sum(rets) / len(rets)
    return math.sqrt(sum((r - m) ** 2 for r in rets) / (len(rets) - 1) * 252)


def history_stats(closes: list[tuple[date, float]]) -> dict[str, Any]:
    year = closes[-252:]
    return {
        "last_close": closes[-1][1] if closes else None,
        "last_close_date": closes[-1][0].isoformat() if closes else None,
        "change_1d": _ret(closes, 1),
        "change_1m": _ret(closes, 21),
        "change_3m": _ret(closes, 63),
        "change_1y": _ret(closes, 252),
        "high_52w": max(c for _, c in year) if year else None,
        "low_52w": min(c for _, c in year) if year else None,
        "rv20": _rv(closes, 20),
        "rv60": _rv(closes, 60),
        "closes_60": [[d.isoformat(), c] for d, c in closes[-60:]],
    }


async def _quote(code: str, errors: dict[str, str]) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(_yahoo()._fast, code)
    except Exception as exc:
        errors["quote"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        return {}


async def _closes(code: str, now: datetime, errors: dict[str, str], key: str = "history"
                  ) -> list[tuple[date, float]]:  # fmt: skip
    try:
        return await daily_closes(_yahoo(), code, now)
    except Exception as exc:
        errors[key] = f"{type(exc).__name__}: {str(exc)[:120]}"
        return []


async def detail(code: str, kind: str, meta: Any, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    errors: dict[str, str] = {}
    if kind == "OPTION":
        return await option_detail(code, meta, now, errors)
    quote, closes = await asyncio.gather(_quote(code, errors), _closes(code, now, errors))
    out: dict[str, Any] = {"quote": quote, "history": history_stats(closes), "errors": errors}
    if kind == "FUTURE":
        exp = meta.get("expireDate")
        out["contract"] = {
            "front_month_of": code if code.endswith("=F") else None,
            "contract": meta.get("underlyingSymbol"),
            "expires": datetime.fromtimestamp(exp, UTC).date().isoformat() if exp else None,
            "note": "=F is the vendor's continuous front month; it rolls to the next contract",
        }
    if kind == "INDEX":
        out["options_hint"] = (
            "index options: open the one-page view for this code" if code.startswith("^")
            else None
        )  # fmt: skip
    return out


def _earnings(underlying: str, closes: list[tuple[date, float]], now: datetime,
              errors: dict[str, str]) -> tuple[date | None, float | None]:  # fmt: skip
    try:
        dates = _yahoo_earnings(_yahoo(), underlying)
    except Exception as exc:
        errors["earnings"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        return None, None
    nxt = next((d for d in dates if d >= now.date()), None)
    moves = _typical_move([d for d in dates if d < now.date()], closes)
    return nxt, (sorted(moves)[len(moves) // 2] if moves else None)


async def option_detail(code: str, meta: Any, now: datetime, errors: dict[str, str]
                        ) -> dict[str, Any]:  # fmt: skip
    from pqp.options_edge import BASE_FLAGS, RULE_VERSION, deep_otm, sell_put
    from pqp.options_edge.common import days_to, illiquid_reasons, years_to
    from pqp.options_edge.iv_rich import rich_iv
    from pqp.options_edge.occ import parse_occ
    from pqp.options_edge.report import _clean
    from pqp.options_intel import bs

    occ = parse_occ(code) or {}
    underlying = str(meta.get("underlyingSymbol") or occ.get("underlying") or "")
    expiry = occ.get("expiry")
    if not underlying or not expiry:
        return {"errors": {"contract": "not an OCC option symbol"}}
    yahoo = _yahoo()

    async def chain() -> Any:
        return await yahoo.get_option_chain(underlying, expiry)

    chain_task = asyncio.ensure_future(chain())
    quote, closes = await asyncio.gather(
        _quote(underlying, errors), _closes(underlying, now, errors, "underlying_history")
    )
    try:
        ch = await chain_task
    except Exception as exc:
        errors["chain"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        return {"underlying": underlying, "underlying_quote": quote, "errors": errors}
    spot = quote.get("lastPrice") or (closes[-1][1] if closes else None)
    snap, quote_note = scrub(
        from_yahoo([ch], spot=spot, spot_source="yahoo", now=now, r=DEFAULT_RATE)
    )
    c = next((x for x in snap.contracts if x.contract_symbol == code), None)
    stats = history_stats(closes)
    out: dict[str, Any] = {
        "underlying": underlying, "underlying_quote": quote,
        "underlying_history": {k: stats[k] for k in ("rv20", "rv60", "change_1m", "high_52w",
                                                     "low_52w")},
        "rule_version": RULE_VERSION, "flags": [*BASE_FLAGS, *snap.flags], "errors": errors,
        "quote_check": quote_note,
    }  # fmt: skip
    if c is None:
        errors["contract"] = f"{code} is not in the {expiry} chain (expired or never listed)"
        return out
    t = years_to(c.expiration_date, now)
    g = None
    if spot and c.implied_volatility and t > 0:
        try:
            g = bs.greeks(c.is_call, spot, c.strike, t, DEFAULT_RATE, 0.0, c.implied_volatility)
        except (ValueError, ZeroDivisionError):
            g = None
    out["contract"] = _clean({
        "symbol": c.contract_symbol, "type": c.option_type, "expiry": c.expiration_date,
        "days": round(days_to(c.expiration_date, now), 2), "strike": c.strike,
        "bid": c.bid, "ask": c.ask, "last": c.last, "mid": c.mid, "volume": c.volume,
        "open_interest": c.open_interest, "iv": c.implied_volatility,
        "moneyness": (c.strike / spot - 1) if spot else None,
        "liquidity_issues": illiquid_reasons(c),
        "greeks": asdict(g) if g else None, "greeks_basis": "Black-Scholes on vendor IV, q=0",
    })  # fmt: skip
    rv20, rv60 = stats["rv20"], stats["rv60"]
    row = next((r for r in rich_iv(snap, now, None, rv20, min_days=0)
                if r.contract == code), None)  # fmt: skip
    out["iv_check"] = _clean(asdict(row)) if row else None
    if c.is_call:
        hit = next((d for d in deep_otm.scan(snap, now, DEFAULT_RATE, min_days=0)
                    if d.contract == code), None)  # fmt: skip
        out["deep_otm"] = _clean(asdict(hit)) if hit else None
    else:
        nxt, move = await asyncio.to_thread(_earnings, underlying, closes, now, errors)
        verdict = sell_put.judge(c, now, spot, DEFAULT_RATE, 0.0,
                                 sell_put.forecast_vol(rv20, rv60), nxt, move)  # fmt: skip
        out["sell_put"] = _clean(asdict(verdict))
        out["earnings_next"] = nxt.isoformat() if nxt else None
    out["rate_basis"] = f"assumed {DEFAULT_RATE:.0%} (no FRED call on this page)"
    return out


__all__ = ["detail", "history_stats", "info", "option_detail"]
