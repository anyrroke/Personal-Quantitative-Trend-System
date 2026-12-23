"""Phase 11 portfolio risk service (Modules 1-9; docs/project/phase11-design.md).

Research and SIMULATION only: no broker, no order, no PostgreSQL. Portfolios live in memory
(the configured MODEL portfolios plus what the user creates); with PQP_PORTFOLIO_RISK_DIR set,
user portfolios are also kept as JSON files in that directory (never the formal database).

Prices: daily split + dividend adjusted closes from the loader (default
pqp.market_data.cta_live.daily, Yahoo, delayed; imported lazily so the API never loads a
provider module), cached per symbol for PRICE_TTL. A slow first fetch answers COLLECTING and
keeps running; the page polls. This is not `load_bars` (the formal bar store): registered as
open issue P11-I1, the same decision as CTA1-I1.
Option quotes: the OTM chain service's contract (vendor Greeks, IV, mid) when it has the
contract; otherwise the user's own quote on the position; otherwise MISSING - never invented."""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

from pqp.portfolio_risk import book, engine, optimize, stress, whatif
from pqp.portfolio_risk import covariance as cv
from pqp.portfolio_risk.common import RiskError, jsonable
from pqp.portfolio_risk.config import (
    DEFAULT_REGIME_MAP,
    BudgetConfig,
    OptimizerConfig,
    RegimeMap,
    RiskConfig,
)
from pqp.portfolio_risk.data import align, last_prices
from pqp.portfolio_risk.exposure import Taxonomy
from pqp.services.errors import InvalidRequestError, NotFoundError
from pqp.services.result import ContractStatus, ServiceResult, Trust

T = TypeVar("T")

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[3]
CONFIG_FILE = ROOT / "config" / "portfolio_risk.yaml"
TAXONOMY_FILE = ROOT / "config" / "portfolio_taxonomy.yaml"
PRICE_TTL = timedelta(hours=6)
WAIT_SECONDS = 4.0  # inside the 10 s API request timeout
# Whole-request budget, well under the API's 10 s timeout so a slow cold start answers "still
# collecting" (the page polls) instead of a 504. The margin is for event-loop stalls: the shared
# Yahoo provider parses bars on the loop (~1 s per long daily history), so a timer can fire late
# while many symbols load at once (docs/project/issue-register.md P11-I2).
DEADLINE_SECONDS = 6.0
# Risk / coordination math runs on its own small pool so it never queues behind the market-data
# loads that fill the shared default executor on a cold start.
_COMPUTE = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pqp-risk")


async def compute(fn: Callable[..., T], *args: Any) -> T:
    """Runs CPU-bound risk math off the event loop on the dedicated pool."""
    return await asyncio.get_running_loop().run_in_executor(
        _COMPUTE, functools.partial(fn, *args))  # fmt: skip


def deadline(collecting_flag: str) -> Callable[[Callable[..., Awaitable[ServiceResult[Any]]]],
                                               Callable[..., Awaitable[ServiceResult[Any]]]]:
    """Bounds a service call by DEADLINE_SECONDS; past it the caller gets a COLLECTING
    placeholder (no number is invented) and the next poll tries again."""

    def wrap(fn: Callable[..., Awaitable[ServiceResult[Any]]]
             ) -> Callable[..., Awaitable[ServiceResult[Any]]]:  # fmt: skip
        @functools.wraps(fn)
        async def run(self: Any, *a: Any, **kw: Any) -> ServiceResult[Any]:
            try:
                return await asyncio.wait_for(fn(self, *a, **kw), DEADLINE_SECONDS)
            except TimeoutError:
                log.info("%s: past the %.1f s budget; answering COLLECTING", fn.__name__,
                         DEADLINE_SECONDS)  # fmt: skip
                return ServiceResult(
                    ContractStatus.INSUFFICIENT_DATA,
                    {"collecting": [], "note": "still loading or computing; the page polls"},
                    Trust.UNVERIFIED, self._clock(), None, (),
                    (collecting_flag, *BASE_FLAGS))  # fmt: skip

        return run

    return wrap
