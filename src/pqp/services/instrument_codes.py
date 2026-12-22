"""Search by code: stocks, ETFs, indices, futures, single option contracts and crypto pairs.

The SEC ticker map behind /search/instruments only knows SEC registrants (common stock and
trust-type ETFs). This service turns what the user typed into candidate vendor (Yahoo) codes,
checks each against the vendor (quoteType, name; cached), and returns typed hits:

* OCC option contract `NVDA261231C00150000` (also `NVDA 2026-12-31 150 C`) -> OPTION
* index `^VIX`, or a bare alias such as `VIX` / `SPX` / `DXY` -> INDEX
* futures `ES=F` (front month), a known root `ES` / `CL` / `GC`, or a month code `ESH27` -> FUTURE
* crypto pair `BTC-USD` -> CRYPTO
* any other ticker (`VOO`, `TQQQ`, `BRK.B`) -> STOCK / ETF / FUND as the vendor reports it

Vendor data are unofficial and delayed (UNVERIFIED). Research only: never an order."""

from __future__ import annotations

import asyncio
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pqp.options_edge.occ import occ_symbol, parse_occ
from pqp.services.errors import InvalidRequestError
from pqp.services.result import ContractStatus, ServiceResult, Trust

Info = Mapping[str, Any]
InfoLoader = Callable[[str], Awaitable[Info | None]]
DetailLoader = Callable[[str, str, Info], Awaitable[dict[str, Any]]]
# broker contract search (IBKR reqMatchingSymbols via pqp.runtime.broker_data): symbol or name
SearchLoader = Callable[[str], Awaitable[list[dict[str, Any]]]]
# US listing venues as IBKR names them; anything else (KALSHI event contracts, EBS spot pairs,
# LSE ETFs, VALUE delisted shells, FORECASTX) is not a US-listed stock / ETF / index
US_STOCK_VENUES = frozenset({"NASDAQ", "NYSE", "ARCA", "AMEX", "BATS", "IEX", "PINK", "NYSENAT",
                             "ISLAND", "BYX", "EDGX", "MEMX", "LTSE", "PSE", "CHX"})  # fmt: skip
US_INDEX_VENUES = frozenset({"CBOE", "NASDAQ", "NYSE", "PSE", "CME", "CBOT"})
FUND_WORDS = (" ETF", "ETF ", " FUND", " TRUST", "ISHARES", "SPDR", "PROSHARES", "INVESCO QQQ")

OK_TTL = timedelta(hours=24)
MISS_TTL = timedelta(hours=1)
MAX_CACHED = 2000
LOOKUP_TIMEOUT = 6.0  # the API request limit is 10 s
QUOTE_CHECK_TIMEOUT = 3.0  # usually cached by the search that led here
DETAIL_TIMEOUT = 6.0
FLAGS = ("UNVERIFIED_SIGNAL", "NO_ADVICE", "VENDOR_CODES_UNOFFICIAL")

HUMAN_OPTION_RE = re.compile(
    r"^([A-Z][A-Z.\-]{0,5})\s+(\d{4}-\d{2}-\d{2})\s+(\d+(?:\.\d+)?)\s*([CP]|CALL|PUT)$"
)
INDEX_RE = re.compile(r"^\^[A-Z0-9]{1,9}$")
FUTURE_FRONT_RE = re.compile(r"^([A-Z0-9]{1,4})=F$")
FUTURE_MONTH_RE = re.compile(r"^([A-Z0-9]{1,3})([FGHJKMNQUVXZ])(\d{2})$")
CRYPTO_RE = re.compile(r"^([A-Z0-9]{2,10})-(USD|USDT|EUR)$")
TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
REF_RE = re.compile(r"^(option|future|index|crypto):([A-Za-z0-9^=.\-]{1,24})$")

INDEX_ALIASES: dict[str, tuple[str, str]] = {
    "SPX": ("^SPX", "S&P 500 Index"),
    "GSPC": ("^GSPC", "S&P 500 Index"),
    "NDX": ("^NDX", "Nasdaq-100 Index"),
    "IXIC": ("^IXIC", "Nasdaq Composite"),
    "DJI": ("^DJI", "Dow Jones Industrial Average"),
    "RUT": ("^RUT", "Russell 2000 Index"),
    "SOX": ("^SOX", "PHLX Semiconductor Index"),
    "VIX": ("^VIX", "Cboe Volatility Index"),
    "VIX9D": ("^VIX9D", "Cboe 9-Day Volatility Index"),
    "VIX3M": ("^VIX3M", "Cboe 3-Month Volatility Index"),
    "VVIX": ("^VVIX", "Cboe VIX of VIX"),
    "VXN": ("^VXN", "Cboe Nasdaq-100 Volatility Index"),
    "MOVE": ("^MOVE", "ICE BofAML MOVE Index"),
    "TNX": ("^TNX", "10-Year Treasury Yield"),
    "TYX": ("^TYX", "30-Year Treasury Yield"),
    "FVX": ("^FVX", "5-Year Treasury Yield"),
    "IRX": ("^IRX", "13-Week Treasury Bill"),
    "DXY": ("DX-Y.NYB", "US Dollar Index"),
}

