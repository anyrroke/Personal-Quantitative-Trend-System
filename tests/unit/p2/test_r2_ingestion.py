"""P2 R2: PitIngestionService, ProviderRegistry wiring, CLI and architecture.

SYNTHETIC mock HTTP only; fake credentials; in-memory store; no database, no network.
"""

import ast
import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from pqp.core.errors import ConfigurationError, MissingCredentialsError
from pqp.market_data.ingestion.pit_service import PitIngestionService, UnitKind, UnitStatus
from pqp.market_data.ingestion.wiring import create_fred_source, create_sec_source
from pqp.market_data.pit.store import PointInTimeStore
from pqp.market_data.providers.base import MacroVintageSource, XbrlFactsSource
from pqp.market_data.providers.config import ProvidersConfig, load_providers_config
from pqp.market_data.providers.registry import ProviderRegistry
from pqp.market_data.resilience import RateLimiterRegistry
from tests.fakes.sec_fred import CIK_A, CIK_B, Router
from tests.unit.p2.helpers import RETRIEVED, fred, run, sec, settings
from tests.unit.p2.test_end_to_end import load_all

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "config" / "providers.yaml"
ADAPTERS = {"sec_edgar": "pqp.market_data.providers.sec_edgar:SecEdgarProvider",
            "fred": "pqp.market_data.providers.fred:FredProvider"}  # fmt: skip


async def no_wait(_: float) -> None:
    await asyncio.sleep(0)


def enabled_config(**retry: Any) -> ProvidersConfig:
    """The real providers.yaml with SEC / FRED enabled IN MEMORY ONLY (the file is untouched)."""
    cfg = load_providers_config(CONFIG)
    providers = dict(cfg.providers)
    for code, adapter in ADAPTERS.items():
        update: dict[str, Any] = {"enabled": True, "adapter": adapter}
        if retry:
            update["retry"] = providers[code].retry.model_copy(update=retry)
        providers[code] = providers[code].model_copy(update=update)
    return ProvidersConfig(providers=providers)


def service_with(router: Router, **kw: Any) -> tuple[PitIngestionService, PointInTimeStore]:
    s, _ = sec(router)
    f, _ = fred(router)
    store = PointInTimeStore()
    return PitIngestionService(store, sec=s, fred=f, clock=lambda: RETRIEVED, **kw), store


# ---- R2-01 / R2-02 ---------------------------------------------------------------------------


def test_service_matches_the_manual_chain() -> None:
    manual = PointInTimeStore()
    load_all(manual)
    svc, store = service_with(Router())
    company = run(svc.ingest_company(CIK_A))
    series = run(svc.ingest_series("ZZGDP"))
    assert company.status is UnitStatus.COMPLETE and series.status is UnitStatus.COMPLETE
    assert company.kind is UnitKind.SEC_COMPANY and company.unit == CIK_A
    assert store.fingerprint() == manual.fingerprint() and len(store) == len(manual)
    assert company.quality is not None and company.quality.counts["stored"] > 0
    assert series.stats is not None and series.stats.added == 4
    assert company.to_dict()["status"] == "COMPLETE"


def test_reingestion_is_idempotent() -> None:
    svc, store = service_with(Router())
    first = run(svc.ingest_company(CIK_A))
    size, fp = len(store), store.fingerprint()
    again = run(svc.ingest_company(CIK_A))
    assert first.stats is not None and again.stats is not None
    assert again.stats.added == 0 and again.stats.duplicates > 0 and again.stats.conflicts == 0
    assert len(store) == size and store.fingerprint() == fp


# ---- R2-09 / R2-10 atomic units ----------------------------------------------------------------


def test_a_failed_page_writes_nothing_and_other_units_complete() -> None:
    def page_fails(req: httpx.Request) -> httpx.Response | None:
        return httpx.Response(500) if req.url.path.endswith("-submissions-001.json") else None

    svc, store = service_with(Router(override=page_fails))
    batch = run(svc.ingest_companies([CIK_A, CIK_B]))
    by_unit = {r.unit: r for r in batch.reports}
    assert by_unit[CIK_A].status is UnitStatus.FAILED and by_unit[CIK_A].stats is None
    assert "HTTP 500" in (by_unit[CIK_A].error or "") and by_unit[CIK_A].retryable is True
    assert by_unit[CIK_B].status is UnitStatus.COMPLETE
    assert not batch.complete and batch.summary() == {"units": 2, "complete": 1, "failed": 1}
    written = store.keys()
    assert {k[1] for k in written} == {CIK_B}  # nothing of company A was written