CONCURRENCY = 3  # the shared Yahoo provider parses on the event loop (P11-I2)
HISTORY_YEARS = 20  # the historical replays start in 2008
MAX_POSITIONS = 60
MAX_PORTFOLIOS = 50
COLLECTING = "PORTFOLIO_RISK_COLLECTING"
BASE_FLAGS = ("UNVERIFIED_MODEL", "NO_ADVICE", "SIMULATION_ONLY", "NO_EXECUTION")
SOURCES = ("yahoo (delayed, split + dividend adjusted daily closes)",)
ID_RE = re.compile(r"^[a-z0-9][a-z0-9\-]{0,39}$")
SYMBOL_RE = re.compile(r"^\^?[A-Z0-9.\-]{1,11}$")
Loader = Callable[[str], Awaitable[dict[str, Any]]]
QuoteFn = Callable[[book.Position], Awaitable[engine.OptionQuote | None]]


# ---------------------------------------------------------------------------- configuration
@dataclass(frozen=True)
class ModelSpec:
    id: str
    name: str
    base_currency: str
    nav: float
    weights: Mapping[str, float]


@dataclass(frozen=True)
class Settings:
    version: str
    risk: RiskConfig
    budget: BudgetConfig
    optimizer: OptimizerConfig
    regime_map: RegimeMap
    coordination: Mapping[str, Any]
    scenarios: tuple[stress.Scenario, ...]
    models: tuple[ModelSpec, ...]
    taxonomy: Taxonomy
    source: str


def _scenario(m: Mapping[str, Any]) -> stress.Scenario:
    method = str(m.get("method", "FACTOR")).upper()
    if method not in ("FACTOR", "LINEAR", "HISTORICAL", "CORRELATION"):
        raise RiskError(f"scenario method {method} unknown")
    shocks = {str(k).upper(): float(v) for k, v in (m.get("shocks") or {}).items()}
    for k, v in shocks.items():
        if k != "US10Y" and not -0.95 <= v <= 5.0:
            raise RiskError(f"scenario shock {k}={v} out of range")
        if k == "US10Y" and abs(v) > 500:
            raise RiskError("US10Y shock is in basis points, at most 500")
    return stress.Scenario(
        str(m["key"]).upper(), str(m.get("label") or m["key"]), method, shocks,
        {str(k): float(v) for k, v in (m.get("overlays") or {}).items()},
        {str(k).upper(): float(v) for k, v in (m.get("asset_shocks") or {}).items()},
        date.fromisoformat(str(m["start"])) if m.get("start") else None,
        date.fromisoformat(str(m["end"])) if m.get("end") else None,
        float(m.get("theta", 0.5)), float(m["iv_shift"]) if m.get("iv_shift") is not None
        else None, float(m.get("liquidity_cost_bps", 0.0)), int(m.get("horizon_days", 10)),
        "custom")  # fmt: skip


def load_settings(path: Path | None = None, tax_path: Path | None = None) -> Settings:
    import yaml

    p = Path(os.environ.get("PQP_PORTFOLIO_RISK_CONFIG") or path or CONFIG_FILE)
    tp = Path(os.environ.get("PQP_PORTFOLIO_TAXONOMY") or tax_path or TAXONOMY_FILE)
    doc: dict[str, Any] = {}
    if p.is_file():
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    else:
        log.warning("portfolio-risk: %s not found; built-in defaults", p)
    tdoc: dict[str, Any] = {"version": "missing", "symbols": {}}
    if tp.is_file():
        tdoc = yaml.safe_load(tp.read_text(encoding="utf-8")) or tdoc
    r = doc.get("risk") or {}
    risk = RiskConfig(
        version=str(r.get("version", "risk-config-v1")),
        window=int(r.get("window", 252)),
        windows=tuple(int(x) for x in r.get("windows", (60, 120, 252))),
        confidences=tuple(float(x) for x in r.get("confidences", (0.95, 0.99))),
        horizons=tuple(int(x) for x in r.get("horizons", (1, 5, 10))),
        estimator=str(r.get("estimator", "LEDOIT_WOLF")),
        mc_sims=int(r.get("mc_sims", 10_000)), mc_seed=int(r.get("mc_seed", 20261223)),
        min_obs=int(r.get("min_obs", 40)), stale_days=int(r.get("stale_days", 5)),
        benchmark=str(r.get("benchmark", "SPY")).upper(),
    )  # fmt: skip
    o = doc.get("optimizer") or {}
    opt = OptimizerConfig(
        version=str(o.get("version", "optimizer-v1")),
        risk_aversion=float(o.get("risk_aversion", 4.0)),
        expected_returns=str(o.get("expected_returns", "EQUILIBRIUM")),
        cost_bps=float(o.get("cost_bps", 10.0)),
    )
    models = []
    for m in doc.get("model_portfolios") or []:
        w = {str(k).upper(): float(v) for k, v in (m.get("weights") or {}).items()}
        if sum(w.values()) > 1 + 1e-9 or any(v < 0 for v in w.values()):
            raise RiskError(f"model portfolio {m.get('id')}: weights must be >= 0, sum <= 1")
        models.append(ModelSpec(str(m["id"]), str(m.get("name") or m["id"]),
                                str(m.get("base_currency", "USD")), float(m.get("nav", 1e6)),
                                w))  # fmt: skip
    custom = tuple(_scenario(s) for s in doc.get("custom_scenarios") or [])
    return Settings(
        str(doc.get("version", "defaults")), risk,
        BudgetConfig.from_mapping(doc.get("budget") or {}), opt,
        RegimeMap.from_mapping(doc["regime_map"]) if doc.get("regime_map") else
        DEFAULT_REGIME_MAP, dict(doc.get("coordination") or {}),
        (*stress.DEFAULT_SCENARIOS, *custom), tuple(models),
        Taxonomy.from_mapping(tdoc, source=tp.name), p.name)  # fmt: skip