# root -> (name, Yahoo exchange suffix for month contracts)
FUTURE_ROOTS: dict[str, tuple[str, str]] = {
    "ES": ("E-mini S&P 500", "CME"),
    "MES": ("Micro E-mini S&P 500", "CME"),
    "NQ": ("E-mini Nasdaq-100", "CME"),
    "MNQ": ("Micro E-mini Nasdaq-100", "CME"),
    "RTY": ("E-mini Russell 2000", "CME"),
    "YM": ("E-mini Dow", "CBT"),
    "CL": ("WTI Crude Oil", "NYM"),
    "BZ": ("Brent Crude Oil", "NYM"),
    "NG": ("Natural Gas", "NYM"),
    "RB": ("RBOB Gasoline", "NYM"),
    "HO": ("Heating Oil", "NYM"),
    "GC": ("Gold", "CMX"),
    "SI": ("Silver", "CMX"),
    "HG": ("Copper", "CMX"),
    "PL": ("Platinum", "NYM"),
    "PA": ("Palladium", "NYM"),
    "ZB": ("30-Year T-Bond", "CBT"),
    "ZN": ("10-Year T-Note", "CBT"),
    "ZF": ("5-Year T-Note", "CBT"),
    "ZT": ("2-Year T-Note", "CBT"),
    "ZC": ("Corn", "CBT"),
    "ZS": ("Soybeans", "CBT"),
    "ZW": ("Wheat", "CBT"),
    "6E": ("Euro FX", "CME"),
    "6J": ("Japanese Yen", "CME"),
    "6B": ("British Pound", "CME"),
    "BTC": ("CME Bitcoin", "CME"),
    "ETH": ("CME Ether", "CME"),
}

QUOTE_TYPES = {
    "EQUITY": "STOCK",
    "ETF": "ETF",
    "MUTUALFUND": "FUND",
    "INDEX": "INDEX",
    "FUTURE": "FUTURE",
    "OPTION": "OPTION",
    "CRYPTOCURRENCY": "CRYPTO",
    "CURRENCY": "FX",
}
STOCK_KINDS = {"STOCK", "ETF", "FUND"}  # open the one-page stock view
KIND_LABEL = {
    "STOCK": "股票", "ETF": "ETF", "FUND": "基金", "INDEX": "指数", "FUTURE": "期货",
    "OPTION": "期权", "CRYPTO": "加密货币", "FX": "外汇",
}  # fmt: skip


@dataclass(frozen=True)
class Candidate:
    code: str  # the vendor (Yahoo) symbol
    kind: str  # expected kind; the vendor's quoteType wins once checked
    name: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


def candidates(q: str) -> list[Candidate]:
    """What the user may mean by `q`, most specific first (no network)."""
    s = " ".join(q.strip().upper().split())
    if not s or len(s) > 40:
        return []
    out: list[Candidate] = []
    compact = s.replace(" ", "")
    occ = parse_occ(compact)
    if occ:
        return [Candidate(compact, "OPTION", None, occ)]
    m = HUMAN_OPTION_RE.match(s)
    if m:
        root, ymd, strike, cp = m.groups()
        try:
            exp = date.fromisoformat(ymd)
        except ValueError:
            return []
        code = occ_symbol(root.replace(".", "").replace("-", ""), exp, cp[0], float(strike))
        return [Candidate(code, "OPTION", None, parse_occ(code) or {})]
    if INDEX_RE.match(s):
        alias = INDEX_ALIASES.get(s[1:])
        return [Candidate(s, "INDEX", alias[1] if alias else None)]
    m = FUTURE_FRONT_RE.match(s)
    if m:
        root = FUTURE_ROOTS.get(m.group(1))
        return [Candidate(s, "FUTURE", f"{root[0]} (front month)" if root else None)]
    if CRYPTO_RE.match(s):
        return [Candidate(s, "CRYPTO")]
    if s == "DX-Y.NYB":
        return [Candidate(s, "INDEX", INDEX_ALIASES["DXY"][1])]
    if not TICKER_RE.match(s):
        return []
    m = FUTURE_MONTH_RE.match(s)
    if m and m.group(1) in FUTURE_ROOTS:
        name, exch = FUTURE_ROOTS[m.group(1)]
        out.append(Candidate(f"{s}.{exch}", "FUTURE", f"{name} {m.group(2)}{m.group(3)}"))
    if s in INDEX_ALIASES:
        code, name = INDEX_ALIASES[s]
        out.append(Candidate(code, "INDEX", name))
    if s in FUTURE_ROOTS:
        out.append(Candidate(f"{s}=F", "FUTURE", f"{FUTURE_ROOTS[s][0]} (front month)"))
    out.append(Candidate(s.replace(".", "-"), "STOCK"))  # Yahoo spells BRK.B as BRK-B
    return out


