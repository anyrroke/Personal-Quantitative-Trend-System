"""Options providers and normalization (2026-12-19): ORATS (documented fields, MockTransport),
Longbridge option methods (fake SDK), IBKR option definitions (fake backend), Cboe (free delayed
quote feed, MockTransport), Yahoo / ORATS / Longbridge normalization, and the engine on fakes.
SYNTHETIC payloads; no network. These are MOCK_TESTED - not live verification."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from pqp.core.config import Settings
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.options import normalize
from pqp.market_data.options.engine import EngineSources, OptionsIntelEngine, UniverseEntry
from pqp.market_data.providers import cboe, orats
from pqp.market_data.providers.base import FeedType
from pqp.market_data.providers.errors import DataFormatError, SymbolNotFoundError
from pqp.market_data.providers.longbridge import LongbridgeProvider
from pqp.options_intel.contracts import Basis, Quality, validate
from tests.fakes.cboe import ACCESS_DENIED_XML, options_payload, quotes_only_payload
from tests.unit.options_intel.helpers import NOW, R

TODAY = NOW.date()


def settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[arg-type]


# ---- ORATS --------------------------------------------------------------------------------------


def strike_row(k: float, dte: int = 30) -> dict[str, Any]:
    e = (TODAY + timedelta(days=dte)).isoformat()
    return {
        "ticker": "SPY",
        "tradeDate": TODAY.isoformat(),
        "expirDate": e,
        "dte": dte,
        "strike": k,
        "stockPrice": 600.5,
        "callVolume": 120,
        "callOpenInterest": 4000,
        "putVolume": 300,
        "putOpenInterest": 6000,
        "callBidPrice": 10.1,
        "callAskPrice": 10.3,
        "putBidPrice": 9.0,
        "putAskPrice": 9.2,
        "callMidIv": 0.18,
        "putMidIv": 0.2,
        "smvVol": 0.19,
        "delta": 0.52,
        "gamma": 0.01,
        "theta": -0.2,
        "vega": 0.6,
        "rho": 0.2,
        "updatedAt": NOW.isoformat(),
    }


def orats_client(handler: Any, token: str = "SYNTHETIC-TOKEN") -> orats.OratsProvider:
    return orats.OratsProvider(
        settings(orats_token=SecretStr(token)),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    )


def test_orats_sends_documented_paths_and_never_exposes_the_token() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"data": [strike_row(600), strike_row(610)]})

    rows = asyncio.run(orats_client(handler).strikes(["SPY"], dte="25,35"))
    assert len(rows) == 2 and seen[0].url.path == "/datav2/strikes"
    assert seen[0].url.params["ticker"] == "SPY" and seen[0].url.params["dte"] == "25,35"
    assert "authorization" not in {k.lower() for k in seen[0].headers}
    with pytest.raises(ValueError):
        asyncio.run(orats_client(handler).strikes([f"T{i}" for i in range(11)]))


def test_orats_without_token_sends_nothing_and_permission_errors_are_reported() -> None:
    calls: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(402, json={"message": "not in plan"})

    empty = orats.OratsProvider(
        settings(orats_token=SecretStr("")), transport=httpx.MockTransport(handler)
    )
    with pytest.raises(MissingCredentialsError):
        asyncio.run(empty.strikes(["SPY"]))
    assert set(asyncio.run(empty.verify()).values()) == {"BLOCKED_CREDENTIALS"} and not calls
    v = asyncio.run(orats_client(handler).verify())
    assert set(v.values()) == {"BLOCKED_PERMISSION"} and set(v) == set(orats.PROBES)


def test_orats_time_sales_no_tape_is_empty_not_an_error() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "no tape"})

    assert asyncio.run(orats_client(handler).time_sales("SPY")) == []
    with pytest.raises(ValueError):  # hist requires a trade date (documented)
        asyncio.run(orats_client(handler).time_sales("SPY", live=False))


def test_orats_rows_normalise_with_vendor_call_greeks_and_model_put_greeks() -> None:
    snap = normalize.from_orats_strikes(
        [strike_row(600), strike_row(610)], spot=601.0, spot_source="test quote", now=NOW, r=R
    )
    calls = [c for c in snap.contracts if c.is_call]
    puts = [c for c in snap.contracts if not c.is_call]
    assert calls[0].greeks_basis is Basis.VENDOR and calls[0].delta == 0.52
    assert puts[0].greeks_basis is Basis.MODEL_COMPUTED and puts[0].delta < 0
    assert snap.underlying_price == 601.0 and "VENDOR_REFERENCE_PRICE_NOT_USED" in snap.flags
    far = normalize.from_orats_strikes([strike_row(600)], spot=650.0, spot_source="q", now=NOW, r=R)
    assert "VENDOR_REFERENCE_PRICE_DIFFERS_FROM_QUOTE" in far.flags


def test_orats_trades_keep_blank_aggressor_unknown() -> None:
    rows = [
        {
            "symbol": "SPY261218C00600000",
            "expirDate": "2026-12-18",
            "strike": 600,
            "callPut": "C",
            "price": 2.5,
            "size": 10,
            "eventTime": NOW.isoformat(),
            "aggressorSide": "",
            "bidPrice": 2.4,
            "askPrice": 2.6,
        },
        {
            "symbol": "SPY261218P00590000",
            "expirDate": "2026-12-18",
            "strike": 590,
            "callPut": "P",
            "price": 1.0,
            "size": 5,
            "eventTime": NOW.isoformat(),
            "aggressorSide": "BUY",
        },
    ]
    t = normalize.trades_from_orats(rows)
    assert t[0].aggressor_side is None and t[1].aggressor_side == "BUY"


def cboe_client(handler: Any) -> cboe.CboeProvider:
    return cboe.CboeProvider(settings(), transport=httpx.MockTransport(handler), clock=lambda: NOW)


def test_cboe_adapter_has_no_trading_or_account_paths() -> None:
    import inspect

    text = inspect.getsource(cboe).lower()
    for word in ("portfolio", "/orders", "balance", "create_order", "cancel_order", "amend"):
        assert word not in text, word
    allowed = {"options/{symbol}.json"}
    assert allowed == cboe.READ_ONLY_PATHS


def test_cboe_sends_only_the_documented_path_with_a_referer_and_parses_real_shaped_rows() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=options_payload("ZZTEST"))

    chain = asyncio.run(cboe_client(handler).get_option_chain("ZZTEST"))
    assert len(seen) == 1
    assert seen[0].url.path == "/api/global/delayed_quotes/options/ZZTEST.json"
    assert seen[0].headers["referer"] == cboe.REFERER
    assert chain.underlying == "ZZTEST" and chain.expiry == date(2026, 12, 18)
    assert chain.expirations_available == ("2026-12-18", "2027-01-15")
    assert {c.feed for c in chain.contracts} == {FeedType.DELAYED}
    call = next(c for c in chain.contracts if c.right == "CALL" and c.strike == Decimal("100"))
    assert call.last_trade_at == datetime(2026, 12, 18, 20, 45, 3, tzinfo=UTC)  # ET -> UTC (EST)
    never_traded = next(c for c in chain.contracts if c.right == "PUT")
    assert never_traded.last_trade_at is None
    weird_root = next(c for c in chain.contracts if c.strike == Decimal("105"))
    assert weird_root.contract == "B1ZZTEST261218C00105000" and weird_root.right == "CALL"
    later = asyncio.run(cboe_client(handler).get_option_chain("ZZTEST", expiry="2027-01-15"))
    assert later.expiry == date(2027, 1, 15) and len(later.contracts) == 1


def test_cboe_unknown_symbol_and_bad_shape_are_never_guessed() -> None:
    def not_found(req: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text=ACCESS_DENIED_XML, headers={"content-type": "text/xml"})

    with pytest.raises(SymbolNotFoundError):
        asyncio.run(cboe_client(not_found).get_option_chain("ZZZZNOTREAL"))

    def wrong_shape(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=quotes_only_payload("ZZTEST"))

    with pytest.raises(DataFormatError):
        asyncio.run(cboe_client(wrong_shape).get_option_chain("ZZTEST"))


def test_cboe_verify_reports_real_call_outcome() -> None:
    def ok(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=options_payload("SPY"))

    v = asyncio.run(cboe_client(ok).verify())
    assert v["status"] == "LIVE_VERIFIED" and v["contracts"] > 0

    def unreachable(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    v2 = asyncio.run(cboe_client(unreachable).verify())
    assert v2["status"] == "BLOCKED_NETWORK"


# ---- Longbridge / IBKR -------------------------------------------------------------------------


@dataclass
class FakeLbOptions:
    permission: bool = True
    calls: list[str] = field(default_factory=list)

    def option_chain_expiry_date_list(self, symbol: str) -> list[date]:
        self.calls.append("expiries")
        return [TODAY + timedelta(days=30)]

    def option_chain_info_by_date(self, symbol: str, expiry: date) -> list[Any]:
        return [
            type(
                "S",
                (),
                {
                    "price": Decimal("600"),
                    "call_symbol": "SPY261218C600000.US",
                    "put_symbol": "SPY261218P600000.US",
                    "standard": True,
                },
            )()
        ]

    def option_quote(self, symbols: list[str]) -> list[Any]:
        if not self.permission:
            from tests.fakes.brokers import FakeOpenApiException

            raise FakeOpenApiException(301604, "no quote permission for US options (OPRA)")
        return [
            type(
                "Q",
                (),
                {
                    "symbol": s,
                    "underlying_symbol": "SPY.US",
                    "expiry_date": TODAY + timedelta(days=30),
                    "strike_price": Decimal("600"),
                    "direction": "OptionDirection.Call" if "C" in s else "OptionDirection.Put",
                    "last_done": Decimal("9"),
                    "volume": 100,
                    "open_interest": 2000,
                    "implied_volatility": Decimal("0.19"),
                    "timestamp": NOW,
                    "contract_type": "American",
                },
            )()
            for s in symbols
        ]


def lb(ctx: FakeLbOptions) -> LongbridgeProvider:
    return LongbridgeProvider(settings(), api_factory=lambda s: (ctx, None))  # type: ignore[arg-type]


def test_longbridge_option_methods_and_normalisation() -> None:
    p = lb(FakeLbOptions())
    assert asyncio.run(p.option_expiries("SPY.US")) == [TODAY + timedelta(days=30)]
    strikes = asyncio.run(p.option_strikes("SPY.US", TODAY + timedelta(days=30)))
    quotes = asyncio.run(p.option_quotes([strikes[0]["call_symbol"], strikes[0]["put_symbol"]]))
    snap = normalize.from_longbridge(
        quotes, underlying="SPY", spot=601.0, spot_source="q", now=NOW, r=R
    )
    assert {c.option_type for c in snap.contracts} == {"CALL", "PUT"}
    assert all(c.bid is None and "NO_BID_ASK_IN_SDK" in c.quality_flags for c in snap.contracts)
    assert all(c.greeks_basis is Basis.MODEL_COMPUTED for c in snap.contracts)


def test_longbridge_missing_option_permission_is_a_permission_error() -> None:
    from pqp.market_data.providers.errors import PermissionDeniedError

    with pytest.raises(PermissionDeniedError):
        asyncio.run(lb(FakeLbOptions(permission=False)).option_quotes(["X"]))


def test_ibkr_option_definitions_need_backend_support() -> None:
    from pqp.market_data.providers import ibkr
    from pqp.market_data.providers.errors import NotSupportedError
    from tests.fakes.brokers import FakeIbkrBackend
    from tests.unit.p3d.helpers import ref

    class WithParams(FakeIbkrBackend):
        async def option_params(self, conid: int) -> list[dict[str, Any]]:
            return [{"exchange": "SMART", "expirations": ["20270115"], "strikes": [590.0, 600.0]}]

    async def no_wait(_s: float) -> None:
        return None

    contracts = {"SPY": {"conid": 7, "currency": "USD", "exchange": "ARCA", "market": "US"}}
    p = ibkr.IbkrProvider(settings(), backend=WithParams(contracts=contracts), sleep=no_wait)
    rows = asyncio.run(p.option_definitions(ref("SPY", 21)))
    assert rows[0]["strikes"] == [590.0, 600.0]
    plain = ibkr.IbkrProvider(
        settings(), backend=FakeIbkrBackend(contracts=contracts), sleep=no_wait
    )
    with pytest.raises(NotSupportedError):
        asyncio.run(plain.option_definitions(ref("SPY", 21)))


# ---- normalization quality ----------------------------------------------------------------------


@dataclass
class Q:  # Yahoo-shaped option quote
    contract: str
    expiry: date
    right: str
    strike: Decimal
    last: Decimal | None
    bid: Decimal | None
    ask: Decimal | None
    volume: Decimal | None
    open_interest: Decimal | None
    implied_volatility: Decimal | None
    last_trade_at: datetime | None
    underlying: str = "RUT"


@dataclass
class Ch:
    underlying: str
    expiry: date
    contracts: list[Q]
    expirations_available: tuple[str, ...] = ()
    source: str = "yahoo_market"


def yq(iv: str, traded: timedelta, bid: str | None = "1.0") -> Q:
    e = TODAY + timedelta(days=30)
    return Q(
        "X",
        e,
        "CALL",
        Decimal("100"),
        Decimal("1.1"),
        Decimal(bid) if bid else None,
        Decimal("1.2"),
        Decimal("5"),
        Decimal("50"),
        Decimal(iv),
        NOW - traded,
    )


def test_yahoo_placeholder_iv_is_dropped_and_chain_staleness_uses_the_newest_trade() -> None:
    fresh = normalize.from_yahoo(
        [Ch("RUT", TODAY, [yq("0.00001", timedelta(hours=20)), yq("0.2", timedelta(days=9))])],
        spot=100.0,
        spot_source="q",
        now=NOW,
        r=R,
    )
    a, b = fresh.contracts
    assert a.implied_volatility is None and "IMPLAUSIBLE_IV_LOW" in a.quality_flags
    assert "STALE_DATA" not in fresh.flags  # an old deep-OTM print does not age the chain
    assert b.data_quality_status is not Quality.STALE_DATA
    old = normalize.from_yahoo(
        [Ch("X", TODAY, [yq("0.2", timedelta(days=5))])], spot=100.0, spot_source="q", now=NOW, r=R
    )
    assert "STALE_DATA" in old.flags
    assert old.contracts[0].data_quality_status is Quality.STALE_DATA
    assert validate(a, NOW).implied_volatility is None


# ---- engine -----------------------------------------------------------------------------


class FakeChains:
    async def get_option_chain(self, symbol: str, expiry: str | None = None) -> Any:
        if symbol == "^GSPC":
            raise ValueError("^GSPC: no option expirations")
        if symbol == "BAD":
            raise RuntimeError("boom")
        from tests.unit.options_intel.helpers import chain

        snap = chain(symbol)
        e = sorted({c.expiration_date for c in snap.contracts})
        pick = date.fromisoformat(expiry) if expiry else e[0]
        qs = [
            Q(
                c.contract_symbol,
                c.expiration_date,
                c.option_type,
                Decimal(str(c.strike)),
                Decimal(str(c.last)),
                Decimal(str(c.bid)),
                Decimal(str(c.ask)),
                Decimal(str(c.volume)),
                Decimal(str(c.open_interest)),
                Decimal(str(c.implied_volatility)),
                NOW - timedelta(hours=1),
                symbol,
            )
            for c in snap.contracts
            if c.expiration_date == pick
        ]
        return Ch(symbol, pick, qs, tuple(x.isoformat() for x in e))


def test_engine_isolates_failures_and_reports_missing_options_honestly() -> None:
    u = [
        UniverseEntry("AAPL", "AAPL", 8, "STOCK"),
        UniverseEntry("SPX", "^GSPC", 14, "INDEX"),
        UniverseEntry("SPY", "SPY", 21, "ETF", "SPX"),
        UniverseEntry("BAD", "BAD", 99, "STOCK"),
    ]
    eng = OptionsIntelEngine(
        u,
        EngineSources(chains=FakeChains(), spot=lambda s: (100.0, "test quote")),
        clock=lambda: NOW,
    )
    asyncio.run(eng.refresh())
    ov = eng.overview()
    assert ov["coverage"]["AAPL"] in ("OK", "PARTIAL_DATA")
    assert ov["coverage"]["SPX"] == "NOT_AVAILABLE"
    assert "NO_OPTIONS_LISTED_AT_PROVIDER" in eng.reports["SPX"]["flags"]
    assert "chain:SPX" not in ov["errors"] and "chain:BAD" in ov["errors"]
    assert ov["risk_free_rate"]["basis"] == "ASSUMED_RISK_FREE_4PCT"
    assert ov["groups"]["sp500"]["components"]["tail_risk"]["representative"] == "SPY"
    assert ov["answers"]["q8_forward_distribution"]["answer"] == "INSUFFICIENT_DATA"
    asyncio.run(eng.refresh_calibration())
    assert eng.calibration["status"] == "BLOCKED_CREDENTIALS"


# ---- service / API layer ----------------------------------------------------------------------


def test_service_reports_unconfigured_and_configured_options_intel() -> None:
    from pqp.market_data.live import HubConfig, LiveDataHub
    from pqp.services.live import LiveDataService
    from pqp.services.result import ContractStatus

    bare = LiveDataHub(HubConfig(watchlist=[]), clock=lambda: NOW)
    svc = LiveDataService(bare, lambda: NOW)
    for res in (svc.options_overview(), svc.options_underlying("SPY"), svc.options_calibration()):
        assert res.status is ContractStatus.INSUFFICIENT_DATA and res.value is None
        assert res.flags == ("NO_DATA_SOURCE_CONFIGURED",)
    u = [UniverseEntry("SPY", "SPY", 21, "ETF", "SPX")]
    eng = OptionsIntelEngine(
        u,
        EngineSources(chains=FakeChains(), spot=lambda s: (100.0, "test quote")),
        clock=lambda: NOW,
    )
    hub = LiveDataHub(HubConfig(watchlist=[]), options_engine=eng, clock=lambda: NOW)
    svc = LiveDataService(hub, lambda: NOW)
    before = svc.options_overview()
    assert before.status is ContractStatus.INSUFFICIENT_DATA and "NO_DATA_YET" in before.flags
    asyncio.run(eng.refresh())
    after = svc.options_overview()
    assert after.status is ContractStatus.PARTIAL and "UNCALIBRATED" in after.flags
    one = svc.options_underlying("SPY")
    assert one.value is not None and one.value["underlying"] == "SPY"
    assert svc.options_underlying("NOPE").status is ContractStatus.INSUFFICIENT_DATA


def test_performance_full_registry_sized_universe_is_fast() -> None:
    """24 underlyings x 4 expiries x 62 contracts analysed + aggregated well under the 10-minute
    refresh interval (CPU only; the network fetch is separate)."""
    import time

    from pqp.options_intel import aggregate as agg
    from pqp.options_intel import sentiment
    from tests.unit.options_intel.helpers import chain, closes

    t0 = time.perf_counter()
    units = []
    for i in range(24):
        rep = sentiment.analyse(
            chain(f"S{i}"),
            underlying=f"S{i}",
            instrument_id=i,
            asset_type="STOCK",
            now=NOW,
            r=R,
            closes=closes(300),
        ).as_dict()
        units.append(agg.Unit(f"S{i}", i, "STOCK", rep, "Technology", None, "t", None, 1e9))
    agg.answers(units, agg.groups(units))
    assert time.perf_counter() - t0 < 30.0
