"""Runtime sources for broker-data-v1 (pqp.services.broker_data) and the IBKR symbol search.

Built only from what PQP_DATA_SOURCES names (explicit opt-in, like the live hub): `longbridge`
(needs its three credentials), `ibkr` (a running, user-logged-in IB Gateway / TWS; read-only
socket) and `yahoo`. Order: Longbridge -> IBKR -> Yahoo for stocks and ETFs; IBKR -> Yahoo for
indices. Each provider instance here is separate from the live hub's; the IBKR one connects with
its own client id (IB_CLIENT_ID + 7) so it never collides with the hub's connection.
Read-only: quotes, bars, option definitions and contract search only."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from pqp.core.config import Settings, get_settings
from pqp.core.enums import AssetType, Interval, VerificationStatus
from pqp.market_data.providers.base import BarsRequest, SymbolRef
from pqp.runtime.data_sources import _adapter, _has, _limits, configured_names

log = logging.getLogger(__name__)

ORDER = ("longbridge", "ibkr", "yahoo")
INDEX_ORDER = ("ibkr", "yahoo")
OPTION_ORDER = ("longbridge", "ibkr")
IBKR_CLIENT_OFFSET = 7
LB_KEYS = ("longport_app_key", "longport_app_secret", "longport_access_token")
INTERVALS = {"1d": Interval.D1, "1h": Interval.H1, "15m": Interval.M15, "5m": Interval.M5}


def vendor_symbol(source: str, symbol: str, kind: str) -> str:
    """NVDA / BRK.B / ^SPX in each vendor's spelling."""
    bare = symbol.lstrip("^")
    if source == "longbridge":
        return f"{bare}.US"
    if source == "ibkr":
        return bare.replace(".", " ")  # IBKR writes share classes with a space (BRK B)
    return symbol.replace(".", "-") if kind != "INDEX" else symbol  # Yahoo: BRK-B, ^SPX


def _ref(source: str, symbol: str, kind: str) -> SymbolRef:
    attrs: dict[str, Any] = {"currency": "USD"}
    if source == "ibkr":
        attrs |= ({"sec_type": "IND", "exchange": "CBOE"} if kind == "INDEX"
                  else {"sec_type": "STK", "exchange": "SMART"})  # fmt: skip
    asset = AssetType.INDEX if kind == "INDEX" else AssetType.STOCK
    return SymbolRef(instrument_id=0, vendor_symbol=vendor_symbol(source, symbol, kind),
                     asset_type=asset, verification=VerificationStatus.UNVERIFIED,
                     attributes=attrs)  # fmt: skip