def instrument_ref(kind: str, code: str) -> str:
    if kind in STOCK_KINDS:
        return f"adhoc:{code.replace('-', '.')}"  # Yahoo BRK-B -> SEC BRK.B
    return f"{kind.lower()}:{code}"


def parse_ref(ref: str) -> tuple[str, str]:
    m = REF_RE.match(ref.strip())
    if not m:
        raise InvalidRequestError("instrument ref must be option:/future:/index:/crypto:<code>")
    return m.group(1).upper(), m.group(2).upper()


def _hit(c: Candidate, info: Info | None) -> dict[str, Any] | None:
    if info is None:
        # not confirmed by the vendor: keep parsed derivatives (the vendor may be down), drop
        # a plain ticker guess (the SEC search already covers listed companies)
        if c.kind in STOCK_KINDS:
            return None
        kind, verified, name, details = c.kind, False, c.name, dict(c.details)
    else:
        kind = QUOTE_TYPES.get(str(info.get("quoteType") or "").upper(), c.kind)
        verified, name = True, info.get("longName") or info.get("shortName") or c.name
        details = dict(c.details)
        for k in ("exchange", "currency", "underlyingSymbol", "strikePrice", "expireDate"):
            if info.get(k) is not None:
                details[k] = info[k]
    return {
        "ticker": c.code,
        "name": name,
        "kind": kind,
        "kind_label": KIND_LABEL.get(kind, kind),
        "instrument_ref": instrument_ref(kind, c.code),
        "page": "stock" if kind in STOCK_KINDS else "instrument",
        "verified": verified,
        "details": details,
        "match": "CODE",
        "source": "yahoo_market",
    }


def broker_hit(row: dict[str, Any], q: str) -> dict[str, Any] | None:
    """An IBKR contract description -> a search hit (stocks / ETFs / indices in USD only)."""
    sec, sym = str(row.get("sec_type") or "").upper(), str(row.get("symbol") or "").upper()
    name = str(row.get("description") or "") or None
    venue = str(row.get("exchange") or "").upper()
    if not sym or sec not in ("STK", "IND") or sym.endswith(".OLD"):
        return None
    if venue not in (US_INDEX_VENUES if sec == "IND" else US_STOCK_VENUES):
        return None
    if sec == "IND":
        kind, code = "INDEX", f"^{sym}"
    else:
        padded = f" {(name or '').upper()} "
        kind, code = ("ETF" if any(w in padded for w in FUND_WORDS) else "STOCK"), sym
        code = code.replace(" ", ".")  # IBKR BRK B -> BRK.B
    derivatives = [d for d in row.get("derivatives") or [] if d]
    return {
        "ticker": code,
        "name": name,
        "kind": kind,
        "kind_label": KIND_LABEL.get(kind, kind),
        "instrument_ref": instrument_ref(kind, code),
        "page": "stock" if kind in STOCK_KINDS else "instrument",
        "verified": True,
        "details": {
            "exchange": row.get("exchange"),
            "currency": row.get("currency"),
            "derivatives": derivatives,
        },
        "match": "CODE" if sym == q.strip().upper() else "NAME",
        "source": "ibkr",
    }


