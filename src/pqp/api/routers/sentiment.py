"""Market sentiment: VIX and the self-built fear & greed index (fear-greed-v1,
docs/project/market-sentiment-design.md). Read-only; one service call. Research only:
UNVERIFIED, parameters UNVALIDATED, never an order."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from pqp.api.deps import Container, Reader
from pqp.api.envelope import envelope
from pqp.api.schemas import Envelope

router = APIRouter(tags=["market sentiment"])


@router.get("/market/sentiment", response_model=Envelope[dict[str, Any] | None])
async def market_sentiment(request: Request, c: Container, p: Reader) -> dict[str, Any]:
    """Latest VIX (delayed quote, official Cboe closes, term structure) and the fear & greed
    index with its components and 60-day history."""
    return envelope(request, await c.services.sentiment.sentiment())
