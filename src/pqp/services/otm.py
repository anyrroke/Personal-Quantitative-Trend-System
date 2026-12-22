"""Deep OTM scanner service (otm-scan-v1; design: docs/project/otm-classification-engine-design.md).

Fetches one underlying's chain through the loader (default: pqp.market_data.otm_live, imported
lazily so the API never loads a provider module), classifies every contract with
pqp.options_edge.otm, runs the scanner against the point-in-time history, then filters, sorts
and pages. The chain is cached per ticker for CACHE_TTL (the feed is ~15 minutes delayed);
concurrent requests share one fetch and a slow first fetch answers COLLECTING.

Research only: every answer carries UNVERIFIED_SIGNAL, NO_ADVICE and UNCALIBRATED_RULES; flow
direction is UNKNOWN without trade-level aggressor data."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter, OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any

from pqp.options_edge.otm import (
    CLASSES,
    DEFAULT_CONFIG,
    SORT_KEYS,
    VERSION,
    OtmConfig,
    OtmFilter,
    OtmRow,
    classify,
    keep,
    ny_date,
    order,
    scan,
    timestamp_flags,
)
from pqp.services.edge import EdgeService
from pqp.services.errors import InvalidRequestError, NotFoundError
from pqp.services.otm_history import OtmHistory, default_dir
from pqp.services.result import ContractStatus, ServiceResult, Trust

log = logging.getLogger(__name__)
CACHE_TTL = timedelta(minutes=5)
MAX_CACHED = 30
WAIT_SECONDS = 8.0
MAX_LIMIT = 500
COLLECTING = "OTM_SCAN_COLLECTING"
BASE_FLAGS = ("UNVERIFIED_SIGNAL", "NO_ADVICE", "UNCALIBRATED_RULES", "FLOW_DIRECTION_UNKNOWN")
Loader = Callable[[str], Awaitable[dict[str, Any]]]


async def _live(symbol: str) -> dict[str, Any]:
    from pqp.market_data import otm_live

    return await otm_live.otm_chain(symbol)


def field_availability(provider: str) -> dict[str, str]:
    """Which fields are real vendor data, model-computed or missing for the chain's provider."""
    if provider == "cboe":
        return {
            "bid_ask": "VENDOR",
            "last": "VENDOR",
            "volume": "VENDOR (day)",
            "open_interest": "VENDOR",
            "iv": "VENDOR",
            "greeks": "VENDOR",
            "prev_close": "VENDOR",
            "trade_level": "NOT_PROVIDED",
            "aggressor_side": "NOT_PROVIDED",
            "multiplier": "NOT_PROVIDED (100 assumed)",
        }
    return {"bid_ask": "VENDOR", "last": "VENDOR", "volume": "VENDOR (day)",
            "open_interest": "VENDOR", "iv": "VENDOR (Yahoo's own)",
            "greeks": "MODEL_COMPUTED (Black-Scholes from the vendor IV)",
            "prev_close": "NOT_PROVIDED", "trade_level": "NOT_PROVIDED",
            "aggressor_side": "NOT_PROVIDED",
            "multiplier": "NOT_PROVIDED (100 assumed)"}  # fmt: skip