# ---------------------------------------------------------------------------- prices
async def _daily(symbol: str) -> dict[str, Any]:
    from pqp.market_data import cta_live

    return await cta_live.daily(symbol, datetime.now(UTC), HISTORY_YEARS)


def closes_of(raw: Mapping[str, Any]) -> dict[date, float]:
    """Adjusted close per completed session (the forming bar is excluded by the loader)."""
    out: dict[date, float] = {}
    for b in raw.get("bars") or []:
        v = b.get("adj_close") if b.get("adj_close") is not None else b.get("close")
        d = b.get("day")
        if v is None or d is None:
            continue
        out[d if isinstance(d, date) else date.fromisoformat(str(d))] = float(v)
    return out


class PriceCache:
    def __init__(self, clock: Callable[[], datetime], loader: Loader | None = None,
                 wait_seconds: float = WAIT_SECONDS) -> None:  # fmt: skip
        self._clock = clock
        self._loader = loader or _daily
        self._wait = wait_seconds
        self._cache: OrderedDict[str, tuple[datetime, dict[date, float] | str]] = OrderedDict()
        self._inflight: dict[str, asyncio.Task[None]] = {}
        self._sem: asyncio.Semaphore | None = None

    async def _fetch(self, sym: str) -> None:
        if self._sem is None:
            self._sem = asyncio.Semaphore(CONCURRENCY)
        started = self._clock()
        async with self._sem:
            try:
                raw = await self._loader(sym)
                c: dict[date, float] | str = closes_of(raw) or "no bars"
            except Exception as exc:  # reported per symbol, never replaced by fake data
                log.warning("portfolio-risk %s: price load failed: %s", sym, exc)
                c = f"{type(exc).__name__}: {str(exc)[:160]}"
        self._cache[sym] = (started, c)
        self._cache.move_to_end(sym)
        while len(self._cache) > 400:
            self._cache.popitem(last=False)

    async def get(self, symbols: Sequence[str], refresh: bool = False
                  ) -> tuple[dict[str, dict[date, float]], dict[str, str], list[str]]:  # fmt: skip
        tasks: list[asyncio.Task[None]] = []
        for s in dict.fromkeys(symbols):
            hit = self._cache.get(s)
            fresh = hit is not None and self._clock() - hit[0] < (
                PRICE_TTL if isinstance(hit[1], dict) else timedelta(minutes=10)
            )
            if fresh and not refresh:
                continue
            t = self._inflight.get(s)
            if t is None:
                t = asyncio.ensure_future(self._fetch(s))
                self._inflight[s] = t

                def done(_t: asyncio.Task[None], k: str = s) -> None:
                    self._inflight.pop(k, None)

                t.add_done_callback(done)
            tasks.append(t)
        if tasks:
            await asyncio.wait(set(tasks), timeout=self._wait)
        closes: dict[str, dict[date, float]] = {}
        failed: dict[str, str] = {}
        pending: list[str] = []
        for s in dict.fromkeys(symbols):
            hit = self._cache.get(s)
            if (s in self._inflight and (hit is None or refresh)) or hit is None:
                pending.append(s)
            elif isinstance(hit[1], dict):
                closes[s] = hit[1]
            else:
                failed[s] = hit[1]
        return closes, failed, pending


