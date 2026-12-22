"""WP3D-6: the ingestion monitoring endpoint extends the Phase 9 API (no second API); without
a configured source it answers INSUFFICIENT_DATA and never shows a provider as healthy."""

from __future__ import annotations

from tests.phase10.test_health_security_logging import API, _client
from tests.unit.phase9.conftest import login


def test_ingestion_monitoring_requires_login_and_reports_no_source() -> None:
    c = _client()
    assert c.get(f"{API}/monitoring/ingestion").status_code == 401
    login(c)
    body = c.get(f"{API}/monitoring/ingestion").json()
    assert body["meta"]["status"] == "INSUFFICIENT_DATA"
    assert body["meta"]["flags"] == ["NO_DATA_SOURCE_CONFIGURED"]
    assert body["data"]["providers"] == [] and body["data"]["overall"] == "UNKNOWN"
    assert body["data"]["durability"] == "IN_MEMORY_NOT_RECOVERABLE"


def test_monitoring_is_read_only() -> None:
    c = _client()
    login(c)
    assert c.post(f"{API}/monitoring/ingestion").status_code in (403, 405)
