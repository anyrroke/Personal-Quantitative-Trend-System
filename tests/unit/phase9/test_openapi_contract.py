"""OpenAPI contract snapshot: the generated schema must equal the reviewed snapshot (and the
audit evidence copy). Regenerate deliberately with:

    PQP_UPDATE_OPENAPI_SNAPSHOT=1 uv run pytest tests/unit/phase9/test_openapi_contract.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from pqp.api.app import create_app
from tests.unit.phase9.conftest import make_container

ROOT = Path(__file__).resolve().parents[3]
SNAPSHOT = Path(__file__).with_name("openapi_snapshot.json")
EVIDENCE = ROOT / "docs" / "audits" / "phase-9-research-dashboard" / "evidence" / "openapi.json"
CONTRACT_PATHS = {
    ("get", "/health"),
    ("post", "/auth/login"),
    ("post", "/auth/refresh"),
    ("post", "/auth/logout"),
    ("get", "/auth/me"),
    ("get", "/market/overview"),
    ("get", "/watchlists"),
    ("get", "/watchlists/{watchlist_id}"),
    ("get", "/instruments/{instrument_id}"),
    ("get", "/instruments/{instrument_id}/bars"),
    ("get", "/instruments/{instrument_id}/intelligence"),
    ("get", "/instruments/{instrument_id}/valuation"),
    ("post", "/backtests"),
    ("get", "/backtests/{run_id}"),
    ("get", "/portfolio"),
    ("post", "/portfolio/analysis"),
    ("get", "/portfolio/risk"),
    ("post", "/sizing"),
    ("get", "/intelligence/feed"),
    ("post", "/reports"),
    ("get", "/reports"),
    ("get", "/reports/{report_id}"),
    ("post", "/jobs/watchlist-analysis"),
    ("get", "/jobs"),
    ("get", "/jobs/{job_id}"),
}


def schema() -> dict[str, Any]:
    return create_app(make_container()).openapi()


def text(s: dict[str, Any]) -> str:
    return json.dumps(s, indent=2, sort_keys=True) + "\n"


def test_openapi_matches_the_snapshot_and_the_evidence() -> None:
    current = text(schema())
    if os.environ.get("PQP_UPDATE_OPENAPI_SNAPSHOT") == "1":
        SNAPSHOT.write_text(current)
        EVIDENCE.write_text(current)
    assert SNAPSHOT.read_text() == current, "API contract changed: review and regenerate"
    assert EVIDENCE.read_text() == current


def test_every_contract_endpoint_exists() -> None:
    paths = schema()["paths"]
    have = {(m, p.removeprefix("/api/v1")) for p, ops in paths.items() for m in ops}
    assert have >= CONTRACT_PATHS, CONTRACT_PATHS - have


def test_no_parameter_can_enable_unverified_valuation_or_trading() -> None:
    s = schema()
    dumped = json.dumps(s).lower()
    for word in ("allow_unverified", "unverified_valuation", "order", "broker", "trade:"):
        params = [
            p["name"]
            for ops in s["paths"].values()
            for op in ops.values()
            for p in op.get("parameters", [])
        ]
        assert not any(word in p.lower() for p in params), word
    request_models = [k for k in s["components"]["schemas"] if k.endswith("In")]
    for name in request_models:
        props = s["components"]["schemas"][name].get("properties", {})
        assert not any("unverified" in p.lower() for p in props), name
    assert "secret" not in dumped and "database_url" not in dumped
