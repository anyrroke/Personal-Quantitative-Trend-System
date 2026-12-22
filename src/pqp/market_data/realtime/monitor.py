"""Monitoring snapshot for ingestion (Phase 3D WP3D-6, NON-PERSISTENT).

Combines the orchestrator (task runs, fetch records, retry history), the health book, the
watchdog and - when given - the existing JobScheduler and IngestionEngine into ONE plain JSON
document. Reading it performs no network call and changes no state. It is served by the
Phase 9 service layer (pqp.services.monitoring) - there is no second web API.

`synthetic=True` marks a deployment driven by fake providers (tests / demos): the service
layer then labels the result FAKE_PROVIDER_TEST_FEED, never as real market data.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from pqp.market_data.brokers import crosscheck
from pqp.market_data.realtime.engine import IngestionEngine
from pqp.market_data.realtime.health import ProviderHealthBook, Watchdog
from pqp.market_data.realtime.scheduler import JobScheduler
from pqp.market_data.realtime.tasks import (
    DURABILITY,
    IngestionOrchestrator,
    TaskRun,
    failures_since,
)


class IngestionMonitor:
    def __init__(self, orchestrator: IngestionOrchestrator, health: ProviderHealthBook,
                 watchdog: Watchdog | None = None, *, scheduler: JobScheduler | None = None,
                 engine: IngestionEngine | None = None, synthetic: bool = False,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self.orchestrator, self.health, self.watchdog = orchestrator, health, watchdog
        self.scheduler, self.engine, self.synthetic = scheduler, engine, synthetic
        self.clock = clock or (lambda: datetime.now(UTC))

    def providers(self) -> list[str]:
        return sorted(set(self.orchestrator.sources)
                      | (set(self.engine.runners) if self.engine else set()))  # fmt: skip

    def snapshot(self) -> dict[str, Any]:
        now = self.clock()
        health = self.health.report(self.providers(), now)
        last_run: dict[str, TaskRun] = {}
        for run in self.orchestrator.runs:
            last_run[run.task.provider] = run
        rows = []
        for p in health["providers"]:
            m = p["metrics"]
            latest = last_run.get(p["provider"])
            rows.append({
                "provider": p["provider"], "status": p["status"],
                "conditions": p["conditions"], "reasons": p["reasons"],
                "feed_type": m["feed_type"], "last_success": m["last_success"],
                "last_event_time": m["last_event_time"],
                "data_latency_s": m["data_latency_last_s"],
                "consecutive_failures": m["consecutive_failures"],
                "last_error": m["last_error"],
                "task_state": latest.state.value if latest is not None else None,
                "data_quality": m["data_quality"], "completeness": m["completeness"],
                "metrics": m,
            })  # fmt: skip
        records = list(self.orchestrator.records)
        quality = Counter(r.data_quality.value for r in records if r.data_quality is not None)
        findings = list(self.engine.crosscheck_findings) if self.engine else []
        return {
            "generated_at": now.isoformat(),
            "durability": DURABILITY,
            "synthetic": self.synthetic,
            "overall": health["overall"],
            "conditions": health["conditions"],
            "providers": rows,
            "ingestion": self.orchestrator.status(),
            "workers": self.watchdog.status() if self.watchdog else {"workers": {}},
            "scheduler": self._scheduler(),
            "freshness": {
                r["provider"]: {
                    "last_event_time": r["last_event_time"],
                    "data_latency_s": r["data_latency_s"],
                }
                for r in rows
            },
            "data_quality": dict(quality),
            "crosscheck": {
                "rule": crosscheck.RULE_VERSION,
                "summary": crosscheck.summarize(findings),
                "recent": [_finding(f) for f in findings[-20:]],
            },
            "recent_failures": [
                {
                    "provider": r.provider_id,
                    "instrument_id": r.instrument_id,
                    "error_code": r.error_code,
                    "attempt": r.attempt,
                    "at": r.completed_at.isoformat(),
                }
                for r in failures_since(records, now - timedelta(hours=24))[-50:]
            ],
            "retry_history": self.orchestrator.status()["retry_history"],
            "engine": self.engine.health_report() if self.engine else None,
        }

    def _scheduler(self) -> dict[str, Any]:
        if self.scheduler is None:
            return {"configured": False}
        return {
            "configured": True, "running": self.scheduler.running,
            "max_concurrency": self.scheduler.max_concurrency,
            "active_runs": self.scheduler.active_runs(),
            "jobs": {n: {"provider": j.provider, "interval_s": j.interval_s,
                         "paused": j.paused, "runs": j.runs, "failures": j.failures,
                         "timeouts": j.timeouts, "overruns": j.overruns,
                         "last_error": j.last_error}
                     for n, j in sorted(self.scheduler.jobs.items())},
        }  # fmt: skip


def _finding(f: crosscheck.Finding) -> dict[str, Any]:
    return {"pair": list(f.pair), "instrument_id": f.instrument_id, "at": f.at.isoformat(),
            "field": f.field, "value_a": str(f.value_a), "value_b": str(f.value_b),
            "agreement": f.agreement.value, "reason": f.reason.value}  # fmt: skip


__all__ = ["IngestionMonitor"]