def test_facts_failure_after_submissions_succeeded_writes_nothing() -> None:
    def facts_fail(req: httpx.Request) -> httpx.Response | None:
        return httpx.Response(403) if "companyfacts" in req.url.path else None

    svc, store = service_with(Router(override=facts_fail))
    report = run(svc.ingest_company(CIK_A))
    assert report.status is UnitStatus.FAILED and report.error_type == "PermissionDeniedError"
    assert report.retryable is False and len(store) == 0


def test_network_failure_exhausting_retries_is_failed_not_complete() -> None:
    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unreachable")

    registry = ProviderRegistry(enabled_config(max_attempts=3, jitter=False), settings())
    router = Router(override=down)
    src = create_fred_source(registry, RateLimiterRegistry(sleep=no_wait),
                             transport=httpx.MockTransport(router), sleep=no_wait)  # fmt: skip
    store = PointInTimeStore()
    report = run(PitIngestionService(store, fred=src).ingest_series("ZZGDP"))
    assert report.status is UnitStatus.FAILED and report.retryable is True
    assert "ConnectError" in (report.error or "") and len(router.requests) == 3
    assert len(store) == 0


def test_bad_series_is_failed_without_retry() -> None:
    svc, store = service_with(Router())
    report = run(svc.ingest_series("ZZNOPE"))  # mock answers HTTP 400
    assert report.status is UnitStatus.FAILED and report.retryable is False and len(store) == 0


def test_missing_credentials_fail_the_unit_and_send_nothing() -> None:
    router = Router()
    s, _ = sec(router, agent=None)
    report = run(PitIngestionService(PointInTimeStore(), sec=s).ingest_company(CIK_A))
    assert report.status is UnitStatus.FAILED and "SEC_USER_AGENT" in (report.error or "")
    assert router.requests == []


# ---- registry wiring: R2-04 / R2-05 / R2-11 / R2-12 ---------------------------------------------


def test_production_wiring_retries_through_the_shared_limiter() -> None:
    calls = {"n": 0}

    def flaky(req: httpx.Request) -> httpx.Response | None:
        if req.url.path == f"/submissions/CIK{CIK_A}.json":
            calls["n"] += 1
            if calls["n"] <= 2:
                return httpx.Response(503)
        return None

    registry = ProviderRegistry(enabled_config(jitter=False), settings())
    limiters = RateLimiterRegistry(sleep=no_wait)
    router = Router(override=flaky)
    src = create_sec_source(registry, limiters, transport=httpx.MockTransport(router),
                            sleep=no_wait, clock=lambda: RETRIEVED)  # fmt: skip
    other = create_sec_source(registry, limiters, transport=httpx.MockTransport(router))
    assert isinstance(src, XbrlFactsSource)
    shared = limiters.get("sec_edgar", ())
    assert shared is not None
    assert src._client()._limiter is other._client()._limiter is shared  # type: ignore[attr-defined]
    report = run(PitIngestionService(PointInTimeStore(), sec=src).ingest_company(CIK_A))
    assert report.status is UnitStatus.COMPLETE
    assert len(router.requests) == 5  # 2 x 503 + submissions + page + companyfacts


@pytest.mark.parametrize("code", ["sec_edgar", "fred"])
def test_disabled_provider_is_refused_before_any_adapter_exists(code: str) -> None:
    registry = ProviderRegistry(load_providers_config(CONFIG), settings())  # the real file
    make = create_sec_source if code == "sec_edgar" else create_fred_source
    with pytest.raises(ConfigurationError, match="disabled"):
        make(registry, RateLimiterRegistry(), transport=httpx.MockTransport(Router()))
    assert code not in registry._classes


def test_missing_credentials_are_refused_by_the_registry() -> None:
    registry = ProviderRegistry(enabled_config(), settings(agent=None, key=None))
    router = Router()
    with pytest.raises(MissingCredentialsError, match="SEC_USER_AGENT"):
        create_sec_source(registry, RateLimiterRegistry(), transport=httpx.MockTransport(router))
    with pytest.raises(MissingCredentialsError, match="FRED_API_KEY"):
        create_fred_source(registry, RateLimiterRegistry(), transport=httpx.MockTransport(router))
    assert router.requests == []


