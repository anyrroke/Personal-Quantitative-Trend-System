"""Composition of the REAL data providers for the long-running server (Phase 3D-R1 / 3C-R2,
2026-12-12).

Explicit opt-in only: `PQP_DATA_SOURCES` lists the providers to run (comma separated, from
SUPPORTED). Unset / empty -> no live data at all (every live endpoint answers INSUFFICIENT_DATA
+ NO_DATA_SOURCE_CONFIGURED). Only the real adapters below can be built - there is no way to
configure a fake / test provider here. A keyed provider whose credential is empty is NOT built
and is reported BLOCKED_CREDENTIALS (nothing is sent). Read-only: no order / account API is
reachable from any of these adapters.

The watch list comes from `config/watchlist.seed.yaml` (read only; the instrument registry in
the production database is not read - not authorised). Instrument ids in the live caches are
the seed order, NOT ref.instruments ids; this is stated in the data-sources view."""

from __future__ import annotations

import importlib
import logging
import os
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import SecretStr

from pqp.core.config import Settings
from pqp.core.enums import VerificationStatus
from pqp.core.errors import ConfigurationError
from pqp.instruments.seed import load_seed
from pqp.market_data.live import (
    Company,
    HubConfig,
    LateFeed,
    LiveDataHub,
    MacroSeries,
    Persistence,
    QuoteFeed,
)
from pqp.market_data.news.collector import NewsCollector
from pqp.market_data.news.models import NewsProvider
from pqp.market_data.news.store import InMemoryNewsStore
from pqp.market_data.providers.base import SymbolRef
from pqp.runtime.official_data import OFFICIAL, OfficialDataCollector

log = logging.getLogger(__name__)

SUPPORTED = ("yahoo", "yahoo_news", "kalshi", "alphavantage_news", "fmp_news", "fmp",
             "longbridge", "fred", "sec_edgar", "ibkr", "rockflow", "orats", "cboe",
             *OFFICIAL)  # fmt: skip
NO_KEY = frozenset({"yahoo", "yahoo_news", "kalshi", "treasury_fiscal", "cftc_cot", "worldbank",
                    "ecb", "bls", "gdelt"})  # fmt: skip
NEWS = ("alphavantage_news", "fmp_news", "yahoo_news")
CREDENTIALS: Mapping[str, tuple[str, ...]] = {
    "alphavantage_news": ("alphavantage_api_key",), "fmp_news": ("fmp_api_key",),
    "fmp": ("fmp_api_key",), "fred": ("fred_api_key",), "sec_edgar": ("sec_user_agent",),
    "longbridge": ("longport_app_key", "longport_app_secret", "longport_access_token"),
    "orats": ("orats_token",),
    "tiingo": ("tiingo_api_key",), "massive": ("massive_api_key",),
}  # fmt: skip
SEED = Path(__file__).resolve().parents[3] / "config" / "watchlist.seed.yaml"
# Adapters are loaded by name like ProviderRegistry does (business / runtime code never imports
# a vendor adapter module statically - test_business_code_uses_only_the_provider_contract).
ADAPTERS: Mapping[str, str] = {
    "yahoo": "pqp.market_data.providers.yahoo:YahooMarketSource",
    "yahoo_news": "pqp.market_data.providers.news_yahoo:YahooNewsProvider",
    "alphavantage_news": "pqp.market_data.providers.news_alphavantage:AlphaVantageNewsProvider",
    "fmp": "pqp.market_data.providers.fmp:FmpProvider",
    "fmp_news": "pqp.market_data.providers.fmp:FmpNewsProvider",
    "kalshi": "pqp.market_data.providers.kalshi:KalshiProvider",
    "fred": "pqp.market_data.providers.fred:FredProvider",
    "sec_edgar": "pqp.market_data.providers.sec_edgar:SecEdgarProvider",
    "longbridge": "pqp.market_data.providers.longbridge:LongbridgeProvider",
    "ibkr": "pqp.market_data.providers.ibkr:IbkrProvider",
    "orats": "pqp.market_data.providers.orats:OratsProvider",
    "cboe": "pqp.market_data.providers.cboe:CboeProvider",
    # cross-check of SEC figures for valuations only (crosscheck-v1); never a primary source
    "alphavantage_market": (
        "pqp.market_data.providers.alphavantage_market:AlphaVantageMarketProvider"
    ),
}
MACRO_CATALOG = SEED.parent / "macro_series.yaml"
PROVIDERS_FILE = SEED.parent / "providers.yaml"
QUOTE_PRIORITY = SEED.parent / "quote_priority.yaml"
# documented request ceilings from config/providers.yaml (key there -> our name)
LIMITS_KEY: Mapping[str, str] = {"fred": "fred", "sec_edgar": "sec_edgar", "fmp": "fmp",
                                  "longbridge": "longbridge", "ibkr": "ibkr"}  # fmt: skip