def _num(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _iso(v: Any) -> str | None:
    return v.isoformat() if isinstance(v, datetime) else (str(v) if v is not None else None)


def _enum(v: Any) -> str | None:
    return getattr(v, "value", None) or (str(v) if v is not None else None)


def quote_row(obs: Any) -> dict[str, Any]:
    q = obs.quote
    return {"last": _num(q.last_price), "prev_close": _num(q.prev_close), "open": _num(q.open),
            "high": _num(q.high), "low": _num(q.low), "bid": _num(q.bid), "ask": _num(q.ask),
            "volume": _num(q.volume), "change_pct": _num(q.change_pct),
            "vendor_symbol": obs.vendor_symbol, "currency": obs.currency,
            "exchange": obs.exchange, "feed": _enum(obs.feed),
            "entitlement": _enum(obs.entitlement), "timestamp": _iso(q.source_ts),
            "timestamp_basis": _enum(obs.timestamp_basis),
            "received_at": _iso(q.received_at)}  # fmt: skip


def bar_rows(series: Any) -> list[dict[str, Any]]:
    return [{"t": _iso(b.bar_start_ts), "o": _num(b.open), "h": _num(b.high), "l": _num(b.low),
             "c": _num(b.close), "v": _num(b.volume)} for b in series.bars]  # fmt: skip


class BrokerSources:
    """Implements pqp.services.broker_data.BrokerBackend over real read-only providers."""

    def __init__(self, providers: Mapping[str, Any], clock: Any = None) -> None:
        self._p = dict(providers)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._connecting: dict[str, asyncio.Future[None]] = {}

    async def _ready(self, source: str) -> Any:
        """The provider, connected. A socket provider (IBKR) connects in a task of its own that
        a caller's timeout cannot cancel (a cut handshake leaves the gateway client id taken
        and every later request hanging); a failed attempt is retried on the next call."""
        p = self._p[source]
        connect = getattr(p, "ensure_connected", None)
        if connect is None:
            return p
        task = self._connecting.get(source)
        if task is None or (task.done() and task.exception() is not None):
            task = self._connecting[source] = asyncio.ensure_future(connect())
        await asyncio.shield(task)
        return p

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._p)

    def sources(self, section: str, kind: str) -> tuple[str, ...]:
        order: tuple[str, ...] = (OPTION_ORDER if section == "options"
                                  else INDEX_ORDER if kind == "INDEX" else ORDER)  # fmt: skip
        if section == "options" and kind == "INDEX":
            order = ("ibkr",)
        return tuple(n for n in order if n in self._p)

    async def quote(self, source: str, symbol: str, kind: str) -> dict[str, Any] | None:
        batch = await (await self._ready(source)).get_quotes((_ref(source, symbol, kind),))
        if not batch.observations:
            if batch.unavailable:
                raise LookupError("; ".join(str(u) for u in batch.unavailable)[:200])
            return None
        return quote_row(batch.observations[0])

    async def bars(self, source: str, symbol: str, kind: str, interval: str,
                   days: int) -> list[dict[str, Any]]:  # fmt: skip
        now = self._clock()
        req = BarsRequest(symbol=_ref(source, symbol, kind), interval=INTERVALS[interval],
                          start=now - timedelta(days=days), end=now)  # fmt: skip
        return bar_rows(await (await self._ready(source)).get_historical_bars(req))

    async def bar_series(self, source: str, symbol: str, kind: str, interval: str,
                         days: int) -> dict[str, Any]:  # fmt: skip
        """Bars plus the vendor's price basis (the hint's momentum needs both)."""
        now = self._clock()
        req = BarsRequest(symbol=_ref(source, symbol, kind), interval=INTERVALS[interval],
                          start=now - timedelta(days=days), end=now)  # fmt: skip
        s = await (await self._ready(source)).get_historical_bars(req)
        basis = getattr(s.adjustment, "value", s.adjustment)
        return {"rows": bar_rows(s), "basis": str(basis)}

    async def option_expiries(self, source: str, symbol: str) -> list[str]:
        p = await self._ready(source)
        if source == "longbridge":
            return [
                d.isoformat()
                for d in await p.option_expiries(vendor_symbol(source, symbol, "STOCK"))
            ]
        kind = "INDEX" if symbol.startswith("^") else "STOCK"  # SPX options sit on the index
        rows = await p.option_definitions(_ref(source, symbol, kind))
        exp = sorted({e for r in rows for e in r.get("expirations", [])})
        today = self._clock().strftime("%Y%m%d")
        return [f"{e[:4]}-{e[4:6]}-{e[6:8]}" for e in exp if e >= today]

    async def search(self, pattern: str) -> list[dict[str, Any]]:
        """IBKR contract search (symbol or company name); US dollar listings only."""
        if "ibkr" not in self._p:
            return []
        rows = await (await self._ready("ibkr")).search_symbols(pattern)
        return [r for r in rows if r.get("currency") == "USD"]


def build_providers(settings: Settings, names: Sequence[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in ORDER:
        if name not in names:
            continue
        if name == "longbridge" and not all(_has(settings, k) for k in LB_KEYS):
            log.warning("broker data: longbridge named but its credentials are missing")
            continue
        try:
            if name == "longbridge":
                out[name] = _adapter(name)(settings, limits=_limits(name))
            elif name == "ibkr":
                own = settings.model_copy(
                    update={"ib_client_id": settings.ib_client_id + IBKR_CLIENT_OFFSET}
                )
                out[name] = _adapter(name)(own)
            else:
                out[name] = _adapter(name)(settings)
        except Exception as exc:  # an SDK that cannot load leaves the others working
            log.warning("broker data: %s not available (%s)", name, type(exc).__name__)
    return out


def broker_sources(env: Mapping[str, str] | None = None) -> BrokerSources | None:
    providers = build_providers(get_settings(), configured_names(env))
    if not providers:
        return None
    log.info("broker data: %s (read-only, on demand)", ", ".join(providers))
    return BrokerSources(providers)


__all__ = ["BrokerSources", "bar_rows", "broker_sources", "build_providers", "quote_row",
           "vendor_symbol"]  # fmt: skip
