"""Real SEC EDGAR / FRED calls (read-only). Run only with `pytest --live` AND configured
SEC_USER_AGENT / FRED_API_KEY; otherwise skipped (never reported as passed)."""

import asyncio

import pytest

from pqp.core.config import get_settings
from pqp.core.enums import ProviderState
from pqp.market_data.providers.fred import FredProvider
from pqp.market_data.providers.sec_edgar import SecEdgarProvider
from tests.contracts.provider_contract import assert_health_contract

pytestmark = pytest.mark.live


def test_sec_edgar_verify_live() -> None:
    settings = get_settings()
    if not settings.sec_user_agent:
        pytest.skip("SEC_USER_AGENT is not configured")
    p = SecEdgarProvider(settings)
    health = asyncio.run(p.verify())
    assert_health_contract(p, health)
    assert health.state is ProviderState.OK, health.message


def test_fred_verify_live() -> None:
    settings = get_settings()
    if settings.fred_api_key is None or not settings.fred_api_key.get_secret_value():
        pytest.skip("FRED_API_KEY is not configured")
    p = FredProvider(settings)
    health = asyncio.run(p.verify())
    assert_health_contract(p, health)
    assert health.state is ProviderState.OK, health.message
