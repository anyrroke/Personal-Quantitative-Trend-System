"""Reports (WP9-6): research / valuation / risk / back-test JSON snapshots with a SHA-256
fingerprint of their canonical JSON, stored append-only through a ReportRepository. A report
records the result as it was (including INSUFFICIENT_DATA) - it never upgrades a status."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

from pqp.services.backtests import BacktestService
from pqp.services.errors import InvalidRequestError, NotFoundError
from pqp.services.paging import PageRequest, paginate
from pqp.services.portfolio import PortfolioService
from pqp.services.repositories import ReportRecord, ReportRepository
from pqp.services.research import InstrumentService, WatchlistService
from pqp.services.result import (
    ContractStatus,
    ServiceResult,
    Trust,
    unique,
    worst_of,
    worst_trust,
)
from pqp.services.shapes import JSON, iso, plain
from pqp.services.status_map import VALUATION_IN_DECISIONS, VALUATION_TRUST
from pqp.services.valuation import ValuationService

Clock = Callable[[], datetime]
KINDS = ("research", "valuation", "risk", "backtest")
REPORT_VERSION = "phase9-report-v1"


def canonical_json(content: object) -> str:
    """Sorted keys, no NaN / Infinity (raises ValueError instead of writing them)."""
    return json.dumps(content, sort_keys=True, allow_nan=False, separators=(",", ":"))


def fingerprint(content: object) -> str:
    return hashlib.sha256(canonical_json(content).encode()).hexdigest()


def _meta(r: ServiceResult[Any]) -> JSON:
    return {
        "status": r.status.value,
        "trust": r.trust.value,
        "calibration": r.calibration,
        "as_of": iso(r.as_of),
        "known_at": iso(r.known_at),
        "sources": list(r.sources),
        "flags": list(r.flags),
        "errors": list(r.errors),
    }


def _summary(r: ReportRecord) -> JSON:
    return {
        "id": r.id,
        "kind": r.kind,
        "subject": r.subject,
        "created_at": iso(r.created_at),
        "status": r.status,
        "trust": r.trust,
        "fingerprint": r.fingerprint,
    }


def _instrument_id(subject: str) -> int:
    if not (subject.isascii() and subject.isdecimal()):
        raise InvalidRequestError("subject must be an instrument id (or watchlist:<id>)")
    return int(subject)


class ReportService:
    def __init__(
        self,
        repo: ReportRepository,
        instruments: InstrumentService,
        watchlists: WatchlistService,
        valuation: ValuationService,
        portfolio: PortfolioService,
        backtests: BacktestService,
        clock: Clock,
    ) -> None:
        self._repo, self._instruments, self._watchlists = repo, instruments, watchlists
        self._valuation, self._portfolio, self._backtests = valuation, portfolio, backtests
        self._clock = clock

    def _parts(
        self, kind: str, subject: str, as_of: datetime, owner_id: str
    ) -> list[tuple[str, ServiceResult[Any]]]:
        if kind == "research":
            if subject.startswith("watchlist:"):
                wid = subject.split(":", 1)[1]
                return [("watchlist", self._watchlists.detail(wid, PageRequest(200), as_of))]
            iid = _instrument_id(subject)
            return [
                ("instrument", self._instruments.detail(iid, as_of)),
                ("intelligence", self._instruments.intelligence(iid, as_of)),
            ]
        if kind == "valuation":
            return [("valuation", self._valuation.valuation(_instrument_id(subject), as_of))]
        if kind == "risk":
            return [("portfolio_risk", self._portfolio.risk(as_of))]
        if kind == "backtest":
            return [("backtest", self._backtests.get(subject, owner_id))]
        raise InvalidRequestError(f"kind must be one of {', '.join(KINDS)}")

    def create(self, kind: str, subject: str, owner_id: str) -> ServiceResult[JSON]:
        now = self._clock()
        parts = self._parts(kind, subject, now, owner_id)
        status = worst_of(*(r.status for _, r in parts))
        trust = worst_trust(*(r.trust for _, r in parts))
        flags = unique(f for _, r in parts for f in r.flags)
        if kind == "valuation":  # Phase 6: always UNVERIFIED and disabled in decisions
            trust = VALUATION_TRUST
            flags = unique([*flags, f"VALUATION_IN_DECISIONS_{VALUATION_IN_DECISIONS}"])
        content: JSON = {
            "report_version": REPORT_VERSION,
            "kind": kind,
            "subject": subject,
            "generated_at": iso(now),
            "sections": {name: {"meta": _meta(r), "data": plain(r.value)} for name, r in parts},
        }
        rec = ReportRecord(
            uuid.uuid4().hex,
            kind,
            subject,
            now,
            status.value,
            fingerprint(content),
            content,
            trust.value,
            flags,
            owner_id,
        )
        self._repo.add(rec)
        return self._result(rec, _summary(rec))

    def _result(self, rec: ReportRecord, value: JSON) -> ServiceResult[JSON]:
        """The envelope never looks better than the report it carries."""
        return ServiceResult(
            ContractStatus(rec.status),
            value,
            Trust(rec.trust),
            self._clock(),
            rec.created_at,
            ("report-store",),
            (self._repo.kind, *rec.flags),
        )

    def list(self, page: PageRequest, owner_id: str) -> ServiceResult[list[JSON]]:
        rows, info = paginate(list(self._repo.list(owner_id)), page)
        status = worst_of(*(ContractStatus(r.status) for r in rows)) if rows else ContractStatus.OK
        return ServiceResult(
            status,
            [_summary(r) for r in rows],
            worst_trust(*(Trust(r.trust) for r in rows)),
            as_of=self._clock(),
            sources=("report-store",),
            flags=(self._repo.kind,),
            page=info,
        )

    def get(self, report_id: str, owner_id: str) -> ServiceResult[JSON]:
        rec = self._repo.get(report_id, owner_id)
        if rec is None:  # unknown OR another owner's report: indistinguishable
            raise NotFoundError("report", report_id)
        return self._result(rec, {**_summary(rec), "content": dict(rec.content)})
