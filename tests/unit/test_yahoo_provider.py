"""YahooFinanceProvider against a mocked yfinance (no network). Inputs are test data."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from pqp.calendar import get_calendar
from pqp.core.config import Settings
from pqp.core.enums import (
    AssetType,
    CorporateActionType,
    Interval,
    MarketSession,
    PriceAdjustment,
    ProviderState,
    VerificationStatus,
)
from pqp.market_data.providers.base import (
    BarsRequest,
    Capability,
    CorporateActionsRequest,
    SymbolRef,
)
from pqp.market_data.providers.errors import (
    DataFormatError,
    NotSupportedError,
    ProviderUnavailableError,
    RateLimitedError,
    SymbolNotFoundError,
)
from pqp.market_data.providers.yahoo import YahooFinanceProvider, frame_to_payload, map_error
from tests.contracts.provider_contract import assert_bars_contract, assert_health_contract
from tests.fakes.yahoo import (
    COLUMNS,
    HTTPError,
    Script,
    Timeout,
    YFRateLimitError,
    daily_frame,
    intraday_frame,
)

ET = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 7, 17, 0, tzinfo=UTC)  # Saturday


def ref(symbol: str = "ZZS", asset_type: AssetType = AssetType.STOCK) -> SymbolRef:
    return SymbolRef(
        instrument_id=7,
        vendor_symbol=symbol,
        asset_type=asset_type,
        verification=VerificationStatus.VERIFIED,
    )


def provider(script: Script, now: datetime = NOW) -> YahooFinanceProvider:
    return YahooFinanceProvider(
        Settings(_env_file=None),
        ticker_factory=script.factory(),  # type: ignore[call-arg]
        clock=lambda: now,
    )


def utc(y: int, m: int, d: int, h: int = 0, mi: int = 0) -> datetime:
    return datetime(y, m, d, h, mi, tzinfo=UTC)


def request(
    interval: Interval = Interval.D1,
    start: datetime | None = None,
    end: datetime | None = None,
    asset_type: AssetType = AssetType.STOCK,
    **kw: object,
) -> BarsRequest:
    start = start or utc(2026, 11, 2)
    end = end or utc(2026, 11, 7)
    adjustment = PriceAdjustment.NONE if asset_type is AssetType.INDEX else PriceAdjustment.SPLIT
    return BarsRequest(
        symbol=ref(asset_type=asset_type),
        interval=interval,
        start=start,
        end=end,
        adjustment=adjustment,
        **kw,
    )  # type: ignore[arg-type]


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


# ---- daily bars ---------------------------------------------------------------------------------


def test_daily_bars_split_basis_and_adjusted_close() -> None:
    script = Script()
    script.set("ZZS", daily_frame(date(2026, 11, 2), date(2026, 11, 6)))
    p = provider(script)
    req = request(also_adjustments=(PriceAdjustment.SPLIT_DIVIDEND,))
    result = run(p.fetch_bars(req))
    split = [b for b in result.records if b.adjustment is PriceAdjustment.SPLIT]
    adj = [b for b in result.records if b.adjustment is PriceAdjustment.SPLIT_DIVIDEND]
    assert len(split) == len(adj) == 5
    first = split[0]
    assert first.bar_start_ts == datetime(
        2026, 11, 2, 9, 30, tzinfo=ET
    )  # session open, not midnight
    assert first.source_ts == datetime(2026, 11, 2, tzinfo=ET)  # vendor label kept
    assert (first.open, first.high, first.low, first.close) == (
        Decimal("99.800000"),
        Decimal("101.000000"),
        Decimal("99.000000"),
        Decimal("100.000000"),
    )
    assert first.volume == Decimal("1000000.0") and first.is_final and first.session is None
    assert adj[0].close == Decimal("99.000000") and adj[0].open is None and adj[0].volume is None
    assert result.unavailable == ()
    assert_bars_contract(p, req, result, get_calendar())
    # Lineage: the raw payload is the full frame, and all records share its received_at.
    raw = result.batches[0].raw
    assert raw.endpoint == "Ticker.history" and raw.payload_json is not None
    assert raw.payload_json["columns"][:4] == ["Open", "High", "Low", "Close"]
    assert raw.request_params["auto_adjust"] is False and raw.request_params["symbol"] == "ZZS"
    call = script.calls[0][1]
    assert call["auto_adjust"] is False and call["actions"] is False and call["interval"] == "1d"


def test_index_is_unadjusted_and_has_no_adjusted_rows() -> None:
    script = Script()
    script.set("ZZS", daily_frame(date(2026, 11, 2), date(2026, 11, 6)))
    req = request(asset_type=AssetType.INDEX, also_adjustments=(PriceAdjustment.SPLIT_DIVIDEND,))
    result = run(provider(script).fetch_bars(req))
    assert {b.adjustment for b in result.records} == {PriceAdjustment.NONE}
    assert len(result.records) == 5


@pytest.mark.parametrize(
    ("asset_type", "basis"),
    [
        (AssetType.STOCK, PriceAdjustment.NONE),  # Yahoo has no unadjusted stock prices
        (AssetType.ETF, PriceAdjustment.SPLIT_DIVIDEND),
        (AssetType.INDEX, PriceAdjustment.SPLIT),
    ],
)
def test_unsupported_price_basis_rejected(asset_type: AssetType, basis: PriceAdjustment) -> None:
    req = BarsRequest(
        symbol=ref(asset_type=asset_type),
        interval=Interval.D1,
        start=utc(2026, 11, 2),
        end=utc(2026, 11, 7),
        adjustment=basis,
    )
    with pytest.raises(NotSupportedError):
        run(provider(Script()).fetch_bars(req))


def test_nan_values_become_none_not_zero() -> None:
    script = Script()
    script.set(
        "ZZS",
        daily_frame(
            date(2026, 11, 2),
            date(2026, 11, 3),
            overrides={date(2026, 11, 3): {"High": float("nan"), "Volume": float("nan")}},
        ),
    )
    bars = run(provider(script).fetch_bars(request())).records
    assert bars[1].high is None and bars[1].volume is None and bars[1].close is not None


def test_all_empty_rows_are_missing_bars_not_bars() -> None:
    nan = float("nan")
    script = Script()
    script.set(
        "ZZS",
        daily_frame(
            date(2026, 11, 2),
            date(2026, 11, 6),
            overrides={
                date(2026, 11, 4): {
                    "Open": nan,
                    "High": nan,
                    "Low": nan,
                    "Close": nan,
                    "Adj Close": nan,
                    "Volume": nan,
                }
            },
        ),
    )
    result = run(
        provider(script).fetch_bars(request(also_adjustments=(PriceAdjustment.SPLIT_DIVIDEND,)))
    )
    days = {b.bar_start_ts.date() for b in result.records}
    assert date(2026, 11, 4) not in days and len(days) == 4
    assert any("1 empty vendor row" in u for u in result.unavailable)
    # the raw payload still holds the vendor's empty row
    assert len(result.batches[0].raw.payload_json["data"]) == 5  # type: ignore[index]


def test_holiday_bar_kept_with_vendor_label() -> None:
    # A vendor row on Thanksgiving is kept (never dropped); quality flags it later.
    script = Script()
    script.set(
        "ZZS", daily_frame(date(2026, 11, 25), date(2026, 11, 27), extra_days=[date(2026, 11, 26)])
    )
    req = request(start=utc(2026, 11, 25), end=utc(2026, 11, 28))
    bars = run(provider(script, now=utc(2026, 12, 1)).fetch_bars(req)).records
    thanksgiving = [b for b in bars if b.source_ts.date() == date(2026, 11, 26)]
    assert len(thanksgiving) == 1 and thanksgiving[0].bar_start_ts == datetime(
        2026, 11, 26, tzinfo=ET
    )


def test_partial_daily_bar_is_not_final() -> None:
    script = Script()
    script.set("ZZS", daily_frame(date(2026, 11, 6), date(2026, 11, 6)))
    during_session = utc(2026, 11, 6, 18)  # 13:00 ET Friday
    bars = run(
        provider(script, now=during_session).fetch_bars(request(end=utc(2026, 11, 7)))
    ).records
    assert len(bars) == 1 and not bars[0].is_final


# ---- weekly / monthly ---------------------------------------------------------------------------


def test_weekly_bars_align_to_first_session_and_window() -> None:
    script = Script()
    weeks = pd.DatetimeIndex([datetime(2026, 1, 12, tzinfo=ET), datetime(2026, 1, 19, tzinfo=ET)])
    frame = pd.DataFrame([[1, 2, 0.5, 1.5, 1.4, 10, 0, 0]] * 2, index=weeks, columns=COLUMNS)
    script.set("ZZS", frame)
    req = request(Interval.W1, start=utc(2026, 1, 12), end=utc(2026, 1, 31))
    bars = run(provider(script).fetch_bars(req)).records
    # MLK day: the week of Jan 19 starts on Tuesday Jan 20.
    assert [b.bar_start_ts for b in bars] == [
        datetime(2026, 1, 12, 9, 30, tzinfo=ET),
        datetime(2026, 1, 20, 9, 30, tzinfo=ET),
    ]
    # Yahoo pads to the week containing `start`; bars before the window are not returned.
    req_late = request(Interval.W1, start=utc(2026, 1, 14), end=utc(2026, 1, 31))
    assert len(run(provider(script).fetch_bars(req_late)).records) == 1


def test_monthly_bar_starts_on_first_session() -> None:
    script = Script()
    frame = pd.DataFrame(
        [[1, 2, 0.5, 1.5, 1.4, 10, 0, 0]],
        index=pd.DatetimeIndex([datetime(2026, 11, 1, tzinfo=ET)]),
        columns=COLUMNS,
    )
    script.set("ZZS", frame)
    bars = run(
        provider(script).fetch_bars(
            request(Interval.MO1, start=utc(2026, 11, 1), end=utc(2026, 12, 1))
        )
    ).records
    assert bars[0].bar_start_ts == datetime(2026, 11, 2, 9, 30, tzinfo=ET)  # Nov 1 is a Sunday
    assert not bars[0].is_final  # month not over on Nov 7


# ---- intraday -----------------------------------------------------------------------------------


def test_intraday_chunking_and_history_limit() -> None:
    script = Script()
    script.set("ZZS", intraday_frame([]))
    req = request(Interval.M1, start=NOW - timedelta(days=45), end=NOW)
    result = run(provider(script).fetch_bars(req))
    assert len(script.calls) == 5  # 29 days available / 7-day chunks
    assert any("beyond Yahoo" in u for u in result.unavailable)
    first_start = script.calls[0][1]["start"]
    assert first_start >= NOW - timedelta(days=30)


def test_intraday_bars_labelled_by_start_with_session() -> None:
    cal = get_calendar()
    stamps = cal.expected_bar_starts(Interval.H1, utc(2026, 11, 5), utc(2026, 11, 6))
    script = Script()
    script.set("ZZS", intraday_frame(list(stamps)))
    req = request(Interval.H1, start=utc(2026, 11, 5), end=utc(2026, 11, 6))
    p = provider(script)
    result = run(p.fetch_bars(req))
    assert [b.bar_start_ts for b in result.records] == list(stamps.to_pydatetime())
    assert all(b.session is MarketSession.REGULAR for b in result.records)
    assert result.records[-1].is_final  # 15:30-16:00 bar ended before NOW
    assert_bars_contract(p, req, result, cal)


def test_empty_response_reported_as_unavailable() -> None:
    script = Script()
    script.set("ZZS", daily_frame(date(2026, 11, 7), date(2026, 11, 7)))  # weekend -> empty
    result = run(provider(script).fetch_bars(request(start=utc(2026, 11, 7), end=utc(2026, 11, 8))))
    assert result.records == () and "no data returned" in result.unavailable[0]


# ---- errors -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (YFRateLimitError("Too Many Requests"), RateLimitedError),
        (HTTPError("HTTP Error 429: Too Many Requests"), RateLimitedError),
        (HTTPError("HTTP Error 404: "), SymbolNotFoundError),
        (Timeout("timed out"), ProviderUnavailableError),
        (ConnectionError("reset"), ProviderUnavailableError),
        (HTTPError("HTTP Error 502: Bad Gateway"), ProviderUnavailableError),
        (KeyError("chart"), DataFormatError),
    ],
)
def test_error_mapping(exc: Exception, expected: type) -> None:
    script = Script()
    script.set("ZZS", exc)
    with pytest.raises(expected):
        run(provider(script).fetch_bars(request()))
    assert isinstance(map_error(exc, "ZZS"), expected)


def test_missing_columns_is_format_error() -> None:
    script = Script()
    script.set("ZZS", daily_frame(date(2026, 11, 2), date(2026, 11, 3)).drop(columns=["Volume"]))
    with pytest.raises(DataFormatError, match="missing columns"):
        run(provider(script).fetch_bars(request()))


# ---- corporate actions ------------------------------------------------------------


def test_corporate_actions_split_and_dividend() -> None:
    script = Script()
    script.set(
        "ZZS",
        daily_frame(
            date(2024, 6, 7),
            date(2024, 6, 12),
            overrides={
                date(2024, 6, 10): {"Stock Splits": 10.0},
                date(2024, 6, 11): {"Dividends": 0.01},
            },
        ),
    )
    req = CorporateActionsRequest(symbol=ref(), start=date(2024, 6, 1), end=date(2024, 6, 30))
    actions = run(provider(script).fetch_corporate_actions(req)).records
    assert [(a.action_type, a.ex_date) for a in actions] == [
        (CorporateActionType.SPLIT, date(2024, 6, 10)),
        (CorporateActionType.CASH_DIVIDEND, date(2024, 6, 11)),
    ]
    assert actions[0].split_ratio == Decimal("10.0") and actions[1].cash_amount == Decimal("0.01")
    assert actions[1].details == {"amount_basis": "split_adjusted"}


def test_no_corporate_actions_for_index() -> None:
    req = CorporateActionsRequest(
        symbol=ref(asset_type=AssetType.INDEX), start=date(2024, 1, 1), end=date(2024, 2, 1)
    )
    with pytest.raises(NotSupportedError):
        run(provider(Script()).fetch_corporate_actions(req))


# ---- health / descriptor ----------------------------------------------------------------------


def test_verify_ok_and_failure() -> None:
    script = Script()
    script.set("SPY", daily_frame(date(2026, 11, 2), date(2026, 11, 6)))
    p = provider(script)
    health = run(p.verify())
    assert health.state is ProviderState.OK and health.latency_ms is not None
    assert set(health.capabilities) == {Capability.HISTORICAL_BARS, Capability.CORPORATE_ACTIONS}
    assert_health_contract(p, health)
    script.set("SPY", YFRateLimitError("Too Many Requests"))
    bad = run(provider(script).verify())
    assert bad.state is ProviderState.RATE_LIMITED and bad.latency_ms is None


def test_descriptor_declares_price_bases_and_limits() -> None:
    spec = YahooFinanceProvider.descriptor.spec(Capability.HISTORICAL_BARS)
    assert spec is not None
    assert PriceAdjustment.SPLIT in spec.adjustments and spec.max_history[Interval.M1] == timedelta(
        days=30
    )
    assert spec.max_history[Interval.D1] is None
    assert YahooFinanceProvider.descriptor.sdk_module == "yfinance"


def test_payload_json_handles_nan() -> None:
    frame = daily_frame(
        date(2026, 11, 2), date(2026, 11, 2), overrides={date(2026, 11, 2): {"Close": float("nan")}}
    )
    payload = frame_to_payload(frame)
    assert payload["data"][0][3] is None and payload["index"][0].startswith("2026-11-02T00:00:00")
