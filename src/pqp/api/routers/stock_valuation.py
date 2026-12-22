"""Valuation of any US stock from its SEC filings (dcf-input-v1 + Phase 6 engine). Read-only and
UNVERIFIED; the handler validates, calls ONE service method and serialises."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Path, Request

from pqp.api.deps import Container, Reader
from pqp.api.envelope import envelope
from pqp.api.schemas import Envelope

router = APIRouter(tags=["valuation on demand"])
Symbol = Annotated[str, Path(min_length=1, max_length=10, pattern=r"^[A-Za-z][A-Za-z0-9.\-]{0,9}$")]


@router.get("/valuation/{symbol}", response_model=Envelope[dict[str, Any] | None])
async def stock_valuation(request: Request, c: Container, p: Reader, symbol: Symbol
                          ) -> dict[str, Any]:  # fmt: skip
    """Bear / Base / Bull DCF, margin of safety and the inputs behind them (SEC EDGAR filings,
    daily closes, FRED DGS10, beta) with each assumption's formula; never filled in."""
    return envelope(request, await c.services.valuation.symbol_valuation(symbol))