class InstrumentCodeService:
    def __init__(
        self,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        info: InfoLoader | None = None,
        detail: DetailLoader | None = None,
        broker_search: SearchLoader | None = None,
    ) -> None:
        self._clock = clock
        self._broker_search = broker_search
        self._info = info or _default_info
        self._detail = detail or _default_detail
        self._cache: OrderedDict[str, tuple[datetime, Info | None]] = OrderedDict()

    async def _checked(self, code: str) -> Info | None:
        now = self._clock()
        hit = self._cache.get(code)
        if hit is not None and now - hit[0] < (OK_TTL if hit[1] is not None else MISS_TTL):
            self._cache.move_to_end(code)
            return hit[1]
        info = await self._info(code)  # a vendor error is not cached (reported unverified)
        self._cache[code] = (now, info if info else None)
        while len(self._cache) > MAX_CACHED:
            self._cache.popitem(last=False)
        return info if info else None

    async def lookup(self, q: str) -> ServiceResult[dict[str, Any]]:
        now = self._clock()
        cands = candidates(q)
        if not cands and self._broker_search is None:
            value: dict[str, Any] = {"query": q, "results": [], "flags": ["NOT_A_CODE"]}
            return ServiceResult(ContractStatus.OK, value, Trust.UNVERIFIED, now, flags=FLAGS)
        tasks = [asyncio.ensure_future(self._checked(c.code)) for c in cands]
        broker = (asyncio.ensure_future(self._broker_search(q.strip()))
                  if self._broker_search is not None else None)  # fmt: skip
        done, pending = await asyncio.wait(tasks + ([broker] if broker else []),
                                           timeout=LOOKUP_TIMEOUT)  # fmt: skip
        for t in pending:
            t.cancel()
        hits, errors = [], []
        for c, t in zip(cands, tasks, strict=True):
            info: Info | None = None
            if t in done and t.exception() is None:
                info = t.result()
                if info is None and c.kind not in STOCK_KINDS:
                    continue  # the vendor says this code does not exist
            elif t in done:
                errors.append(f"{c.code}: {type(t.exception()).__name__}")
            else:
                errors.append(f"{c.code}: timeout")
            h = _hit(c, info)
            if h is not None:
                hits.append(h)
        sources = ["yahoo_market"] if cands else []
        if broker is not None:
            if broker in done and broker.exception() is None:
                seen = {h["ticker"].upper() for h in hits}
                for row in broker.result():
                    h = broker_hit(row, q)
                    if h is not None and h["ticker"].upper() not in seen:
                        seen.add(h["ticker"].upper())
                        hits.append(h)
                sources.append("ibkr")
            else:
                why = "timeout" if broker not in done else type(broker.exception()).__name__
                errors.append(f"ibkr search: {why}")
        flags = list(FLAGS) + (["VENDOR_CHECK_FAILED"] if errors else [])
        status = ContractStatus.PARTIAL if errors else ContractStatus.OK
        value = {"query": q, "results": hits, "flags": flags}
        return ServiceResult(status, value, Trust.UNVERIFIED, now, None, tuple(sources),
                             tuple(flags), tuple(errors))  # fmt: skip

    async def quote(self, ref: str) -> ServiceResult[dict[str, Any]]:
        """Quote + history (+ for an option: the contract's row and the edge-v1 checks)."""
        kind, code = parse_ref(ref)
        now = self._clock()
        err: str | None
        try:
            info = await asyncio.wait_for(self._checked(code), QUOTE_CHECK_TIMEOUT)
        except Exception as exc:
            info = None
            err = f"vendor check: {type(exc).__name__}"
        else:
            err = None if info else "vendor does not know this code"
        if info is None:
            value = {"ref": ref, "code": code, "kind": kind, "error": err}
            return ServiceResult(ContractStatus.INSUFFICIENT_DATA, value, Trust.UNVERIFIED, now,
                                 None, ("yahoo_market",), FLAGS, (err or "",))  # fmt: skip
        try:
            body = await asyncio.wait_for(self._detail(code, kind, info), DETAIL_TIMEOUT)
        except Exception as exc:  # the header still shows what the vendor knows
            body = {"errors": {"detail": f"{type(exc).__name__}: {str(exc)[:160]}"}}
        hit = _hit(Candidate(code, kind, None, parse_occ(code) or {} if kind == "OPTION" else {}),
                   info)  # fmt: skip
        value = {**(hit or {}), "ref": ref, "as_of": now.isoformat(), **body}
        errs = tuple(f"{k}: {v}" for k, v in (body.get("errors") or {}).items())
        status = ContractStatus.PARTIAL
        return ServiceResult(status, value, Trust.UNVERIFIED, now, None, ("yahoo_market",),
                             FLAGS, errs)  # fmt: skip


async def _default_info(code: str) -> Info | None:
    from pqp.market_data import instrument_live  # lazy: keeps vendors out of the API import

    return await instrument_live.info(code)


async def _default_detail(code: str, kind: str, info: Info) -> dict[str, Any]:
    from pqp.market_data import instrument_live

    return await instrument_live.detail(code, kind, info)


__all__ = [
    "FUTURE_ROOTS", "INDEX_ALIASES", "Candidate", "InstrumentCodeService", "broker_hit",
    "candidates",
    "instrument_ref", "occ_symbol", "parse_occ", "parse_ref",
]  # fmt: skip