class OtmScanService:
    def __init__(
        self,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        loader: Loader | None = None,
        history: OtmHistory | None = None,
        config: OtmConfig = DEFAULT_CONFIG,
        wait_seconds: float = WAIT_SECONDS,
    ) -> None:
        self._clock = clock
        self._loader = loader or _live
        self._history = history if history is not None else OtmHistory(default_dir())
        self._cfg = config
        self._wait = wait_seconds
        self._cache: OrderedDict[str, tuple[datetime, dict[str, Any]]] = OrderedDict()
        self._inflight: dict[str, asyncio.Task[dict[str, Any]]] = {}

    async def _chain(self, sym: str, refresh: bool) -> dict[str, Any] | None:
        now = self._clock()
        hit = self._cache.get(sym)
        if hit and not refresh and sym not in self._inflight and now - hit[0] < CACHE_TTL:
            self._cache.move_to_end(sym)
            return hit[1]
        task = self._inflight.get(sym)
        if task is None:
            task = asyncio.ensure_future(self._collect(sym))
            self._inflight[sym] = task

            def done(_t: asyncio.Task[dict[str, Any]], s: str = sym) -> None:
                self._inflight.pop(s, None)

            task.add_done_callback(done)
        finished, _ = await asyncio.wait({task}, timeout=self._wait)
        return task.result() if finished else None

    async def _collect(self, sym: str) -> dict[str, Any]:
        started = self._clock()
        try:
            got = await self._loader(sym)
        except Exception as exc:  # every source failed: reported, never replaced by fake data
            log.warning("otm scan %s: no source answered: %s", sym, exc)
            return {"error": "DATA_SOURCE_UNAVAILABLE", "detail": str(exc)[:500],
                    "fetched_at": started}  # fmt: skip
        snap = got["snapshot"]
        spot = snap.underlying_price
        rows: list[OtmRow] = []
        expired = 0
        flags: list[str] = list(snap.flags)
        if not spot:
            flags.append("SPOT_UNAVAILABLE")
        else:
            prev = got.get("prev_close") or {}
            for c in snap.contracts:
                row = classify(c, float(spot), started, prev_close=prev.get(c.contract_symbol),
                               cfg=self._cfg)  # fmt: skip
                if row is None:
                    expired += 1
                else:
                    rows.append(row)
        spot_at = got.get("spot_at")
        chain_at = max((c.source_timestamp for c in snap.contracts if c.source_timestamp),
                       default=None)  # fmt: skip
        newest_trade = max((c.trade_timestamp for c in snap.contracts if c.trade_timestamp),
                           default=None)  # fmt: skip
        flags += timestamp_flags(spot_at, newest_trade, self._cfg)
        if got.get("provider") != "cboe":
            flags += ["FALLBACK_PROVIDER", "GREEKS_MODEL_COMPUTED", "EXPIRIES_LIMITED_70_DAYS"]
        # the session the option data describe (its newest trade), not the spot's session
        session = ny_date(newest_trade or spot_at or chain_at or started)
        history = self._history.before(sym, session)
        found = scan(rows, history, self._cfg)
        if rows:
            self._history.record(sym, session, rows)
        if not history:
            flags.append("HISTORY_UNAVAILABLE")
        out = {
            "symbol": sym, "provider": got.get("provider"), "spot": spot,
            "spot_source": snap.underlying_price_source, "spot_at": spot_at,
            "chain_at": chain_at, "newest_trade_at": newest_trade, "fetched_at": started,
            "session": session, "rows": rows, "expired_excluded": expired,
            "clusters": found["clusters"], "history_sessions": found["history_sessions"],
            "history_rules": found["history_rules"], "history_persistent":
            self._history.persistent, "flags": list(dict.fromkeys(flags)),
            "errors": got.get("errors") or {}, "field_availability":
            field_availability(str(got.get("provider"))),
        }  # fmt: skip
        self._cache[sym] = (started, out)
        self._cache.move_to_end(sym)
        while len(self._cache) > MAX_CACHED:
            self._cache.popitem(last=False)
        return out

    def _collecting(self, sym: str) -> ServiceResult[dict[str, Any]]:
        value = {"symbol": sym, "collecting": True, "note": "first fetch still running"}
        return ServiceResult(ContractStatus.INSUFFICIENT_DATA, value, Trust.UNVERIFIED,
                             self._clock(), None, (), (COLLECTING, *BASE_FLAGS))  # fmt: skip

    @staticmethod
    def _unavailable(sym: str, got: dict[str, Any]) -> ServiceResult[dict[str, Any]]:
        value: dict[str, Any] = {"symbol": sym, "error": "DATA_SOURCE_UNAVAILABLE",
                                 "detail": got.get("detail"),
                 "rows": [], "total": 0}  # fmt: skip
        return ServiceResult(ContractStatus.INSUFFICIENT_DATA, value, Trust.UNVERIFIED,
                             got.get("fetched_at"), None, (),
                             ("DATA_SOURCE_UNAVAILABLE", *BASE_FLAGS),
                             (str(got.get("detail") or "no source"),))  # fmt: skip

    async def scan(
        self,
        symbol: str,
        flt: OtmFilter | None = None,
        sort: str = "premium",
        descending: bool = True,
        limit: int = 100,
        refresh: bool = False,
    ) -> ServiceResult[dict[str, Any]]:
        sym = EdgeService.normalize(symbol)
        if sort not in SORT_KEYS:
            raise InvalidRequestError(f"sort must be one of {sorted(SORT_KEYS)}")
        flt = flt or OtmFilter()
        bad = [c for c in flt.classes if c not in CLASSES]
        if bad:
            raise InvalidRequestError(f"unknown classification(s): {bad}")
        limit = max(1, min(limit, MAX_LIMIT))
        got = await self._chain(sym, refresh)
        if got is None:
            return self._collecting(sym)
        if "error" in got:
            return self._unavailable(sym, got)
        rows: list[OtmRow] = got["rows"]
        kept = order([r for r in rows if keep(r, flt)], sort, descending)
        by_class = Counter(r.classification for r in rows)
        value: dict[str, Any] = {
            **{k: v for k, v in got.items() if k != "rows"},
            "version": VERSION,
            "counts": {"contracts": len(rows), "expired_excluded": got["expired_excluded"],
                       "matched": len(kept), "by_class": dict(by_class),
                       "invalid": sum(r.quality == "INVALID" for r in rows),
                       "with_signals": sum(bool(r.signals) for r in rows)},
            "rows": [r.as_dict() for r in kept[:limit]],
            "total": len(kept),
            "filter": asdict(flt), "sort": sort, "descending": descending, "limit": limit,
            "config": asdict(self._cfg),
            "note": "Research only, not investment advice. Cboe delayed quotes (~15 min, "
                    "unofficial). Direction of flow is unknown without trade-level data.",
        }  # fmt: skip
        status = ContractStatus.OK
        if not rows:
            status = ContractStatus.INSUFFICIENT_DATA
            value["error"] = "NO_DATA"
        elif any(
            f in got["flags"]
            for f in (
                "FALLBACK_PROVIDER",
                "HISTORY_UNAVAILABLE",
                "SOURCE_TIMESTAMP_MISMATCH",
                "SPOT_TIME_UNKNOWN",
            )
        ):
            status = ContractStatus.PARTIAL  # fmt: skip
        flags = (*BASE_FLAGS, *got["flags"], *(["NO_DATA"] if not rows else []))
        sources = (f"{got['provider']} options (delayed)",)
        errors = tuple(f"{k}: {v}" for k, v in got["errors"].items())
        as_of = got["spot_at"] or got["fetched_at"]
        return ServiceResult(status, value, Trust.UNVERIFIED, as_of, got.get("chain_at"),
                             sources, tuple(dict.fromkeys(flags)), errors)  # fmt: skip

    async def contract(self, symbol: str, code: str) -> ServiceResult[dict[str, Any]]:
        sym = EdgeService.normalize(symbol)
        got = await self._chain(sym, False)
        if got is None:
            return self._collecting(sym)
        if "error" in got:
            return self._unavailable(sym, got)
        row = next((r for r in got["rows"] if r.contract == code.strip().upper()), None)
        if row is None:
            raise NotFoundError(f"{sym} option contract", code)
        series = self._history.series(sym, row.contract, got["session"])
        value = {
            **row.as_dict(),
            "iv_history": [{"session": p.session.isoformat(), "iv": p.iv, "volume": p.volume,
                            "open_interest": p.open_interest} for p in series],
            "iv_history_note": None if series else "IV_HISTORY_UNAVAILABLE",
            "multi_leg_note": "Same-expiry contracts with near-identical volume; a spread or "
            "straddle is possible, the direction cannot be confirmed."
            if row.multi_leg_partners else None,
            "spot_source": got["spot_source"], "spot_at": got["spot_at"],
            "provider": got["provider"], "field_availability": got["field_availability"],
            "version": VERSION,
        }  # fmt: skip
        flags = (*BASE_FLAGS, *got["flags"])
        return ServiceResult(ContractStatus.OK, value, Trust.UNVERIFIED,
                             got["spot_at"] or got["fetched_at"], got.get("chain_at"),
                             (f"{got['provider']} options (delayed)",),
                             tuple(dict.fromkeys(flags)))  # fmt: skip


__all__ = ["CACHE_TTL", "COLLECTING", "OtmFilter", "OtmScanService", "field_availability"]
