"""Ingestion monitoring (Phase 3D WP3D-6) on the Phase 9 service layer - no second API.

The service only reads a plain JSON snapshot from an `IngestionStatusSource` (implemented by
pqp.market_data.realtime.monitor.IngestionMonitor and wired by the composition root). This
deployment wires no source, so the answer is INSUFFICIENT_DATA + NO_DATA_SOURCE_CONFIGURED -
never a fabricated "healthy" feed. A source driven by fake providers is labelled
FAKE_PROVIDER_TEST_FEED and UNVERIFIED.
"""

from __future__ import annotations

from typing import Any, Protocol

from pqp.services.result import NO_DATA_SOURCE_CONFIGURED, ContractStatus, ServiceResult, Trust
from pqp.services.shapes import JSON

NOT_PERSISTED = "IN_MEMORY_NOT_RECOVERABLE"
STATUS_FOR_OVERALL = {
    "HEALTHY": ContractStatus.OK,
    "DEGRADED": ContractStatus.PARTIAL,
    "UNAVAILABLE": ContractStatus.INSUFFICIENT_DATA,
    "UNKNOWN": ContractStatus.INSUFFICIENT_DATA,
}


class IngestionStatusSource(Protocol):
    synthetic: bool

    def snapshot(self) -> dict[str, Any]: ...


class IngestionMonitoringService:
    def __init__(self, source: IngestionStatusSource | None, clock: Any) -> None:
        self._source, self._clock = source, clock

    def ingestion(self) -> ServiceResult[JSON]:
        now = self._clock()
        if self._source is None:
            value: JSON = {
                "configured": False, "overall": "UNKNOWN", "conditions": ["NO_SOURCE"],
                "providers": [], "durability": NOT_PERSISTED,
                "note": "no market data provider is configured or authorized in this "
                        "deployment; nothing is collected and no status is invented",
            }  # fmt: skip
            return ServiceResult(ContractStatus.INSUFFICIENT_DATA, value, as_of=now,
                                 flags=(NO_DATA_SOURCE_CONFIGURED,))  # fmt: skip
        snap = dict(self._source.snapshot())
        snap["configured"] = True
        providers = snap.get("providers") or []
        status = STATUS_FOR_OVERALL.get(str(snap.get("overall")), ContractStatus.INSUFFICIENT_DATA)
        flags = [f"{p['provider']}:{c}" for p in providers for c in p.get("conditions", [])]
        if not providers:
            status = ContractStatus.INSUFFICIENT_DATA
            flags.insert(0, NO_DATA_SOURCE_CONFIGURED)
        trust = Trust.VERIFIED
        if self._source.synthetic:
            flags.insert(0, "FAKE_PROVIDER_TEST_FEED")
            trust = Trust.UNVERIFIED
        return ServiceResult(status, snap, trust=trust, as_of=now,
                             sources=tuple(sorted(p["provider"] for p in providers)),
                             flags=tuple(flags))  # fmt: skip
