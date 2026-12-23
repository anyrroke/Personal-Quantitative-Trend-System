"""CTA-1 service (`cta-v1`; design docs/project/cta1-design.md). Research signals and SIMULATED
positions only - no broker, no order, no database write.

Bars come from the loader (default pqp.market_data.cta_live, imported lazily so the API never
loads a provider module), are cached per symbol for CACHE_TTL, and a slow first fetch answers
COLLECTING (the page polls). All numerics are pqp.strategies.cta (deterministic Python)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import os
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from pqp.services.errors import InvalidRequestError, NotFoundError
from pqp.services.result import ContractStatus, ServiceResult, Trust
from pqp.strategies.cta import (
    backtest,
    breakout,
    ensemble,
    execution_signals,
    momentum,
    moving_average,
    multi_timeframe,
    portfolio_risk,
    regime_detector,
    reporting,
    walk_forward,
)
from pqp.strategies.cta.config import TIMEFRAMES, VERSION, CtaConfig, normalize_symbol
from pqp.strategies.cta.data_adapter import CBar, Series, extended, make_series, regular, resample
from pqp.strategies.cta.position_sizing import adv_dollars, size

log = logging.getLogger(__name__)
CACHE_TTL = timedelta(minutes=15)
BT_TTL = timedelta(hours=6)
MAX_CACHED = 60
WAIT_SECONDS = 4.0  # well inside the 10 s API request timeout
CONCURRENCY = 4
MAX_SYMBOLS = 30
COLLECTING = "CTA_COLLECTING"
BASE_FLAGS = ("UNVERIFIED_SIGNAL", "NO_ADVICE", "UNCALIBRATED_RULES", "SIMULATED_POSITIONS_ONLY")
SORTS = ("trend_score", "momentum", "strength", "confidence", "volatility", "symbol")
SYMBOL_RE = r"^[A-Za-z0-9.\-^]{1,12}$"
Loader = Callable[[str], Awaitable[dict[str, Any]]]
UNIVERSE_FILE = Path(__file__).resolve().parents[3] / "config" / "cta_universe.yaml"


@dataclass(frozen=True)
class Universe:
    """Default observation pool, sectors, index ETFs and ticker aliases (configuration)."""

    version: str
    symbols: tuple[str, ...]
    sectors: Mapping[str, str]
    indexes: frozenset[str]
    aliases: Mapping[str, str]
    source: str

    def sector(self, sym: str) -> str:
        return self.sectors.get(sym, "Other")


def load_universe(path: Path | None = None) -> Universe:
    """Read config/cta_universe.yaml (or PQP_CTA_UNIVERSE_FILE). A missing file gives an empty
    pool: symbols must then be typed on the page; nothing is invented."""
    import yaml

    p = Path(os.environ.get("PQP_CTA_UNIVERSE_FILE") or path or UNIVERSE_FILE)
    if not p.is_file():
        log.warning("cta: universe file %s not found; empty default pool", p)
        return Universe("missing", (), {}, frozenset(), {}, str(p))
    doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    rows = doc.get("symbols") or []
    syms = tuple(str(r["symbol"]).strip().upper() for r in rows)
    if len(set(syms)) != len(syms):
        raise ValueError(f"{p}: duplicate symbols")
    return Universe(
        str(doc.get("version") or "unversioned"),
        syms,
        {str(r["symbol"]).upper(): str(r.get("sector") or "Other") for r in rows},
        frozenset(str(r["symbol"]).upper() for r in rows if r.get("index")),
        {str(k).upper(): str(v).upper() for k, v in (doc.get("aliases") or {}).items()},
        p.name,
    )


async def _live(symbol: str) -> dict[str, Any]:
    from pqp.market_data import cta_live

    return await cta_live.load_symbol(symbol)


def _bounds(d: date) -> tuple[datetime, datetime] | None:
    from pqp.calendar import get_calendar

    s = get_calendar().session(d)
    return None if s is None else (s.regular_open, s.regular_close)


def jsonable(x: Any) -> Any:
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, (datetime, date)):
        return x.isoformat()
    if isinstance(x, dict):
        return {str(k): jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [jsonable(v) for v in x]
    return x


def _bars(rows: Sequence[dict[str, Any]]) -> list[CBar]:
    return [
        CBar(
            r["ts"],
            r["open"],
            r["high"],
            r["low"],
            r["close"],
            r["volume"],
            r.get("session") or "REGULAR",
            r.get("day"),
        )
        for r in rows
    ]


def build_bundle(sym: str, raw: dict[str, Any], cfg: CtaConfig) -> dict[str, Any]:
    """Raw loader output -> cleaned series + every daily block (CPU work, run in a thread)."""
    errors = dict(raw.get("errors") or {})
    d = raw.get("1d")
    if not d or not d.get("bars"):
        return {
            "symbol": sym,
            "error": "DATA_SOURCE_UNAVAILABLE",
            "detail": errors.get("1d") or "no daily bars",
            "errors": errors,
        }
    s = make_series(
        sym, "1d", _bars(d["bars"]), [r.get("adj_close") for r in d["bars"]], d.get("expected_days")
    )
    flags = list(s.flags)
    if len(s) < cfg.warmup:
        flags.append(f"SHORT_HISTORY:{len(s)} daily bars < {cfg.warmup} (250-day items missing)")
    tf: dict[str, list[CBar]] = {"1d": s.bars}
    ext: list[CBar] = []
    quality: dict[str, Any] = {"1d": s.quality}
    for key, iv_min, out_min, out_key in (("1h", 60, 240, "4h"), ("15m", 15, 30, "30m")):
        part = raw.get(key)
        if not part:
            flags.append(f"NO_INTRADAY:{key}")
            continue
        bars = _bars(part["bars"])
        reg = regular(bars)
        tf[key] = reg
        ext = extended(bars) if key == "15m" or not ext else ext
        rs, inc = resample(reg, out_min, iv_min, _bounds)
        tf[out_key] = rs
        sessions = {k: sum(1 for b in bars if b.session == k) for k in ("PRE", "REGULAR", "POST")}
        quality[key] = {
            "bars": len(bars),
            "sessions": sessions,
            "first": bars[0].ts if bars else None,
            "last": bars[-1].ts if bars else None,
        }
        quality[out_key] = {
            "bars": len(rs),
            "incomplete_dropped": inc,
            "built_from": f"regular-session {key}",
        }
    blocks = ensemble.daily_blocks(s, cfg)
    mtf = multi_timeframe.combine(tf, cfg, ext)
    return {
        "symbol": sym,
        "series": s,
        "timeframes": tf,
        "extended": ext,
        "blocks": blocks,
        "mtf": mtf,
        "flags": flags,
        "quality": quality,
        "errors": errors,
        "forming": (d.get("forming") or None),
        "fetched_at": raw.get("fetched_at"),
    }


class CtaService:
    def __init__(
        self,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        loader: Loader | None = None,
        config: CtaConfig | None = None,
        wait_seconds: float = WAIT_SECONDS,
        universe: Universe | None = None,
    ) -> None:
        self._clock = clock
        self._loader = loader or _live
        self.universe = universe or load_universe()
        base = config or CtaConfig()
        self.cfg = base if base.universe else base.with_(universe=self.universe.symbols)
        self._wait = wait_seconds
        self._cache: OrderedDict[str, tuple[datetime, dict[str, Any]]] = OrderedDict()
        self._inflight: dict[str, asyncio.Task[dict[str, Any]]] = {}
        self._bt: dict[str, tuple[datetime, dict[str, Any]]] = {}
        self._bt_inflight: dict[str, asyncio.Task[dict[str, Any]]] = {}
        self._sem: asyncio.Semaphore | None = None

    # ---- data -------------------------------------------------------------------------
    def _symbols(self, symbols: str | None) -> list[str]:
        if not symbols:
            if not self.cfg.universe:
                raise InvalidRequestError(
                    "no default CTA pool configured (config/cta_universe.yaml); give symbols"
                )
            return list(self.cfg.universe)
        out = []
        for s in symbols.split(","):
            s = normalize_symbol(s, self.universe.aliases)
            if not s:
                continue
            if not all(ch.isalnum() or ch in ".-^" for ch in s) or len(s) > 12:
                raise InvalidRequestError(f"invalid symbol {s!r}")
            out.append(s)
        out = list(dict.fromkeys(out))
        if not out:
            raise InvalidRequestError("no symbols")
        if len(out) > MAX_SYMBOLS:
            raise InvalidRequestError(f"at most {MAX_SYMBOLS} symbols")
        return out

    async def _collect(self, sym: str) -> dict[str, Any]:
        if self._sem is None:
            self._sem = asyncio.Semaphore(CONCURRENCY)
        started = self._clock()
        async with self._sem:
            try:
                raw = await self._loader(sym)
            except Exception as exc:  # reported, never replaced by fake data
                log.warning("cta %s: loader failed: %s", sym, exc)
                return {
                    "symbol": sym,
                    "error": "DATA_SOURCE_UNAVAILABLE",
                    "detail": str(exc)[:300],
                    "fetched_at": started,
                }
        b = await asyncio.to_thread(build_bundle, sym, raw, self.cfg)
        b.setdefault("fetched_at", started)
        if "error" not in b:
            self._cache[sym] = (started, b)
            self._cache.move_to_end(sym)
            while len(self._cache) > MAX_CACHED:
                self._cache.popitem(last=False)
        return b

    def _task(self, sym: str, refresh: bool) -> asyncio.Task[dict[str, Any]] | dict[str, Any]:
        hit = self._cache.get(sym)
        if hit and not refresh and self._clock() - hit[0] < CACHE_TTL:
            return hit[1]
        task = self._inflight.get(sym)
        if task is None:
            task = asyncio.ensure_future(self._collect(sym))
            self._inflight[sym] = task

            def done(_t: asyncio.Task[dict[str, Any]], s: str = sym) -> None:
                self._inflight.pop(s, None)

            task.add_done_callback(done)
        return task

    async def bundles(
        self, syms: Sequence[str], refresh: bool = False
    ) -> tuple[dict[str, dict[str, Any]], list[str]]:
        """(ready bundles incl. error bundles, symbols still collecting)."""
        got: dict[str, dict[str, Any]] = {}
        tasks: dict[str, asyncio.Task[dict[str, Any]]] = {}
        for s in syms:
            t = self._task(s, refresh)
            if isinstance(t, dict):
                got[s] = t
            else:
                tasks[s] = t
        if tasks:
            await asyncio.wait(set(tasks.values()), timeout=self._wait)
        pending = []
        for s, t in tasks.items():
            if t.done():
                got[s] = t.result()
            else:
                pending.append(s)
        return got, pending

    # ---- views ------------------------------------------------------------------------
    def _result(
        self,
        value: dict[str, Any],
        flags: Sequence[str],
        pending: Sequence[str],
        as_of: datetime | None,
        errors: Sequence[str] = (),
    ) -> ServiceResult[Any]:
        fl = list(dict.fromkeys([*BASE_FLAGS, *flags]))
        if pending:
            fl.insert(0, COLLECTING)
            value["collecting"] = list(pending)
        status = ContractStatus.PARTIAL
        return ServiceResult(
            status,
            jsonable(value),
            Trust.UNVERIFIED,
            as_of or self._clock(),
            self._clock(),
            ("yahoo (delayed, split + dividend adjusted)",),
            tuple(fl),
            tuple(errors),
        )

    def _row(self, b: dict[str, Any], equity: float) -> dict[str, Any]:
        s: Series = b["series"]
        blk = b["blocks"]
        cfg = self.cfg
        t = len(s) - 1
        snap = ensemble.snapshot(s, blk, cfg, t, b["mtf"])
        vb = blk["vol"]
        sz = size(
            equity,
            s.closes[t],
            vb["atr"][t],
            vb["sizing_vol"][t],
            snap["composite"],
            snap["regime"],
            adv_dollars(s.closes, s.volumes, cfg.adv_window, t),
            cfg,
        )
        hv = vb.get("hv20", [None])[t]
        pct, _ = regime_detector._pct_rank(vb.get("hv20", []), t, cfg.regime_lookback)
        br = blk["breakout"]
        recent = []
        for key in ("fast", "slow"):
            ev = breakout._last_event(br[f"{key}_events"], t)
            if ev and ev["bars_ago"] <= 5:
                recent.append({"system": key, **ev})
        prev = ensemble.snapshot(s, blk, cfg, t - 1, None) if t > 0 else None
        act = execution_signals.action(
            prev["direction"] if prev else None,
            snap["direction"],
            snap["references"],
            snap["confidence_label"],
        )
        f = s.adj_factor_last or 1.0
        return {
            "symbol": s.symbol,
            "sector": self.universe.sector(s.symbol),
            "is_index": s.symbol in self.universe.indexes,
            "date": (s.bars[t].day or s.bars[t].ts.date()),
            "close": s.closes[t] / f,
            "trend_score": snap["trend_score"],
            "composite": snap["composite"],
            "direction": snap["direction"],
            "strength": snap["strength"],
            "strength_label": snap["strength_label"],
            "confidence": snap["confidence"],
            "confidence_label": snap["confidence_label"],
            "regime": snap["regime"],
            "momentum": blk["families"]["momentum"][t],
            "momentum_lookbacks": {lb: col[t] for lb, col in blk["mom_cols"].items()},
            "moving_average": blk["families"]["moving_average"][t],
            "breakout": br["score"][t],
            "breakout_strength": br["strength"][t],
            "recent_breakouts": recent,
            "vol_trend": blk["families"]["vol_trend"][t],
            "multi_timeframe": b["mtf"]["score"],
            "long_term": b["mtf"]["long_term"],
            "short_term": b["mtf"]["short_term"],
            "timeframes": {r["timeframe"]: r["score"] for r in b["mtf"]["timeframes"]},
            "atr_pct": vb["atr_pct"][t],
            "hv20": hv,
            "hv60": vb.get("hv60", [None])[t],
            "ewma_vol": vb["ewma"][t],
            "sizing_vol": vb["sizing_vol"][t],
            "vol_percentile": pct,
            "references": snap["references"],
            "position": sz.as_dict(),
            "action": act,
            "flags": b["flags"] + b["mtf"]["flags"],
        }

    async def rows(
        self, symbols: Sequence[str], equity: float = 1_000_000.0, refresh: bool = False
    ) -> tuple[dict[str, dict[str, Any]], dict[str, str], list[str]]:
        """Per-symbol signal rows for other modules (Phase 11 coordination): (rows, errors,
        still collecting). The same `_row` the overview shows; nothing is recomputed."""
        syms = [normalize_symbol(s, self.universe.aliases) for s in symbols]
        got, pending = await self.bundles([s for s in dict.fromkeys(syms) if s], refresh)
        rows: dict[str, dict[str, Any]] = {}
        errors: dict[str, str] = {}
        ready = {s: b for s, b in got.items() if "error" not in b}
        for s, b in got.items():
            if "error" in b:
                errors[s] = f"{b['error']} ({b.get('detail')})"
        computed = await asyncio.to_thread(
            lambda: {s: self._row(b, equity) | {"config": {"version": VERSION}}
                     for s, b in ready.items()})  # fmt: skip
        rows.update(computed)
        return rows, errors, pending

    async def overview(
        self,
        symbols: str | None = None,
        sector: str | None = None,
        timeframe: str | None = None,
        direction: str | None = None,
        sort: str = "trend_score",
        equity: float = 1_000_000.0,
        refresh: bool = False,
    ) -> ServiceResult[Any]:
        if sort not in SORTS:
            raise InvalidRequestError(f"sort must be one of {SORTS}")
        if timeframe is not None and timeframe not in TIMEFRAMES:
            raise InvalidRequestError(f"timeframe must be one of {TIMEFRAMES}")
        syms = self._symbols(symbols)
        got, pending = await self.bundles(syms, refresh)
        rows, errors, flags = [], [], []
        for s in syms:
            b = got.get(s)
            if b is None:
                continue
            if "error" in b:
                errors.append(f"{s}: {b['error']} ({b.get('detail')})")
                rows.append(
                    {
                        "symbol": s,
                        "error": b["error"],
                        "detail": b.get("detail"),
                        "sector": self.universe.sector(s),
                    }
                )
                continue
            rows.append(await asyncio.to_thread(self._row, b, equity))
        ok = [r for r in rows if "error" not in r]
        if sector:
            ok = [r for r in ok if r["sector"].lower() == sector.lower()]
        if direction:
            ok = [r for r in ok if r["direction"] == direction.upper()]
        key = {
            "trend_score": "trend_score",
            "momentum": "momentum",
            "strength": "strength",
            "confidence": "confidence",
            "volatility": "sizing_vol",
        }.get(sort)
        if timeframe:
            for r in ok:
                r["selected_timeframe_score"] = r["timeframes"].get(timeframe)
            key = "selected_timeframe_score"
        if sort == "symbol":
            ok.sort(key=lambda r: r["symbol"])
        else:
            k2 = key or "trend_score"
            ok.sort(key=lambda r: (r.get(k2) is None, -(r.get(k2) or 0.0)))
        regimes: dict[str, int] = {}
        dirs: dict[str, int] = {}
        for r in ok:
            regimes[str(r["regime"])] = regimes.get(str(r["regime"]), 0) + 1
            dirs[r["direction"]] = dirs.get(r["direction"], 0) + 1
        value = {
            "version": VERSION,
            "params_hash": self.cfg.params_hash(),
            "rows": ok,
            "failed": [r for r in rows if "error" in r],
            "regime_counts": regimes,
            "direction_counts": dirs,
            "indexes": [r for r in ok if r["is_index"]],
            "breakouts": [{"symbol": r["symbol"], **e} for r in ok for e in r["recent_breakouts"]],
            "momentum_ranking": sorted(
                (
                    {
                        "symbol": r["symbol"],
                        "momentum": r["momentum"],
                        "lookbacks": r["momentum_lookbacks"],
                    }
                    for r in ok
                ),
                key=lambda x: (x["momentum"] is None, -(x["momentum"] or 0.0)),
            ),
            "filters": {
                "symbols": syms,
                "sector": sector,
                "timeframe": timeframe,
                "direction": direction,
                "sort": sort,
                "equity": equity,
            },
            "sectors": sorted(set(self.universe.sectors.values())),
            "universe_version": self.universe.version,
        }
        if errors:
            flags.append("SOME_SYMBOLS_UNAVAILABLE")
        return self._result(value, flags, pending, None, errors)

    async def signal(
        self, symbol: str, equity: float = 1_000_000.0, refresh: bool = False
    ) -> ServiceResult[Any]:
        sym = self._symbols(symbol)[0]
        got, pending = await self.bundles([sym], refresh)
        b = got.get(sym)
        if b is None:
            return self._result({"symbol": sym}, [], pending, None)
        if "error" in b:
            return ServiceResult(
                ContractStatus.INSUFFICIENT_DATA,
                jsonable({"symbol": sym, "error": b["error"], "detail": b.get("detail")}),
                Trust.UNVERIFIED,
                self._clock(),
                None,
                (),
                ("DATA_SOURCE_UNAVAILABLE", *BASE_FLAGS),
                (str(b.get("detail")),),
            )
        value = await asyncio.to_thread(self._detail, b, equity)
        return self._result(value, b["flags"], [], None)

    def _detail(self, b: dict[str, Any], equity: float) -> dict[str, Any]:
        s: Series = b["series"]
        blk = b["blocks"]
        cfg = self.cfg
        t = len(s) - 1
        row = self._row(b, equity)
        snap = ensemble.snapshot(s, blk, cfg, t, b["mtf"])
        c = s.closes
        f = s.adj_factor_last or 1.0
        n = min(len(s), 260)
        chart = [
            {
                "date": (x.day or x.ts.date()),
                "open": x.open / f,
                "high": x.high / f,
                "low": x.low / f,
                "close": x.close / f,
                "composite": None,
            }
            for x in s.bars[-n:]
        ]
        comp = ensemble.composite_series(blk, cfg)
        for i, p in enumerate(chart):
            p["composite"] = comp[len(s) - n + i]
            p["regime"] = blk["regime"]["regime"][len(s) - n + i]
        return {
            **row,
            "explanation": {
                "momentum": momentum.explain(c, blk["mom_cols"], blk["families"]["momentum"][t], t),
                "moving_average": moving_average.explain(
                    c, blk["avgs"], blk["vol"]["atr"], blk["families"]["moving_average"][t], cfg, t
                ),
                "breakout": breakout.explain(c, s.highs, s.lows, blk["breakout"], cfg, t),
                "vol_trend": {
                    "family": "vol_trend",
                    "score": blk["families"]["vol_trend"][t],
                    "method": f"(close - EMA{cfg.vol_trend_ema}) / ATR / "
                    f"{cfg.vol_trend_atr_scale}, clipped",
                },
                "regime": regime_detector.explain(blk["regime"], cfg, t),
                "multi_timeframe": b["mtf"],
                "ensemble": {
                    k: snap[k] for k in ("contributions", "missing_families", "correlation")
                },
            },
            "chart": chart,
            "data_quality": b["quality"],
            "errors": b["errors"],
            "forming_bar": b.get("forming"),
            "config": cfg.record(),
        }

    async def portfolio(
        self, symbols: str | None = None, equity: float = 1_000_000.0, refresh: bool = False
    ) -> ServiceResult[Any]:
        syms = self._symbols(symbols)
        got, pending = await self.bundles(syms, refresh)
        ready = {s: b for s, b in got.items() if "error" not in b}
        value = await asyncio.to_thread(self._portfolio, ready, equity)
        value["failed"] = [s for s, b in got.items() if "error" in b]
        return self._result(value, value.pop("flags"), pending, None)

    def _portfolio(self, ready: dict[str, dict[str, Any]], equity: float) -> dict[str, Any]:
        cfg = self.cfg
        hs: list[portfolio_risk.Holding] = []
        rows = []
        for s, b in ready.items():
            r = self._row(b, equity)
            w = r["position"]["weight"]
            ser: Series = b["series"]
            rets = {}
            for i in range(max(1, len(ser) - 260), len(ser)):
                d = ser.bars[i].day or ser.bars[i].ts.date()
                rets[d] = ser.closes[i] / ser.closes[i - 1] - 1
            stop = r["position"]["components"].get("stop_distance_pct")
            hs.append(portfolio_risk.Holding(s, w, r["sector"], stop, rets, r["is_index"]))
            rows.append(
                {
                    "symbol": s,
                    "sector": r["sector"],
                    "direction": r["direction"],
                    "weight": w,
                    "binding": r["position"]["binding"],
                    "trend_score": r["trend_score"],
                    "regime": r["regime"],
                }
            )
        gross = sum(abs(h.weight) for h in hs)
        net = sum(h.weight for h in hs)
        k = 1.0
        if gross > cfg.max_gross:
            k = min(k, cfg.max_gross / gross)
        if abs(net) > cfg.max_net:
            k = min(k, cfg.max_net / abs(net))
        scaled = [
            portfolio_risk.Holding(
                h.symbol, h.weight * k, h.sector, h.stop_distance, h.returns, h.is_index
            )
            for h in hs
        ]
        curve = None
        if ready:
            series = {s: b["series"] for s, b in ready.items()}
            blocks = {s: b["blocks"] for s, b in ready.items()}
            last = max((x.bars[-1].day or x.bars[-1].ts.date()) for x in series.values())
            bt = backtest.run(
                series, cfg, "ensemble", start=last - timedelta(days=365), blocks=blocks
            )
            curve = bt.equity
        ass = portfolio_risk.assess(scaled, cfg, equity_curve=curve)
        for r, h in zip(rows, scaled, strict=True):
            r["weight_after_caps"] = h.weight
        return {
            "version": VERSION,
            "positions": rows,
            "caps_scale": k,
            "risk": ass,
            "equity": equity,
            "flags": ["DRAWDOWN_FROM_ONE_YEAR_SIMULATION"],
        }

    # ---- back-test ----------------------------------------------------------------------
    async def backtest(
        self,
        symbols: str | None,
        start: date | None = None,
        end: date | None = None,
        walk: bool = True,
        sens: bool = True,
        refresh: bool = False,
    ) -> ServiceResult[Any]:
        syms = self._symbols(symbols)
        key = hashlib.sha256(
            f"{syms}|{start}|{end}|{walk}|{sens}|{self.cfg.params_hash()}".encode()
        ).hexdigest()[:16]
        hit = self._bt.get(key)
        if hit and not refresh and self._clock() - hit[0] < BT_TTL:
            return self._result(hit[1], hit[1].get("flags", []), [], None)
        got, pending = await self.bundles(syms, refresh)
        if pending:
            return self._result({"symbols": syms}, [], pending, None)
        ready = {s: b for s, b in got.items() if "error" not in b}
        if not ready:
            raise NotFoundError("CTA back-test data", ",".join(syms))
        task = self._bt_inflight.get(key)
        if task is None:
            task = asyncio.ensure_future(
                asyncio.to_thread(self._run_bt, ready, start, end, walk, sens)
            )
            self._bt_inflight[key] = task

            def done(t: asyncio.Task[dict[str, Any]], k: str = key) -> None:
                self._bt_inflight.pop(k, None)
                if not t.cancelled() and t.exception() is None:
                    self._bt[k] = (self._clock(), t.result())

            task.add_done_callback(done)
        finished, _ = await asyncio.wait({task}, timeout=self._wait)
        if not finished:
            return self._result(
                {"symbols": syms, "running": True}, ["CTA_BACKTEST_RUNNING"], syms, None
            )
        value = task.result()
        value["failed"] = [s for s, b in got.items() if "error" in b]
        return self._result(value, value.get("flags", []), [], None)

    def _run_bt(
        self,
        ready: dict[str, dict[str, Any]],
        start: date | None,
        end: date | None,
        walk: bool,
        sens: bool,
    ) -> dict[str, Any]:
        cfg = self.cfg
        series = {s: b["series"] for s, b in ready.items()}
        runner = walk_forward.Runner(series)
        results = {m: runner.run(cfg, m, start, end) for m in backtest.MODES}
        bh = results["buy_hold"]
        bh_vol = bh.metrics.volatility if bh.metrics else None
        summaries = {}
        for m, o in results.items():
            sm = o.summary()
            sm["vol_matched"] = reporting.vol_matched(o.equity, bh_vol)
            summaries[m] = sm
        step = max(1, len(bh.days) // 400)
        curves = {
            m: [
                {"date": d, "equity": e}
                for d, e in list(zip(o.days, o.equity, strict=True))[::step]
            ]
            for m, o in results.items()
        }
        out: dict[str, Any] = {
            "version": backtest.VERSION,
            "config": cfg.record(),
            "symbols": list(series),
            "costs": backtest.DEFAULT_COSTS.snapshot(),
            "summaries": summaries,
            "comparison": reporting.comparison(summaries),
            "curves": curves,
            "flags": ["SURVIVORSHIP_BIAS_PRESENT", "SIMULATED_COSTS", "REAL_HISTORICAL_DATA"],
            "data": {
                s: {
                    "first": x.bars[0].day,
                    "last": x.bars[-1].day,
                    "bars": len(x),
                    "flags": x.flags,
                }
                for s, x in series.items()
            },
        }
        days = results["ensemble"].days
        if walk and days:
            out["walk_forward"] = walk_forward.walk_forward(
                runner, cfg, walk_forward.DEFAULT_GRID, days[0], days[-1]
            )
        if sens and days:
            mdd = bh.metrics.max_drawdown if bh.metrics else None
            out["sensitivity"] = walk_forward.sensitivity(
                runner, cfg, walk_forward.DEFAULT_GRID, start, end, mdd
            )
        return out

    def config(self) -> dict[str, Any]:
        out: dict[str, Any] = jsonable(
            {
                **self.cfg.record(),
                "universe": dict(self.universe.sectors),
                "universe_version": self.universe.version,
                "universe_source": self.universe.source,
                "indexes": sorted(self.universe.indexes),
                "aliases": dict(self.universe.aliases),
                "timeframes": TIMEFRAMES,
                "modes": backtest.MODES,
                "grid": walk_forward.DEFAULT_GRID,
            }
        )
        return out
