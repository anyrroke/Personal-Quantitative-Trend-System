"""R9-1 / R9-10 official data collector: per-provider status, stale rows kept and flagged,
circuit breaker, BLOCKED_CREDENTIALS without sending, and hub / API wiring (TEST DATA only)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pqp.core.config import Settings
from pqp.market_data.providers.errors import RateLimitedError
from pqp.runtime.data_sources import build_live_hub
from pqp.runtime.official_data import BREAKER_FAILURES, OfficialDataCollector


@dataclass(frozen=True)
class Row:
    record_date: date
    value: str


class FakeTreasury:
    def __init__(self) -> None:
        self.fail = False
        self.calls = 0

    async def debt_to_penny(self, since: date) -> list[Row]:
        self.calls += 1
        if self.fail:
            raise RateLimitedError("treasury_fiscal", "HTTP 429")
        return [Row(date(2026, 12, 17), "38000000000000.12")]

    async def avg_interest_rates(self, since: date) -> list[Row]:
        return []


class Clock:
    def __init__(self) -> None:
        self.t = datetime(2026, 12, 19, 12, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.t


def settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[arg-type]


def test_status_stale_rows_and_circuit_breaker() -> None:
    fake, clock = FakeTreasury(), Clock()
    c = OfficialDataCollector(["treasury_fiscal", "not_official"], settings(), clock=clock,
                              factory=lambda n: fake)  # fmt: skip
    assert c.names == ["treasury_fiscal"]
    asyncio.run(c.collect())
    st = c.statuses()["treasury_fiscal"]
    assert st["status"] == "LIVE_VERIFIED" and st["rows"] == 1 and not st["stale"]
    assert c.snapshot()["data"]["treasury_fiscal"][0] == {
        "record_date": "2026-12-17",
        "value": "38000000000000.12",
    }
    fake.fail = True
    for _ in range(BREAKER_FAILURES):
        clock.t += timedelta(minutes=1)
        asyncio.run(c.collect())
    st = c.statuses()["treasury_fiscal"]
    assert st["status"] == "RATE_LIMITED" and st["stale"] and st["rows"] == 1  # previous rows kept
    assert st["paused_until"] is not None
    calls = fake.calls
    asyncio.run(c.collect())
    assert c.statuses()["treasury_fiscal"]["status"] == "CIRCUIT_OPEN" and fake.calls == calls
    clock.t += timedelta(minutes=31)
    fake.fail = False
    asyncio.run(c.collect())
    assert c.statuses()["treasury_fiscal"]["status"] == "LIVE_VERIFIED"


def test_keyed_provider_without_key_sends_nothing() -> None:
    built: list[str] = []

    def factory(n: str) -> Any:
        built.append(n)
        raise AssertionError("must not be built")

    c = OfficialDataCollector(["tiingo"], settings(tiingo_api_key=None), factory=factory)
    asyncio.run(c.collect())
    assert c.statuses()["tiingo"]["status"] == "BLOCKED_CREDENTIALS" and built == []


def test_hub_wiring_and_supported_names() -> None:
    hub = build_live_hub(settings(), env={"PQP_DATA_SOURCES": "treasury_fiscal,ecb,tiingo"})
    assert hub is not None and hub.configured and hub.official is not None
    assert hub.official.names == ["treasury_fiscal", "ecb"]  # tiingo: no key -> not built
    src = hub.sources()["sources"]
    assert src["tiingo"]["status"] == "BLOCKED_CREDENTIALS"
    assert src["ecb"]["collection"] == "NOT_RUN"  # nothing collected yet: never "OK"
    snap = hub.official_data()
    assert snap is not None and snap["data"]["ecb"] == []


def test_session_ttls_are_read_from_the_environment(monkeypatch: Any) -> None:
    """R9 gap: PQP_API_ACCESS_TTL_SECONDS / PQP_API_REFRESH_TTL_SECONDS were silently ignored."""
    import pytest
    from pydantic import ValidationError

    from pqp.api.config import load_api_config

    monkeypatch.setenv("PQP_API_ACCESS_TTL_SECONDS", "60")
    monkeypatch.setenv("PQP_API_REFRESH_TTL_SECONDS", "3600")
    cfg = load_api_config()
    assert (cfg.access_ttl_seconds, cfg.refresh_ttl_seconds) == (60, 3600)
    monkeypatch.setenv("PQP_API_ACCESS_TTL_SECONDS", "5")  # below the bound -> refused
    with pytest.raises(ValidationError):
        load_api_config()