def _adapter(name: str) -> Any:
    module, _, cls = ADAPTERS[name].partition(":")
    return getattr(importlib.import_module(module), cls)


def configured_names(env: Mapping[str, str] | None = None) -> list[str]:
    raw = (env if env is not None else os.environ).get("PQP_DATA_SOURCES", "")
    names = [n.strip().lower() for n in raw.split(",") if n.strip()]
    unknown = sorted(set(names) - set(SUPPORTED))
    if unknown:
        raise ConfigurationError(f"PQP_DATA_SOURCES: unknown provider(s) {unknown}; "
                                 f"supported: {', '.join(SUPPORTED)}")  # fmt: skip
    return names


def _has(settings: Settings, name: str) -> bool:
    v: Any = getattr(settings, name, None)
    raw = v.get_secret_value() if isinstance(v, SecretStr) else v
    return bool(raw)


def seed_watchlist(path: Path = SEED, vendor: str = "yfinance"
                   ) -> tuple[list[SymbolRef], dict[str, str]]:  # fmt: skip
    """The seed watch list in one vendor's symbols (instruments that vendor has no symbol for
    are left out). Instrument ids are the seed order, the same for every vendor."""
    seed = load_seed(path)
    refs, names = [], {}
    for i, inst in enumerate(seed.instruments, start=1):
        m = inst.mappings.get(vendor)
        if m is None or not m.symbol:
            continue
        extra = {k: v for k, v in (m.model_extra or {}).items() if isinstance(v, str)}
        refs.append(SymbolRef(instrument_id=i, vendor_symbol=m.symbol, asset_type=inst.asset_type,
                              verification=VerificationStatus(m.verification),
                              attributes={**extra, "canonical": inst.symbol}))  # fmt: skip
        names[m.symbol] = inst.name
    return refs, names


def research_companies(path: Path = SEED) -> list[Company]:
    """Watch-list operating companies with their seed CIK (as recorded - usually UNVERIFIED;
    SEC's own answer is the check) and whether the issuer files company financials."""
    out = []
    for inst in load_seed(path).instruments:
        if inst.asset_type.value != "STOCK":
            continue
        cik = next((i for i in inst.identifiers if i.type.value == "CIK"), None)
        out.append(Company(symbol=inst.symbol, cik=cik.value if cik else None,
                           cik_verification=cik.verification.value if cik else "NONE",
                           has_financial_statements=bool(
                               inst.attributes.has_financial_statements)))  # fmt: skip
    return out


def macro_catalog(path: Path = MACRO_CATALOG) -> list[MacroSeries]:
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [MacroSeries(series_id=str(e["id"]), name=str(e["name"]),
                        frequency=str(e["frequency"]), units=str(e["units"]),
                        seasonal_adjustment=str(e.get("sa", "")),
                        verification=str(e.get("verification", "unknown")))
            for e in data.get("series", [])]  # fmt: skip


