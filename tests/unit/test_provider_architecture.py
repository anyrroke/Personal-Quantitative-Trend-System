"""Phase 3A: provider interfaces, registry, config, priority resolution, quality contract."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from pqp.calendar import get_calendar
from pqp.core.asset_profiles import profile_for
from pqp.core.config import Settings
from pqp.core.enums import (
    AssetType,
    CheckType,
    DataCategory,
    Interval,
    ProviderState,
    QualityStatus,
    Severity,
    VerificationStatus,
)
from pqp.core.errors import ConfigurationError, MissingCredentialsError
from pqp.market_data.priority import PriorityRule, resolve_sources
from pqp.market_data.providers import (
    Availability,
    BarsRequest,
    Capability,
    CapabilitySpec,
    FetchResult,
    ProviderDescriptor,
    ProviderRegistry,
    RawEnvelope,
    SymbolRef,
)
from pqp.market_data.providers.base import (
    CAPABILITY_CATEGORY,
    HistoricalBarsProvider,
    MacroDataProvider,
    implemented_capabilities,
)
from pqp.market_data.providers.config import (
    ProviderConfig,
    ProvidersConfig,
    RetryPolicy,
    load_providers_config,
)
from pqp.market_data.providers.errors import (
    AuthenticationError,
    PermissionDeniedError,
    ProviderUnavailableError,
    QuotaExhaustedError,
    RateLimitedError,
    SdkNotInstalledError,
)
from pqp.market_data.quality.base import (
    DEFAULT_THRESHOLDS,
    QualityIssue,
    combine_score,
    status_for,
)
from tests.contracts.provider_contract import assert_bars_contract, assert_health_contract
from tests.unit.fake_providers import FakeBarsProvider

ROOT = Path(__file__).resolve().parents[2]
UTC0 = datetime(2026, 11, 2, tzinfo=UTC)
SYMBOL = SymbolRef(
    instrument_id=1, vendor_symbol="ZZFAKE", asset_type=AssetType.STOCK,
    verification=VerificationStatus.VERIFIED,
)  # fmt: skip


def settings(**env: str) -> Settings:
    return Settings(_env_file=None, **env)  # type: ignore[call-arg]


# ---- interfaces -------------------------------------------------------------------------------


def test_every_capability_has_interface_and_category() -> None:
    assert set(CAPABILITY_CATEGORY) == set(Capability)
    assert implemented_capabilities(FakeBarsProvider) == {Capability.HISTORICAL_BARS}


def test_declared_capabilities_must_match_implemented_interfaces() -> None:
    with pytest.raises(TypeError, match="do not match"):

        class Liar(HistoricalBarsProvider):  # declares macro but only implements bars
            descriptor = ProviderDescriptor(
                code="internal",
                display_name="liar",
                capabilities=(CapabilitySpec(Capability.MACRO_SERIES, frozenset()),),
            )

    with pytest.raises(TypeError, match="do not match"):

        class Silent(MacroDataProvider):  # implements macro, declares nothing
            descriptor = ProviderDescriptor(code="internal", display_name="x", capabilities=())


def test_capability_spec_support() -> None:
    d = FakeBarsProvider.descriptor
    assert d.supports(Capability.HISTORICAL_BARS, AssetType.STOCK, Interval.D1)
    assert not d.supports(Capability.HISTORICAL_BARS, AssetType.INDEX, Interval.D1)
    assert not d.supports(Capability.HISTORICAL_BARS, AssetType.STOCK, Interval.H1)
    assert not d.supports(Capability.QUOTE_STREAM)


def test_requests_validate() -> None:
    with pytest.raises(ValidationError, match="end must be after start"):
        BarsRequest(symbol=SYMBOL, interval=Interval.D1, start=UTC0, end=UTC0)
    with pytest.raises(ValidationError):
        BarsRequest(symbol=SYMBOL, interval=Interval.D1, start=datetime(2026, 1, 1), end=UTC0)  # noqa: DTZ001
    with pytest.raises(ValidationError, match="payload"):
        RawEnvelope(source="internal", endpoint="x", received_at=UTC0)


def test_fake_provider_passes_contract() -> None:
    provider = FakeBarsProvider(settings())
    request = BarsRequest(
        symbol=SYMBOL, interval=Interval.D1, start=UTC0, end=UTC0 + timedelta(days=7)
    )
    result = asyncio.run(provider.fetch_bars(request))
    assert len(result.records) == 5  # Mon-Fri, no holidays that week
    assert_bars_contract(provider, request, result, get_calendar())
    assert_health_contract(provider, asyncio.run(provider.verify()))


def test_contract_catches_off_grid_bars() -> None:
    provider = FakeBarsProvider(settings())
    request = BarsRequest(
        symbol=SYMBOL, interval=Interval.D1, start=UTC0, end=UTC0 + timedelta(days=7)
    )
    good = asyncio.run(provider.fetch_bars(request))
    bad_bar = good.records[0].model_copy(update={"bar_start_ts": UTC0})  # midnight, not 09:30 ET
    batch = good.batches[0].model_copy(update={"records": (bad_bar,)})
    with pytest.raises(AssertionError, match="calendar bar grid"):
        assert_bars_contract(provider, request, FetchResult(batches=(batch,)), get_calendar())


def test_error_taxonomy() -> None:
    assert ProviderUnavailableError.retryable and RateLimitedError.retryable
    assert not QuotaExhaustedError.retryable  # daily quota: waiting seconds will not help
    assert not AuthenticationError.retryable and not PermissionDeniedError.retryable
    assert PermissionDeniedError.state is ProviderState.NO_PERMISSION
    err = RateLimitedError("yfinance", "429", retry_after=30)
    assert err.retry_after == 30 and "yfinance" in str(err)


# ---- config -------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def providers_config() -> ProvidersConfig:
    return load_providers_config(ROOT / "config" / "providers.yaml")


def test_config_covers_every_data_source(providers_config: ProvidersConfig) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "seed0002", next((ROOT / "alembic" / "versions").glob("0002_*.py"))
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert set(providers_config.providers) == {row[0] for row in module.DATA_SOURCES}


# Providers allowed to be enabled, by phase. Phase 3B: yfinance only.
ENABLED_BY_PHASE = {"yfinance": "pqp.market_data.providers.yahoo:YahooFinanceProvider"}


def test_only_phase_approved_providers_enabled(providers_config: ProvidersConfig) -> None:
    for code, cfg in providers_config.providers.items():
        if code == "internal":
            continue
        if code in ENABLED_BY_PHASE:
            assert cfg.enabled and cfg.adapter == ENABLED_BY_PHASE[code]
        else:
            assert not cfg.enabled, f"{code} must stay disabled until its phase"
            assert cfg.adapter is None


def test_daily_quotas_are_persistent(providers_config: ProvidersConfig) -> None:
    for cfg in providers_config.providers.values():
        for limit in cfg.rate_limits:
            if limit.per_seconds >= 86400:
                assert limit.persistent, f"{cfg.code} daily quota must survive restarts"


def test_config_contains_no_secrets() -> None:
    text = (ROOT / "config" / "providers.yaml").read_text().lower()
    for word in ("api_key:", "secret:", "token:", "password:"):
        assert word not in text


def test_defaults_and_overrides(providers_config: ProvidersConfig) -> None:
    assert providers_config.get("fred").retry.max_attempts == 4  # from defaults
    assert providers_config.get("yfinance").retry.base_delay_s == 5.0  # override
    with pytest.raises(ConfigurationError):
        providers_config.get("nope")


def test_invalid_config_rejected(tmp_path: Path) -> None:
    path = tmp_path / "p.yaml"
    path.write_text("providers:\n  x:\n    rate_limits: [{calls: 0, per_seconds: 1}]\n")
    with pytest.raises(ConfigurationError, match="invalid provider config"):
        load_providers_config(path)
    path.write_text("providers:\n  x:\n    adapter: not-a-path\n")
    with pytest.raises(ConfigurationError):
        load_providers_config(path)


def test_retry_backoff() -> None:
    policy = RetryPolicy(base_delay_s=1, max_delay_s=10)
    assert [policy.delay(n) for n in range(1, 6)] == [1, 2, 4, 8, 10]


# ---- registry ------------------------------------------------------------------------------------


def registry_with(**adapters: tuple[str, bool]) -> ProviderRegistry:
    providers = {
        code: ProviderConfig(code=code, enabled=enabled, adapter=path)
        for code, (path, enabled) in adapters.items()
    }
    return ProviderRegistry(ProvidersConfig(providers=providers), settings())


def test_registry_availability_reasons() -> None:
    reg = registry_with(
        internal=("tests.unit.fake_providers:FakeBarsProvider", True),
        fmp=("tests.unit.fake_providers:CredentialedFakeProvider", True),
        ibkr=("tests.unit.fake_providers:MissingSdkFakeProvider", True),
        fred=("tests.unit.fake_providers:FakeBarsProvider", False),
    )
    states = {s.code: s.availability for s in reg.statuses()}
    assert states == {
        "internal": Availability.AVAILABLE,
        "fmp": Availability.MISSING_CREDENTIALS,
        "ibkr": Availability.SDK_MISSING,
        "fred": Availability.DISABLED,
    }
    assert reg.candidates(Capability.HISTORICAL_BARS, AssetType.STOCK, Interval.D1) == ["internal"]
    assert reg.candidates(Capability.HISTORICAL_BARS, AssetType.INDEX) == []
    assert isinstance(reg.create("internal"), FakeBarsProvider)
    with pytest.raises(MissingCredentialsError, match="FMP_API_KEY"):
        reg.create("fmp")
    with pytest.raises(SdkNotInstalledError):
        reg.create("ibkr")


def test_registry_rejects_wrong_adapter_code() -> None:
    reg = registry_with(yfinance=("tests.unit.fake_providers:FakeBarsProvider", True))
    with pytest.raises(ConfigurationError, match="declares code"):
        reg.status("yfinance")


def test_registry_with_real_config(providers_config: ProvidersConfig) -> None:
    reg = ProviderRegistry(providers_config, settings())
    available = {s.code for s in reg.statuses() if s.availability is Availability.AVAILABLE}
    assert available == {"yfinance"}
    assert reg.candidates(Capability.HISTORICAL_BARS, AssetType.INDEX, Interval.D1) == ["yfinance"]
    assert reg.candidates(Capability.QUOTE_STREAM) == []


# ---- priority ----------------------------------------------------------------------


def R(category: DataCategory, source: str, priority: int, **scope: object) -> PriorityRule:
    return PriorityRule(data_category=category, source=source, priority=priority, **scope)  # type: ignore[arg-type]


RULES = [
    R(DataCategory.BAR, "longbridge", 1),
    R(DataCategory.BAR, "yfinance", 2),
    R(DataCategory.BAR, "alpha_vantage", 3),
    # daily bars: different ranking than intraday
    R(DataCategory.BAR, "yfinance", 1, interval=Interval.D1),
    R(DataCategory.BAR, "fmp", 2, interval=Interval.D1),
    R(DataCategory.BAR, "longbridge", 3, interval=Interval.D1),
    # indices: longbridge index coverage unknown -> not listed at all
    R(DataCategory.BAR, "yfinance", 1, asset_type=AssetType.INDEX),
    # one instrument override
    R(DataCategory.BAR, "fmp", 1, instrument_id=42),
    R(DataCategory.QUOTE, "longbridge", 1),
    R(DataCategory.QUOTE, "yfinance", 2),
    R(DataCategory.QUOTE, "ibkr", 9, is_active=False),
]


def test_default_chain() -> None:
    chain = resolve_sources(
        RULES, DataCategory.BAR, asset_type=AssetType.STOCK, interval=Interval.M5
    )
    assert chain == ["longbridge", "yfinance", "alpha_vantage"]


def test_interval_specific_rules_replace_defaults() -> None:
    chain = resolve_sources(
        RULES, DataCategory.BAR, asset_type=AssetType.STOCK, interval=Interval.D1
    )
    assert chain == ["yfinance", "fmp", "longbridge"]


def test_asset_type_rules_beat_interval_rules() -> None:
    chain = resolve_sources(
        RULES, DataCategory.BAR, asset_type=AssetType.INDEX, interval=Interval.D1
    )
    assert chain == ["yfinance"]


def test_instrument_override_wins() -> None:
    chain = resolve_sources(
        RULES, DataCategory.BAR, asset_type=AssetType.STOCK, instrument_id=42, interval=Interval.D1
    )
    assert chain == ["fmp"]


def test_exclusions_and_inactive_rules() -> None:
    assert resolve_sources(RULES, DataCategory.QUOTE, asset_type=AssetType.STOCK) == [
        "longbridge",
        "yfinance",
    ]
    assert resolve_sources(
        RULES, DataCategory.QUOTE, asset_type=AssetType.STOCK, exclude={"longbridge"}
    ) == ["yfinance"]
    assert resolve_sources(RULES, DataCategory.MACRO) == []


# ---- quality contract --------------------------------------------------------------


def issue(severity: Severity) -> QualityIssue:
    return QualityIssue(check_type=CheckType.PRICE_ANOMALY, severity=severity, message="t")


def test_status_from_issues() -> None:
    assert status_for([]) is QualityStatus.VALID
    assert status_for([issue(Severity.INFO)]) is QualityStatus.VALID
    assert status_for([issue(Severity.WARNING)]) is QualityStatus.SUSPECT
    assert status_for([issue(Severity.WARNING), issue(Severity.ERROR)]) is QualityStatus.INVALID


def test_combine_score() -> None:
    perfect = {"completeness": 1.0, "validity": 1.0, "timeliness": 1.0, "consistency": 1.0}
    assert combine_score(perfect) == 100
    assert combine_score({**perfect, "completeness": 0.5}) == 85
    assert combine_score({}) == 0
    with pytest.raises(ValueError):
        combine_score({"completeness": 1.5})
    with pytest.raises(ValueError):
        combine_score({"vibes": 1.0})


def test_thresholds_differ_by_asset_type() -> None:
    assert set(DEFAULT_THRESHOLDS) == {AssetType.STOCK, AssetType.ETF, AssetType.INDEX}
    index, stock = DEFAULT_THRESHOLDS[AssetType.INDEX], DEFAULT_THRESHOLDS[AssetType.STOCK]
    assert index.max_abs_return_1d < stock.max_abs_return_1d
    assert index.cross_source_tolerance < stock.cross_source_tolerance
    # Volume / bid-ask checks must not run for indices.
    assert not profile_for(AssetType.INDEX).expects_volume


def test_macro_and_fundamental_models() -> None:
    from pqp.core.models import FinancialFact, MacroObservation

    obs = MacroObservation(
        source="fred", source_ts=UTC0, received_at=UTC0, source_series_id="DGS10",
        observation_date=date(2026, 10, 30), vintage_date=date(2026, 11, 2), knowledge_time=UTC0,
    )  # fmt: skip
    assert obs.value is None  # missing value allowed, never invented
    with pytest.raises(ValidationError):
        FinancialFact(
            instrument_id=1, source="sec_edgar", source_ts=UTC0, received_at=UTC0,
            statement="INCOME", metric="revenue", fiscal_year=2026, fiscal_period="Q3",
            period_end=date(2026, 9, 30), unit="USD", published_at=UTC0,
        )  # type: ignore[call-arg]  # knowledge_time is mandatory (point-in-time)  # fmt: skip
