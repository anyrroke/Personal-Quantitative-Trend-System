"""Phase 11 section 11 strategy coordination. Research output and simulated allocations only:
nothing is ordered and no stored portfolio changes."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Path, Query, Request

from pqp.api.deps import Container, Reader, Runner
from pqp.api.envelope import envelope
from pqp.api.errors import ApiError
from pqp.api.routers.portfolio_risk import EditsIn
from pqp.api.schemas import Envelope
from pqp.services.coordination import CoordinationService

router = APIRouter(prefix="/coordination", tags=["coordination"])
Pid = Annotated[str, Path(min_length=1, max_length=40, pattern=r"^[a-z0-9][a-z0-9\-]{0,39}$")]
Symbols = Annotated[str | None, Query(max_length=400, pattern=r"^[A-Za-z0-9.,\-^ ]*$")]


def _svc(c: Any) -> CoordinationService:
    s = c.services.coordination
    if s is None:
        raise ApiError(503, "coordination service not configured")
    assert isinstance(s, CoordinationService)
    return s


@router.get("/overview/{pid}", response_model=Envelope[dict[str, Any] | None])
async def coordination_overview(
    request: Request, c: Container, p: Reader, pid: Pid,
    symbols: Symbols = None, detail: Symbols = None,
    regime: Annotated[str | None, Query(pattern=r"^[A-Z_]{3,20}$")] = None,
    refresh: Annotated[bool, Query()] = False,
) -> dict[str, Any]:  # fmt: skip
    """Signals (CTA, multi-timeframe, options, DCF), consensus, conflicts, risk budget,
    risk-adjusted sizing, plans and traceable suggestions for the portfolio's holdings plus
    `symbols` (default: the CTA pool). `detail` adds options / valuation symbols; `regime`
    simulates a market regime."""
    return envelope(request, await _svc(c).overview(pid, symbols, detail, regime, refresh))


@router.post("/whatif/{pid}", response_model=Envelope[dict[str, Any] | None])
async def coordination_whatif(
    body: EditsIn, request: Request, c: Container, p: Runner, pid: Pid
) -> dict[str, Any]:
    """Strategy-to-portfolio what-if: before / after / difference incl. CTA and
    multi-timeframe alignment and options exposure."""
    return envelope(request, await _svc(c).whatif(pid, body.edits))
