"""Cboe delayed option chain - free public feed, NOT DataShop / All Access (2026-12-19).

The user chose Cboe's free "Delayed Quotes" feed (as used by https://www.cboe.com/delayed_quote/,
~15 minutes delayed, `feed = FeedType.DELAYED`) instead of the paid DataShop / All Access API: no
API key, no OPRA entitlement, no subscription. Cboe has never documented or committed to this
JSON endpoint - it is an unofficial feed the public website itself reads, can change or disappear
without notice, and is NOT the officially committed API referenced by the old
`BLOCKED_DOCUMENTATION` state this module used to report (All Access remains unimplemented;
`CBOE_API_KEY` stays reserved for a possible future paid integration and is not read here).

Endpoint observed on 2026-12-19 (real sample response, not guessed):
`GET https://cdn-api.cboe.com/api/global/delayed_quotes/options/{symbol}.json` - `cdn.cboe.com`
307-redirects to this same host, so it is called directly to avoid an extra hop. `{symbol}` is
the plain ticker for stocks/ETFs (e.g. AAPL, SPY) and an underscore-prefixed code for indices
(e.g. _SPX; `data.security_type` is "stock" / "index"); this is the caller's already-resolved
vendor symbol (SymbolRef.vendor_symbol) - never derived here from the canonical code. Cloudflare
blocks requests without a `Referer` matching the public site; a Referer and a browser User-Agent
are sent on every request (no cookies, no session, no auth).

The response is a single JSON document with EVERY expiration's contracts (there is no per-expiry
endpoint): `data.options[]` rows keyed by an OCC-style contract code, e.g. "AAPL261218C00005000"
= root "AAPL" + expiry "261218" (YYMMDD) + "C"/"P" + strike*1000 zero-padded to 8 digits. Some
roots carry a non-alphabetic prefix for adjusted contracts (e.g. "B1SPY..."); the code is parsed
from the right (fixed-width date/right/strike suffix) so this is never guessed. `timestamp` and
every `last_trade_time` are given with NO offset; comparing a regular session's
`data.last_trade_time` ("...T16:00:00") against the NYSE 16:00 ET close shows they are
America/New_York wall-clock values (never UTC) - converted with zoneinfo (handles DST).

An unknown symbol answers HTTP 403 with an S3-style `AccessDenied` body (no credential exists on
this feed for 403 to mean "permission denied"), so it is translated to `SymbolNotFoundError`.

Only READ_ONLY_PATHS are ever requested (static test): this adapter has no order, account or
trading method."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from pqp.core.config import Settings
from pqp.market_data.http_client import JsonHttpClient
from pqp.market_data.providers.base import FeedType, RawEnvelope
from pqp.market_data.providers.errors import (
    DataFormatError,
    PermissionDeniedError,
    ProviderError,
    SymbolNotFoundError,
)

CODE = "cboe"
BASE = "https://cdn-api.cboe.com/api/global/delayed_quotes"
READ_ONLY_PATHS = frozenset({"options/{symbol}.json"})
REFERER = "https://www.cboe.com/delayed_quote/"
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like " \
             "Gecko) Chrome/120.0 Safari/537.36"  # fmt: skip
EASTERN = ZoneInfo("America/New_York")
# fixed-width OCC suffix: 6 digit date + 1 letter right + 8 digit strike
_OCC_SUFFIX_LEN = 15


def _dec(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _eastern_ts(v: Any) -> datetime | None:
    """Vendor local time (no offset, confirmed America/New_York - see module docstring)."""
    if not isinstance(v, str) or not v.strip():
        return None
    text = v.strip().replace(" ", "T", 1)
    try:
        naive = datetime.fromisoformat(text)
    except ValueError:
        return None
    if naive.tzinfo is not None:
        return None  # the vendor never sends an offset; an offset here is unrecognised, not guessed
    return naive.replace(tzinfo=EASTERN).astimezone(UTC)


def _split_occ(code: str) -> tuple[date, str, Decimal] | None:
    """ "AAPL261218C00005000" -> (2026-12-18, "CALL", Decimal(5)). Parsed from the right: the
    date/right/strike suffix is fixed width regardless of what the root contains."""
    if len(code) <= _OCC_SUFFIX_LEN:
        return None
    suffix = code[-_OCC_SUFFIX_LEN:]
    yy, mm, dd, cp, strike_digits = suffix[:2], suffix[2:4], suffix[4:6], suffix[6], suffix[7:]
    if not (yy.isdigit() and mm.isdigit() and dd.isdigit() and cp in "CP"
            and strike_digits.isdigit()):  # fmt: skip
        return None
    try:
        expiry = date(2000 + int(yy), int(mm), int(dd))
    except ValueError:
        return None
    return expiry, "CALL" if cp == "C" else "PUT", Decimal(strike_digits) / 1000


@dataclass(frozen=True)
class OptionQuote:
    contract: str
    underlying: str
    expiry: date
    right: str  # CALL / PUT
    strike: Decimal | None
    last: Decimal | None
    bid: Decimal | None
    ask: Decimal | None
    volume: Decimal | None
    open_interest: Decimal | None
    implied_volatility: Decimal | None
    last_trade_at: datetime | None  # event time of the last trade (aware) - None if unknown
    currency: str | None
    feed: FeedType = FeedType.DELAYED
    # vendor Greeks / previous close (added 2026-12-22 for otm-scan-v1); None = not delivered
    delta: Decimal | None = None
    gamma: Decimal | None = None
    theta: Decimal | None = None
    vega: Decimal | None = None
    rho: Decimal | None = None
    prev_close: Decimal | None = None


@dataclass(frozen=True)
class OptionChain:
    underlying: str
    expiry: date
    received_at: datetime
    contracts: tuple[OptionQuote, ...]
    expirations_available: tuple[str, ...] = ()
    source: str = CODE
    raw: RawEnvelope | None = field(default=None, repr=False)


@dataclass(frozen=True)
class FullChain:
    """Every expiry of one underlying from one request, with the feed's underlying quote.

    `underlying_price` is the feed's `current_price` and `underlying_at` the document's
    `timestamp` (New York wall clock -> UTC); both describe the same delayed snapshot."""

    underlying: str
    received_at: datetime
    underlying_price: Decimal | None
    underlying_at: datetime | None
    underlying_last_trade_at: datetime | None
    contracts: tuple[OptionQuote, ...]
    source: str = CODE
    raw: RawEnvelope | None = field(default=None, repr=False)


def _quote(symbol: str, row: dict[str, Any]) -> OptionQuote:
    contract = str(row.get("option") or "")
    parsed = _split_occ(contract)
    if parsed is None:
        raise DataFormatError(CODE, f"{symbol}: unrecognised option code {contract!r}")
    exp, right, strike = parsed
    return OptionQuote(
        contract=contract, underlying=symbol, expiry=exp, right=right, strike=strike,
        last=_dec(row.get("last_trade_price")), bid=_dec(row.get("bid")),
        ask=_dec(row.get("ask")), volume=_dec(row.get("volume")),
        open_interest=_dec(row.get("open_interest")),
        implied_volatility=_dec(row.get("iv")),
        last_trade_at=_eastern_ts(row.get("last_trade_time")),
        currency="USD", delta=_dec(row.get("delta")), gamma=_dec(row.get("gamma")),
        theta=_dec(row.get("theta")), vega=_dec(row.get("vega")), rho=_dec(row.get("rho")),
        prev_close=_dec(row.get("prev_day_close")))  # fmt: skip


class CboeProvider:
    code = CODE

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self.settings = settings
        self._clock = clock or (lambda: datetime.now(UTC))
        self._http = JsonHttpClient(
            CODE, transport=transport, headers={"Referer": REFERER, "User-Agent": USER_AGENT}
        )

    def now(self) -> datetime:
        return self._clock()

    async def _fetch(self, symbol: str) -> tuple[dict[str, Any], RawEnvelope]:
        endpoint = f"options/{symbol}.json"
        try:
            payload, raw = await self._http.get_json(f"{BASE}/{endpoint}", endpoint)
        except PermissionDeniedError as exc:
            # this feed has no credential, so a 403 can only mean "no such symbol file"
            raise SymbolNotFoundError(CODE, f"{symbol}: {exc}") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
            raise DataFormatError(CODE, f"{symbol}: unexpected response shape")
        return payload, raw

    async def get_option_chain(self, symbol: str, expiry: str | None = None) -> OptionChain:
        """One request returns every expiration already; callers wanting more than one expiry
        from the same underlying should read `expirations_available` off a single call rather
        than calling this once per expiry (unlike yfinance, there is no per-expiry endpoint)."""
        payload, raw = await self._fetch(symbol)
        rows = payload["data"].get("options")
        if not isinstance(rows, list):
            raise DataFormatError(CODE, f"{symbol}: no options list in the response")
        by_expiry: dict[date, list[OptionQuote]] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            q = _quote(symbol, row)
            by_expiry.setdefault(q.expiry, []).append(q)
        if not by_expiry:
            raise DataFormatError(CODE, f"{symbol}: no option contracts in response")
        exps = sorted(by_expiry)
        chosen = date.fromisoformat(expiry) if expiry else exps[0]
        if chosen not in by_expiry:
            raise SymbolNotFoundError(CODE, f"{symbol}: no contracts for expiry {chosen}")
        return OptionChain(
            underlying=symbol, expiry=chosen, received_at=raw.received_at,
            contracts=tuple(by_expiry[chosen]),
            expirations_available=tuple(e.isoformat() for e in exps), raw=raw,
        )  # fmt: skip

    async def get_full_chain(self, symbol: str) -> FullChain:
        """Every contract of every expiry plus the feed's underlying price and timestamp."""
        payload, raw = await self._fetch(symbol)
        data = payload["data"]
        rows = data.get("options")
        if not isinstance(rows, list):
            raise DataFormatError(CODE, f"{symbol}: no options list in the response")
        quotes = tuple(_quote(symbol, r) for r in rows if isinstance(r, dict))
        if not quotes:
            raise DataFormatError(CODE, f"{symbol}: no option contracts in response")
        return FullChain(
            underlying=symbol, received_at=raw.received_at,
            underlying_price=_dec(data.get("current_price")),
            underlying_at=_eastern_ts(payload.get("timestamp")),
            underlying_last_trade_at=_eastern_ts(data.get("last_trade_time")),
            contracts=quotes, raw=raw,
        )  # fmt: skip

    async def verify(self) -> dict[str, Any]:
        """Real minimal call: one liquid underlying's delayed chain (SPY)."""
        now = self.now()
        try:
            chain = await self.get_option_chain("SPY")
        except ProviderError as exc:
            return {
                "status": "BLOCKED_NETWORK" if exc.retryable else "ERROR",
                "checked_at": now.isoformat(),
                "detail": f"{type(exc).__name__}: {exc}",
            }
        return {"status": "LIVE_VERIFIED", "checked_at": now.isoformat(),
                "contracts": len(chain.contracts),
                "expirations": len(chain.expirations_available)}  # fmt: skip


__all__ = [
    "BASE",
    "CODE",
    "READ_ONLY_PATHS",
    "CboeProvider",
    "FullChain",
    "OptionChain",
    "OptionQuote",
]
