"""ETF factor risk model (factor-risk-etf-v1, docs/project/factor-risk-model-design.md).
Read-only; each handler validates, calls ONE service method and serialises. Research only:
UNVERIFIED, parameters UNVALIDATED, never an order."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Request

from pqp.api.deps import Container, Reader
from pqp.api.envelope import envelope
from pqp.api.schemas import Envelope

router = APIRouter(tags=["factor risk"])


@router.get("/risk/factor-model", response_model=Envelope[dict[str, Any] | None])
async def factor_model(
    request: Request,
    c: Container,
    p: Reader,
    symbols: Annotated[str | None, Query(max_length=400, pattern=r"^[A-Za-z0-9.,\- ]*$")] = None,
    weights: Annotated[str | None, Query(max_length=400, pattern=r"^[0-9.,eE+\- ]*$")] = None,
) -> dict[str, Any]:
    """Factor exposures, risk decomposition and historical stress replay of a long-only
    portfolio (default: the watch list's stocks, equal weight, HYPOTHETICAL_PORTFOLIO)."""
    return envelope(request, await c.services.factor_risk.factor_model(symbols, weights))


@router.get("/risk/fama-french", response_model=Envelope[dict[str, Any] | None])
async def fama_french(
    request: Request,
    c: Container,
    p: Reader,
    symbols: Annotated[str | None, Query(max_length=400, pattern=r"^[A-Za-z0-9.,\- ]*$")] = None,
    weights: Annotated[str | None, Query(max_length=400, pattern=r"^[0-9.,eE+\- ]*$")] = None,
) -> dict[str, Any]:
    """Fama-French five factors + momentum (factor-risk-ff-v1): exposures with t-statistics,
    risk decomposition, stress replay, and a cross-check against the ETF factor model."""
    return envelope(request, await c.services.factor_risk.fama_french(symbols, weights))


@router.get("/risk/pca", response_model=Envelope[dict[str, Any] | None])
async def pca(
    request: Request,
    c: Container,
    p: Reader,
    symbols: Annotated[str | None, Query(max_length=400, pattern=r"^[A-Za-z0-9.,\- ]*$")] = None,
    weights: Annotated[str | None, Query(max_length=400, pattern=r"^[0-9.,eE+\- ]*$")] = None,
) -> dict[str, Any]:
    """Statistical PCA factor model (factor-risk-pca-v1): components, risk decomposition and a
    side-by-side with the ETF and Fama-French models. No stress replay."""
    return envelope(request, await c.services.factor_risk.pca(symbols, weights))