def test_fred_source_from_registry_is_the_contract() -> None:
    registry = ProviderRegistry(enabled_config(), settings())
    src = create_fred_source(registry, RateLimiterRegistry(),
                             transport=httpx.MockTransport(Router()))  # fmt: skip
    assert isinstance(src, MacroVintageSource)
    report = run(PitIngestionService(PointInTimeStore(), fred=src).ingest_series("ZZPAY"))
    assert report.status is UnitStatus.COMPLETE and report.stats is not None
    assert report.stats.added == 1


def test_yfinance_creation_is_unchanged() -> None:
    registry = ProviderRegistry(load_providers_config(CONFIG), settings())
    provider = registry.create("yfinance")
    assert provider.code == "yfinance"


# ---- concurrency ------------------------------------------------------------------------------


def test_concurrent_batch_is_order_independent() -> None:
    svc, store = service_with(Router(), concurrency=3)
    batch = run(svc.ingest_companies([CIK_A, CIK_B, CIK_A]))
    serial, serial_store = service_with(Router(), concurrency=1)
    run(serial.ingest_companies([CIK_B, CIK_A]))
    assert batch.complete and store.fingerprint() == serial_store.fingerprint()


def test_concurrency_must_be_positive() -> None:
    with pytest.raises(ValueError):
        PitIngestionService(PointInTimeStore(), concurrency=0)


# ---- R2-13 architecture ---------------------------------------------------------------------


def imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def test_service_imports_contracts_only() -> None:
    src = ROOT / "src/pqp/market_data/ingestion"
    service = imports(src / "pit_service.py")
    forbidden = ("httpx", "pqp.market_data.http_client", "pqp.market_data.resilience",
                 "pqp.market_data.providers.registry", "pqp.market_data.providers.sec_edgar",
                 "pqp.market_data.providers.fred", "pqp.market_data.providers.yahoo",
                 "sqlalchemy", "pqp.storage")  # fmt: skip
    assert not {m for m in service if m.startswith(forbidden)}, service
    wiring = imports(src / "wiring.py")
    assert not {m for m in wiring if m.startswith(forbidden[:2] + forbidden[4:])}, wiring
    code = (src / "pit_service.py").read_text()
    for marker in (".acquire(", "sleep(", "call_with_retry", "RetryPolicy", "RateLimiter"):
        assert marker not in code, marker  # no limiting / retry logic in the service


# ---- R2-14 CLI --------------------------------------------------------------------------------


@pytest.mark.usefixtures("clean_env")
@pytest.mark.parametrize(("cmd", "unit"), [("ingest-sec", "320193"), ("ingest-fred", "GDP")])
def test_cli_refuses_disabled_providers_without_any_request(
    cmd: str, unit: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pqp.cli.main import app

    def no_network(*_: Any, **__: Any) -> Any:
        raise AssertionError("a request was attempted")

    monkeypatch.setattr("pqp.market_data.http_client.JsonHttpClient.get_json", no_network)
    result = CliRunner().invoke(app, ["pit", cmd, unit, "--config", str(CONFIG)],
                                terminal_width=200)  # fmt: skip
    assert result.exit_code == 1 and "disabled" in result.stdout


@pytest.mark.usefixtures("clean_env")
def test_cli_runs_the_service_and_reports(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import pqp.cli.pit_cli as cli
    from pqp.cli.main import app

    registry = ProviderRegistry(enabled_config(jitter=False), settings())
    monkeypatch.setattr(cli, "_registry", lambda _: registry)
    real = cli.create_sec_source
    monkeypatch.setattr(
        cli,
        "create_sec_source",
        lambda reg, lim: real(
            reg, lim, transport=httpx.MockTransport(Router()), clock=lambda: RETRIEVED
        ),
    )
    out = tmp_path / "report.json"
    ok = CliRunner().invoke(app, ["pit", "ingest-sec", CIK_A, "--report", str(out)],
                            terminal_width=200)  # fmt: skip
    assert ok.exit_code == 0 and "COMPLETE" in ok.stdout and '"complete": 1' in out.read_text()
    bad = CliRunner().invoke(app, ["pit", "ingest-sec", "0000000001"], terminal_width=200)
    assert bad.exit_code == 2 and "FAILED" in bad.stdout  # unknown CIK -> HTTP 404, not retried