def quote_priority(path: Path = QUOTE_PRIORITY) -> list[Any]:
    import yaml

    from pqp.market_data.priority.live_quotes import load_rules

    if not path.exists():
        return []
    return load_rules((yaml.safe_load(path.read_text(encoding="utf-8")) or {})
                      .get("quote_priority", []))  # fmt: skip


def _limits(name: str) -> tuple[Any, ...]:
    from pqp.market_data.providers.config import load_providers_config

    key = LIMITS_KEY.get(name)
    if key is None:
        return ()
    return tuple(load_providers_config(PROVIDERS_FILE).get(key).rate_limits)


DEFAULT_NEWS_CHAIN = ("alphavantage_news", "fmp_news")  # official keyed sources, in this order


def news_chain(env: Mapping[str, str], built: set[str]) -> tuple[str, ...]:
    """Failover order of the news providers (PRIMARY first). `PQP_NEWS_CHAIN` overrides the
    default; providers not in the chain are collected in parallel as ADDITIONAL sources."""
    raw = env.get("PQP_NEWS_CHAIN", "")
    if raw.strip():
        chain = tuple(n.strip().lower() for n in raw.split(",") if n.strip())
        bad = [n for n in chain if n not in NEWS]
        if bad:
            raise ConfigurationError(f"PQP_NEWS_CHAIN: {bad} are not news providers")
        return tuple(n for n in chain if n in built)
    return tuple(n for n in DEFAULT_NEWS_CHAIN if n in built)


def ibkr_late_feed(settings: Settings, env: Mapping[str, str],
                   clock: Callable[[], datetime] | None) -> LateFeed:  # fmt: skip
    """IBKR joins when IB Gateway / TWS answers on localhost (re-checked every minute), read-only
    (the adapter connects with readonly=True). Stocks / ETFs only (the TWS backend builds stock
    contracts; the seed's IND mappings are not requested)."""
    from urllib.parse import urlparse

    from pqp.runtime import ibgateway as gw

    host, port = settings.ib_host, settings.ib_port
    if settings.ib_backend == "web":
        u = urlparse(settings.ib_web_api_url)
        host, port = u.hostname or "", u.port or 5000
    built: dict[str, Any] = {}

    def probe() -> tuple[dict[str, Any], QuoteFeed | None]:
        g = gw.diagnose(host, port, settings.ib_client_id, env)
        blocked = ("BLOCKED_PERMISSION" if g.state in (gw.CONFIG_REFUSED, gw.LIVE_NOT_AUTHORISED)
                   else "BLOCKED_NETWORK")  # fmt: skip
        entry: dict[str, Any] = {"status": blocked, "detail": f"{g.state}: {g.detail}",
                                 "gateway": g.as_dict()}  # fmt: skip
        if g.state != gw.REACHABLE:
            return entry, None
        if "feed" not in built:
            source = _adapter("ibkr")(settings, limits=_limits("ibkr"), clock=clock)
            refs, _ = seed_watchlist(vendor="ibkr")
            stocks = [r for r in refs if r.attributes.get("sec_type") == "STK"]
            built["feed"] = QuoteFeed(source, stocks, stream=None, snapshot_interval_s=60.0)
        entry["status"] = "CONFIGURED"
        return entry, built["feed"]

    def describe(source: Any) -> dict[str, Any]:
        t = source.health
        state = gw.api_state(t)
        return {"api_state": state, "status": "ACTIVE" if state == gw.API_CONNECTED
                else entry_status(state),
                "last_success": t.last_success.isoformat() if t.last_success else None,
                "consecutive_failures": t.consecutive_failures,
                "last_error": (t.last_error or "")[:160] or None}  # fmt: skip

    def entry_status(state: str) -> str:
        return {gw.SESSION_EXPIRED: "BLOCKED_PERMISSION", gw.PERMISSION_BLOCKED:
                "BLOCKED_PERMISSION", gw.SUBSCRIPTION_REQUIRED: "BLOCKED_SUBSCRIPTION",
                gw.NOT_CONNECTED_YET: "CONNECTING"}.get(state, "BLOCKED_NETWORK")  # fmt: skip

    return LateFeed("ibkr", probe, describe, interval_s=60.0)