def occ_code(spec: book.OptionSpec) -> str:
    strike = round(spec.strike * 1000)
    return f"{spec.underlying}{spec.expiry:%y%m%d}{spec.right}{strike:08d}"


# ---------------------------------------------------------------------------- service
@dataclass
class Entry:
    portfolio: book.Portfolio | None
    model: ModelSpec | None = None
    quotes: dict[str, engine.OptionQuote] = field(default_factory=dict)  # user-entered


def _result(value: Any, flags: Sequence[str] = (), status: ContractStatus = ContractStatus.PARTIAL,
            as_of: datetime | None = None, known: datetime | None = None,
            errors: Sequence[str] = ()) -> ServiceResult[Any]:  # fmt: skip
    return ServiceResult(status, jsonable(value), Trust.UNVERIFIED, as_of, known, SOURCES,
                         tuple(dict.fromkeys([*BASE_FLAGS, *flags])), tuple(errors))  # fmt: skip


class PortfolioRiskService:
    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 loader: Loader | None = None, settings: Settings | None = None,
                 store_dir: Path | None = None, quote_fn: QuoteFn | None = None,
                 wait_seconds: float = WAIT_SECONDS) -> None:  # fmt: skip
        self._clock = clock
        self.settings = settings or load_settings()
        self.prices = PriceCache(clock, loader, wait_seconds)
        env_dir = os.environ.get("PQP_PORTFOLIO_RISK_DIR")
        self._dir = store_dir or (Path(env_dir) if env_dir else None)
        self._quote_fn = quote_fn
        self._store: dict[str, Entry] = {}
        for m in self.settings.models:
            self._store[m.id] = Entry(None, m)
        if self._dir is not None:
            self._load_dir()

    # ---- context ----
    def context(self, budget: BudgetConfig | None = None) -> engine.Context:
        s = self.settings
        return engine.Context(s.taxonomy, s.risk, budget or s.budget, s.scenarios)

    def config(self) -> dict[str, Any]:
        s = self.settings
        out: dict[str, Any] = jsonable({
            "version": s.version, "source": s.source, "risk": s.risk.record(),
            "budget": s.budget.record(), "optimizer": s.optimizer.record(),
            "regime_map": s.regime_map.record(), "coordination": dict(s.coordination),
            "taxonomy": {"version": s.taxonomy.version, "symbols": len(s.taxonomy.entries),
                         "source": s.taxonomy.source},
            "scenarios": [{"key": x.key, "label": x.label, "method": x.method, "group": x.group,
                           "shocks": dict(x.shocks), "overlays": dict(x.overlays)}
                          for x in s.scenarios],
            "methods": list(optimize.METHODS),
            "storage": "memory + JSON directory" if self._dir else "memory only",
            "no_execution": True,
        })  # fmt: skip
        return out

    # ---- store ----
    def _load_dir(self) -> None:
        assert self._dir is not None
        if not self._dir.is_dir():
            return
        for f in sorted(self._dir.glob("*.json"))[:MAX_PORTFOLIOS]:
            try:
                body = json.loads(f.read_text(encoding="utf-8"))
                pf, quotes = self._parse(body)
                self._store[pf.id] = Entry(pf, None, quotes)
            except (OSError, ValueError, RiskError, KeyError, TypeError) as exc:
                log.warning("portfolio-risk: skipped %s: %s", f.name, exc)

    def _save(self, pf_id: str, body: Mapping[str, Any]) -> None:
        if self._dir is None:
            return
        self._dir.mkdir(parents=True, exist_ok=True)
        (self._dir / f"{pf_id}.json").write_text(json.dumps(body, default=str, indent=1),
                                                 encoding="utf-8")  # fmt: skip

    def _parse(self, body: Mapping[str, Any]) -> tuple[book.Portfolio, dict[str, Any]]:
        pid = str(body.get("id") or "").lower()
        if not ID_RE.match(pid):
            raise InvalidRequestError("id: lowercase letters, digits and '-' (max 40)")
        kind = book.Kind(str(body.get("kind", "MANUAL")).upper())
        if kind is book.Kind.WHAT_IF:
            raise InvalidRequestError("WHAT_IF portfolios are created by the simulator only")
        positions = []
        quotes: dict[str, engine.OptionQuote] = {}
        rows = body.get("positions") or []
        if len(rows) > MAX_POSITIONS:
            raise InvalidRequestError(f"at most {MAX_POSITIONS} positions")
        for p in rows:
            at = book.AssetType(str(p.get("asset_type", "STOCK")).upper())
            spec = None
            sym = str(p.get("symbol", "")).strip().upper()
            if at is book.AssetType.OPTION:
                spec = book.OptionSpec(str(p["underlying"]).upper(), str(p["right"]).upper(),
                                       float(p["strike"]), date.fromisoformat(str(p["expiry"])),
                                       float(p["multiplier"]))  # fmt: skip
                sym = spec.code
                if p.get("iv") is not None or p.get("price") is not None:
                    quotes[sym] = engine.OptionQuote(
                        None, float(p["iv"]) if p.get("iv") is not None else None,
                        float(p["price"]) if p.get("price") is not None else None,
                        source="USER_ENTERED")  # fmt: skip
            elif not SYMBOL_RE.match(sym):
                raise InvalidRequestError(f"invalid symbol {sym!r}")
            positions.append(book.Position(sym, at, float(p["quantity"]),
                                           str(p.get("currency", "USD")).upper(),
                                           float(p["cost_basis"]) if p.get("cost_basis")
                                           is not None else None, spec))  # fmt: skip
        cash = {str(k).upper(): float(v) for k, v in (body.get("cash") or {}).items()}
        source = "USER_ENTERED" if kind is not book.Kind.MODEL else "MODEL"
        pf = book.Portfolio(pid, str(body.get("name") or pid)[:80], kind,
                            str(body.get("base_currency", "USD")).upper(), tuple(positions),
                            cash, (), bool(body.get("allow_short", False)),
                            self._clock(), source)  # fmt: skip
        return pf, quotes

    def portfolios(self) -> ServiceResult[Any]:
        rows = []
        for pid, e in self._store.items():
            if e.model:
                rows.append({"id": pid, "name": e.model.name, "kind": "MODEL",
                             "positions": len(e.model.weights), "source": "config (MODEL)",
                             "nav": e.model.nav})  # fmt: skip
            elif e.portfolio:
                p = e.portfolio
                rows.append({"id": pid, "name": p.name, "kind": p.kind.value,
                             "positions": len(p.positions), "source": p.source})  # fmt: skip
        return _result({"portfolios": rows,
                        "storage": "memory + JSON directory" if self._dir else "memory only"},
                       status=ContractStatus.OK, as_of=self._clock())  # fmt: skip

    def create(self, body: Mapping[str, Any]) -> ServiceResult[Any]:
        try:
            pf, quotes = self._parse(body)
        except (RiskError, KeyError, ValueError, TypeError) as exc:
            raise InvalidRequestError(f"invalid portfolio: {exc}") from exc
        if pf.id in self._store and self._store[pf.id].model:
            raise InvalidRequestError("that id belongs to a configured MODEL portfolio")
        if pf.id not in self._store and len(self._store) >= MAX_PORTFOLIOS:
            raise InvalidRequestError(f"at most {MAX_PORTFOLIOS} portfolios")
        self._store[pf.id] = Entry(pf, None, quotes)
        self._save(pf.id, body)
        flags = ["USER_ENTERED_HOLDINGS"] if pf.kind is book.Kind.ACTUAL else []
        return _result({"id": pf.id, "kind": pf.kind.value, "version": pf.version,
                        "positions": len(pf.positions)}, flags, ContractStatus.OK,
                       self._clock())  # fmt: skip

    def _entry(self, pid: str) -> Entry:
        e = self._store.get(pid)
        if e is None:
            raise NotFoundError("portfolio", pid)
        return e

    def symbols_of(self, pid: str) -> list[str]:
        e = self._entry(pid)
        if e.model:
            return list(e.model.weights)
        assert e.portfolio is not None
        return list(dict.fromkeys(p.underlying for p in e.portfolio.positions))

    def _materialize(self, e: Entry, closes: Mapping[str, Mapping[date, float]],
                     as_of: date) -> book.Portfolio:  # fmt: skip
        if e.portfolio is not None:
            return e.portfolio
        m = e.model
        assert m is not None
        lp = last_prices(closes, as_of)
        pos = []
        invested = 0.0
        for s, w in m.weights.items():
            if s in lp and w > 0:
                q = w * m.nav / lp[s][1]
                # no cost basis: a model portfolio was never bought, so its unrealised P&L is
                # unknown ("—"), not a made-up 0
                pos.append(book.Position(s, book.AssetType.STOCK, q, m.base_currency))
                invested += w * m.nav
        made = datetime.combine(as_of, datetime.min.time(), UTC)
        return book.Portfolio(m.id, m.name, book.Kind.MODEL, m.base_currency, tuple(pos),
                              {m.base_currency: m.nav - invested}, source="config (MODEL)",
                              created_at=made)  # fmt: skip

    # ---- market data ----
    async def market(self, pid: str, extra: Sequence[str] = (), refresh: bool = False
                     ) -> tuple[book.Portfolio | None, engine.MarketData | None,
                                list[str], dict[str, str]]:  # fmt: skip
        e = self._entry(pid)
        held = self.symbols_of(pid)
        ctx = self.context()
        need = list(dict.fromkeys([*held, *extra, *engine.required_symbols(
            e.portfolio or book.Portfolio(pid, pid, book.Kind.MODEL), ctx)]))  # fmt: skip
        closes, failed, pending = await self.prices.get(need, refresh)
        blocking = [s for s in pending if s in held or s in extra]
        if blocking or (pending and len(pending) > len(need) // 2):
            return None, None, pending, failed
        as_of = max((max(c) for c in closes.values() if c), default=self._clock().date())
        pf = self._materialize(e, closes, as_of)
        quotes = dict(e.quotes)
        if self._quote_fn is not None:
            for p in pf.positions:
                if p.option is None:
                    continue
                try:
                    q = await asyncio.wait_for(self._quote_fn(p), timeout=3.0)
                except (TimeoutError, Exception) as exc:
                    log.info("portfolio-risk: option quote %s unavailable: %s", p.symbol, exc)
                    q = None
                if q is not None:
                    quotes[p.symbol] = q
        md = engine.MarketData(closes, as_of, {}, quotes,
                               {s: SOURCES[0] for s in closes}, failed)  # fmt: skip
        return pf, md, pending, failed

    def _collecting(self, pid: str, pending: Sequence[str], failed: Mapping[str, str]
                    ) -> ServiceResult[Any]:  # fmt: skip
        return _result({"id": pid, "collecting": list(pending), "failed": dict(failed),
                        "note": "first price fetch still running; the page polls"},
                       [COLLECTING], ContractStatus.INSUFFICIENT_DATA,
                       self._clock())  # fmt: skip

    # ---- views ----
    @deadline(COLLECTING)
    async def report(self, pid: str, refresh: bool = False) -> ServiceResult[Any]:
        pf, md, pending, failed = await self.market(pid, (), refresh)
        if pf is None or md is None:
            return self._collecting(pid, pending, failed)
        now = self._clock()
        rep = await compute(engine.build, pf, md, self.context(), now)
        rep["pending_symbols"] = pending
        e = self._entry(pid)
        unpriced = [x for x in (e.model.weights if e.model else {}) if x not in md.closes]
        if unpriced:
            # a MODEL weight without a price is NOT shown as invested; it stays as cash and is
            # listed here so the report never hides it
            rep["model_unpriced"] = {x: e.model.weights[x] for x in unpriced} if e.model else {}
        st = ContractStatus.OK if rep.get("status") == "OK" and not pending else \
            ContractStatus.PARTIAL if rep.get("status") != "INSUFFICIENT_DATA" else \
            ContractStatus.INSUFFICIENT_DATA  # fmt: skip
        flags = [f"PENDING:{s}" for s in pending[:5]]
        if rep.get("model_unpriced"):
            flags.append("MODEL_WEIGHTS_UNPRICED")
            st = ContractStatus.PARTIAL
        return _result(rep, flags, st, datetime.combine(md.as_of, datetime.min.time(), UTC),
                       now, [f"{k}: {v}" for k, v in failed.items()])  # fmt: skip

    @deadline(COLLECTING)
    async def whatif(self, pid: str, edits: Sequence[Mapping[str, Any]]) -> ServiceResult[Any]:
        if not edits or len(edits) > 30:
            raise InvalidRequestError("1 to 30 edits")
        extra = [str(e["symbol"]).upper() for e in edits
                 if e.get("symbol") and e.get("op") != "add_option"]  # fmt: skip
        extra += [str(e["underlying"]).upper() for e in edits if e.get("op") == "add_option"]
        for s in extra:
            if not SYMBOL_RE.match(s):
                raise InvalidRequestError(f"invalid symbol {s!r}")
        pf, md, pending, failed = await self.market(pid, extra)
        if pf is None or md is None:
            return self._collecting(pid, pending, failed)
        now = self._clock()
        try:
            out = await compute(whatif.simulate, pf, edits, md, self.context(), now)
        except RiskError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return _result(out, ["WHAT_IF_COPY"], ContractStatus.PARTIAL,
                       datetime.combine(md.as_of, datetime.min.time(), UTC), now)  # fmt: skip

    @deadline(COLLECTING)
    async def stress_custom(self, pid: str, scenario: Mapping[str, Any]) -> ServiceResult[Any]:
        try:
            sc = _scenario({"key": "CUSTOM", **scenario})
        except (RiskError, KeyError, ValueError, TypeError) as exc:
            raise InvalidRequestError(f"invalid scenario: {exc}") from exc
        pf, md, pending, failed = await self.market(pid)
        if pf is None or md is None:
            return self._collecting(pid, pending, failed)
        ctx = engine.Context(self.settings.taxonomy, self.settings.risk, self.settings.budget,
                             (sc,))  # fmt: skip
        now = self._clock()
        rep = await compute(
            engine.build, pf, md, ctx, now, ("valuation", "risk", "stress")
        )
        return _result({"scenario": (rep.get("stress") or {}).get("scenarios", [None])[0],
                        "governance": rep.get("governance")}, ["CUSTOM_SCENARIO"],
                       ContractStatus.PARTIAL, None, now)  # fmt: skip

    @deadline(COLLECTING)
    async def optimize(self, pid: str, body: Mapping[str, Any]) -> ServiceResult[Any]:
        method = str(body.get("method", "MIN_VARIANCE")).upper()
        if method not in optimize.METHODS:
            raise InvalidRequestError(f"method must be one of {', '.join(optimize.METHODS)}")
        extra = [str(s).upper() for s in body.get("add_symbols") or []][:20]
        for s in extra:
            if not SYMBOL_RE.match(s):
                raise InvalidRequestError(f"invalid symbol {s!r}")
        pf, md, pending, failed = await self.market(pid, extra)
        if pf is None or md is None:
            return self._collecting(pid, pending, failed)
        now = self._clock()
        try:
            out = await compute(self._optimize, pf, md, method, body, extra)
        except RiskError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return _result(out, ["SIMULATED_TARGET_WEIGHTS"], ContractStatus.PARTIAL,
                       datetime.combine(md.as_of, datetime.min.time(), UTC), now)  # fmt: skip

    def _optimize(self, pf: book.Portfolio, md: engine.MarketData, method: str,
                  body: Mapping[str, Any], extra: Sequence[str]) -> dict[str, Any]:  # fmt: skip
        s = self.settings
        prices, _ = engine.prices_for(pf, md)
        val = book.value(pf, prices, md.fx)
        if val.nav is None:
            raise RiskError("portfolio cannot be valued")
        if any(p.option for p in pf.positions):
            note = "options are held fixed outside the optimiser (non-linear)"
        else:
            note = None
        w0 = {v.symbol: v.weight or 0.0 for v in val.positions
              if v.asset_type != book.AssetType.OPTION.value}  # fmt: skip
        syms = list(dict.fromkeys([*w0, *extra]))
        al = align(md.closes, syms, md.as_of, s.risk.window, s.risk.min_obs, s.risk.stale_days)
        use = [x for x in syms if x in al.returns]
        if len(use) < 2:
            raise RiskError("need at least two assets with aligned history")
        est = cv.estimate([al.returns[x] for x in use], s.risk.estimator)
        cov = [[v * s.risk.periods_per_year for v in row] for row in est.matrix]
        cfg = OptimizerConfig(
            **{
                **s.optimizer.__dict__,
                **{
                    k: body[k]
                    for k in ("risk_aversion", "cost_bps", "expected_returns")
                    if k in body
                },
            }
        )
        user_mu = None
        if cfg.expected_returns == "USER":
            given = {str(k).upper(): float(v) for k, v in (body.get("mu") or {}).items()}
            missing = [x for x in use if x not in given]
            if missing:
                raise RiskError(f"USER expected returns missing for {', '.join(missing)}")
            user_mu = [given[x] for x in use]
        mu, mu_info = optimize.expected_returns(
            cfg.expected_returns,
            cov,
            cfg.risk_aversion,
            [al.returns[x] for x in use],
            cfg.shrinkage_to_mean,
            user_mu,
            s.risk.periods_per_year,
        )
        tax = s.taxonomy
        groups: dict[str, tuple[tuple[str, ...], float]] = {}
        for g, cap in (body.get("sector_caps") or {}).items():
            groups[f"sector:{g}"] = (tuple(x for x in use if tax.of(x).sector == g), float(cap))
        for g, cap in (body.get("theme_caps") or {}).items():
            groups[f"theme:{g}"] = (tuple(x for x in use if g in tax.of(x).themes), float(cap))
        cons = optimize.Constraints(
            lower={k.upper(): float(v) for k, v in (body.get("lower") or {}).items()},
            upper={k.upper(): float(v) for k, v in (body.get("upper") or {}).items()},
            default_upper=float(body.get("max_weight", 1.0)),
            min_cash=float(body.get("min_cash", 0.0)),
            max_cash=float(body["max_cash"]) if body.get("max_cash") is not None else None,
            allow_short=bool(body.get("allow_short", False)) and pf.allow_short,
            groups=groups,
            turnover_max=float(body["turnover_max"]) if body.get("turnover_max") is not None
            else None,
            max_deviation=float(body["max_deviation"]) if body.get("max_deviation") is not None
            else None,
            target_volatility=float(body["target_volatility"])
            if body.get("target_volatility") is not None else None,
        )  # fmt: skip
        x0 = [w0.get(x, 0.0) for x in use]
        prob = optimize.Problem(use, cov, mu, x0, val.cash_weight or 0.0, cons, cfg)
        res = optimize.solve(prob, method)
        rows = [[al.returns[x][t] for x in use] for t in range(al.n)]

        def rebuild(rs: Sequence[Sequence[float]]) -> optimize.Problem:
            e2 = cv.estimate([[r[i] for r in rs] for i in range(len(use))], s.risk.estimator)
            c2 = [[v * s.risk.periods_per_year for v in row] for row in e2.matrix]
            m2, _ = optimize.expected_returns(cfg.expected_returns, c2, cfg.risk_aversion,
                                              [[r[i] for r in rs] for i in range(len(use))],
                                              cfg.shrinkage_to_mean, user_mu,
                                              s.risk.periods_per_year)  # fmt: skip
            return optimize.Problem(use, c2, m2, x0, val.cash_weight or 0.0, cons, cfg)

        sens = (optimize.sensitivity(prob, method, rows, rebuild)
                if res.get("status") != "INFEASIBLE" else None)  # fmt: skip
        return {
            "method": method,
            "result": res,
            "sensitivity": sens,
            "expected_returns": mu_info,
            "covariance": {
                "estimator": est.method,
                "shrinkage": est.shrinkage,
                "observations": al.n,
                "flags": est.flags,
            },
            "excluded": al.excluded,
            "note": note,
            "config": cfg.record(),
            "simulation_only": "target weights are a simulation; nothing is ordered",
        }


async def otm_quote(otm: Any, p: book.Position) -> engine.OptionQuote | None:
    """Vendor quote for a held option from the OTM chain service (OTM contracts only)."""
    assert p.option is not None
    res = await otm.contract(p.option.underlying, occ_code(p.option))
    v = res.value or {}
    if not v or (v.get("mid") is None and v.get("last") is None):
        return None
    vendor = v.get("greeks_basis") == "VENDOR"
    return engine.OptionQuote(
        v.get("spot"),
        v.get("iv"),
        v.get("mid") if v.get("mid") is not None else v.get("last"),
        v.get("delta") if vendor else None,
        v.get("gamma") if vendor else None,
        v.get("vega") if vendor else None,
        v.get("theta") if vendor else None,
        str(v.get("quote_timestamp") or ""),
        str(v.get("provider") or "options chain"),
    )


__all__ = ["PortfolioRiskService", "Settings", "load_settings", "occ_code", "otm_quote"]