def options_engine(settings: Settings, built: set[str], hub_ref: dict[str, Any],
                   chains: Any, fmp: Any, fred: Any, clock: Callable[[], datetime] | None
                   ) -> tuple[Any, dict[str, dict[str, str]]]:  # fmt: skip
    """The options intelligence engine over the registry universe (seed file, read only):
    Yahoo chains (unofficial, LIVE) unless ORATS is configured (primary); spot / closes from the
    hub itself; FMP / FRED only when those providers are enabled. Returns (engine, statuses)."""
    from pqp.market_data.options.engine import EngineSources, OptionsIntelEngine, UniverseEntry

    refs, _ = seed_watchlist()
    seed = load_seed(SEED)
    tracks = {i.symbol: next((r.target for r in i.relations if r.type.value == "TRACKS"), None)
              for i in seed.instruments}  # fmt: skip
    universe = [UniverseEntry(r.attributes["canonical"], r.vendor_symbol, r.instrument_id,
                              r.asset_type.value, tracks.get(r.attributes["canonical"]))
                for r in refs]  # fmt: skip
    vend = {u.symbol: u.vendor_symbol for u in universe}
    statuses: dict[str, dict[str, str]] = {
        "yahoo_options": {"status": "LIVE" if chains is not None else "NOT_CONFIGURED",
                          "detail": "unofficial; IV from Yahoo; Greeks MODEL_COMPUTED; no "
                                    "trades (FLOW_DIRECTION_UNCERTAIN)"},
        "orats": {"status": "CONFIGURED" if "orats" in built else "BLOCKED_CREDENTIALS",
                  "detail": "primary chain / IV / Greeks / time & sales source when configured"},
        "longbridge_options": {"status": "CONFIGURED_NOT_VERIFIED" if "longbridge" in built
                               else "BLOCKED_CREDENTIALS",
                               "detail": "US options need the OPRA permission "
                                         "(OPTIONS_PERMISSION_REQUIRED otherwise)"},
        # Cboe's verify() is a real (async) request: never run at build time / inside the loop
        "cboe": {"status": "CONFIGURED_NOT_VERIFIED" if "cboe" in built else "NOT_CONFIGURED",
                 "detail": "delayed public feed; checked by its own verify() probe"},
        "ibkr_options": {"status": "BLOCKED_NETWORK", "detail": "option definitions only; "
                         "needs IB Gateway"},
    }  # fmt: skip
    src = EngineSources(
        chains=chains,
        spot=lambda sym: hub_ref["hub"].spot_for(vend.get(sym, sym)),
        closes=lambda sym: hub_ref["hub"].closes_for(vend.get(sym, sym)),
        fmp=fmp,
        fred=fred,
        statuses=statuses,
        orats=_adapter("orats")(settings, clock=clock) if "orats" in built else None,
    )
    return OptionsIntelEngine(universe, src, clock=clock), statuses


def ingestion_mode(env: Mapping[str, str]) -> str:
    mode = env.get("PQP_INGESTION_MODE", "memory").strip().lower() or "memory"
    if mode not in ("memory", "persistent"):
        raise ConfigurationError("PQP_INGESTION_MODE must be 'memory' or 'persistent'")
    return mode


def build_persistence(app_engine: Any, clock: Callable[[], datetime] | None) -> Persistence:
    """Phase 3D-P stores on the LOCAL application database. Requires the ingest_0001 schema,
    which is never applied implicitly (python -m pqp.ops.ingestdb init)."""
    from pqp.market_data.persistence.ingest_pg import (
        PgHealthEventLog,
        PgHealthSnapshots,
        PgNewsStore,
        PgRestartLedger,
        PgTaskStore,
        PgWatchdogAlerts,
    )
    from pqp.ops.ingestdb import current_revision
    from pqp.storage.ingest_models import INGEST_REVISION

    if current_revision(app_engine) != INGEST_REVISION:
        raise ConfigurationError("PQP_INGESTION_MODE=persistent but the ingest schema is missing "
                                 "(run: python -m pqp.ops.ingestdb init)")  # fmt: skip
    boot = uuid.uuid4().hex
    e = app_engine
    return Persistence(PgTaskStore(e), PgRestartLedger(e, boot), PgHealthEventLog(e),
                       PgHealthSnapshots(e), PgWatchdogAlerts(e, boot), PgNewsStore(e),
                       boot)  # fmt: skip


def build_live_hub(settings: Settings, env: Mapping[str, str] | None = None,
                   clock: Callable[[], datetime] | None = None,
                   app_engine: Any = None) -> LiveDataHub | None:  # fmt: skip
    env = env if env is not None else os.environ
    names = configured_names(env)
    mode = ingestion_mode(env)
    if not names:
        return None
    persistence = None
    if mode == "persistent":
        if app_engine is None:
            raise ConfigurationError("PQP_INGESTION_MODE=persistent needs the application "
                                     "database (PQP_API_APP_DATABASE_URL)")  # fmt: skip
        persistence = build_persistence(app_engine, clock)
    status: dict[str, dict[str, Any]] = {}
    built: set[str] = set()
    for n in names:
        missing = [c.upper() for c in CREDENTIALS.get(n, ()) if not _has(settings, c)]
        if n == "ibkr":
            status[n] = {"status": "CHECKING", "detail": "IB Gateway detection pending"}
        elif n == "cboe":  # its verify() is an async real request: never at build time
            built.add(n)  # free feed, no credential - always available once requested
            status[n] = {
                "status": "CONFIGURED_NOT_VERIFIED",
                "detail": "delayed public feed; checked by its own verify() probe",
            }
        elif n == "rockflow":
            reason = ("its OAuth token also authorises trading and cannot be limited to market "
                      "data, so PQP has no token setting and never asks for one")  # fmt: skip
            status[n] = {"status": "BLOCKED_PERMISSION", "detail": reason}
        elif missing:
            status[n] = {"status": "BLOCKED_CREDENTIALS", "detail": f"empty: {', '.join(missing)}"}
        else:
            built.add(n)
            status[n] = {"status": "CONFIGURED", "detail": "unofficial endpoint (yfinance)"
                         if n.startswith("yahoo") else ""}  # fmt: skip
    watchlist, companies = seed_watchlist()
    yahoo = news_providers = kalshi = None
    if "yahoo" in built:
        yahoo = _adapter("yahoo")(settings, clock=clock)
    providers: list[NewsProvider] = []
    if "yahoo_news" in built:
        providers.append(_adapter("yahoo_news")(clock=clock))
    if "alphavantage_news" in built:
        providers.append(_adapter("alphavantage_news")(settings, clock=clock))
    if "fmp_news" in built:
        providers.append(_adapter("fmp_news")(_adapter("fmp")(settings, clock=clock)))
    if providers:
        symbols = [r.vendor_symbol for r in watchlist]
        news_providers = NewsCollector(providers, InMemoryNewsStore(), lambda: symbols,
                                       lambda: companies, chain=news_chain(env, built),
                                       clock=clock or (lambda: datetime.now(UTC)))  # fmt: skip
    if "kalshi" in built:
        kalshi = _adapter("kalshi")(clock=clock)
    macro = filings = financials = None
    if "fred" in built:
        macro = _adapter("fred")(settings, limits=_limits("fred"), clock=clock)
    if "sec_edgar" in built:
        filings = _adapter("sec_edgar")(settings, limits=_limits("sec_edgar"), clock=clock)
    if "fmp" in built:
        financials = _adapter("fmp")(settings, clock=clock)
    feeds: list[QuoteFeed] = []
    late = [ibkr_late_feed(settings, env, clock)] if "ibkr" in names else []
    for lf in late:  # the current state right away (the feed itself joins once the hub runs)
        status[lf.code] = lf.probe()[0]
    if "longbridge" in built:
        # quote snapshots + push stream; the feed type stays UNKNOWN until the account's quote
        # entitlement is verified (never assumed real-time)
        lb = _adapter("longbridge")(settings, limits=_limits("longbridge"), clock=clock)
        lb_symbols, _ = seed_watchlist(vendor="longbridge")
        feeds.append(QuoteFeed(lb, lb_symbols, stream=lb, snapshot_interval_s=60.0))
        status["longbridge"]["detail"] = (
            "quote snapshots + push stream; symbols from the seed "
            "file (UNVERIFIED until the API confirms them)"
        )
    option_symbols = [s.strip().upper() for s in env.get("PQP_OPTION_SYMBOLS", "SPY,QQQ,NVDA")
                      .split(",") if s.strip()]  # fmt: skip
    cfg = HubConfig(watchlist=watchlist, companies=companies,
                    option_symbols=option_symbols if yahoo else (),
                    macro_series=macro_catalog() if macro else (),
                    quote_priority=quote_priority(),
                    research_companies=research_companies() if (filings or financials) else (),
                    watchlist_basis="config/watchlist.seed.yaml (read only; instrument ids are "
                                    "the seed order, not ref.instruments ids)")  # fmt: skip
    hub_ref: dict[str, Any] = {}
    opt_engine = None
    if yahoo is not None or "orats" in built:
        opt_engine, opt_status = options_engine(settings, built, hub_ref, yahoo, financials,
                                                macro, clock)  # fmt: skip
        status["options_intel"] = {
            "status": "CONFIGURED",
            "detail": ", ".join(f"{k}={v['status']}" for k, v in opt_status.items()),
        }
    hub = LiveDataHub(cfg, quotes=yahoo, bars=yahoo, news=news_providers, options=yahoo,
                      kalshi=kalshi, macro=macro, filings=filings, financials=financials,
                      quote_feeds=feeds, late_feeds=late, options_engine=opt_engine,
                      source_status=status, persistence=persistence,
                      clock=clock)  # fmt: skip
    hub_ref["hub"] = hub
    if "kalshi" in built:  # MI-5B pre-news monitoring (read-only Kalshi + hub data)
        from pqp.runtime.prenews_feed import PreNewsFeed, PreNewsRuntime, load_clusters
        from pqp.services.prenews import PreNewsService

        clusters = load_clusters()
        feed = PreNewsFeed(clusters, clock=clock)
        hub.prenews = PreNewsRuntime(feed, PreNewsService(hub, feed, clusters))
        status["prenews"] = {
            "status": "CONFIGURED",
            "detail": f"{len(clusters)} event "
            "cluster(s) from config/prenews_clusters.yaml (read-only)",
        }
    store_mode = env.get("PQP_MARKET_STORE", "").strip().lower()
    if store_mode == "sqlite":  # R10-1: opt-in local market-data store (never the pqp database)
        home = env.get("PQP_HOME", "").strip()
        if not home:
            raise ConfigurationError("PQP_MARKET_STORE=sqlite needs an explicit PQP_HOME")
        from pqp.market_data.localstore import LocalBarStore

        hub.store = LocalBarStore(Path(home) / "data" / "market.sqlite", clock=clock)
        status["local_store"] = {
            "status": "CONFIGURED",
            "detail": "1d / 1h / 15m persisted "
            "under PQP_HOME/data (SQLite; not the production database)",
        }
    elif store_mode:
        raise ConfigurationError(f"PQP_MARKET_STORE={store_mode!r}: only 'sqlite' is supported")
    official = [n for n in names if n in OFFICIAL and n in built]
    if official:  # R9: free official data sets (memory only)
        hub.official = OfficialDataCollector(official, settings, clock=clock)
        for n in official:
            status[n]["detail"] = "official free API; status per collection (Provider Monitor)"
    log.info("live data hub: %s", ", ".join(f"{k}={v['status']}" for k, v in status.items()))
    return hub
