"""On-demand market data for any US stock / ETF / index (broker-data-v1). Read-only; the handler
validates, calls ONE service method and serialises. Delayed unless the account says otherwise."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Path, Request

from pqp.api.deps import Container, Reader
from pqp.api.envelope import envelope
from pqp.api.schemas import Envelope

router = APIRouter(tags=["market data on demand"])
Symbol = Annotated[
    str, Path(min_length=1, max_length=12, pattern=r"^\^?[A-Za-z][A-Za-z0-9.\-]{0,9}$")
]


@router.get("/market/instrument/{symbol}", response_model=Envelope[dict[str, Any] | None])
async def instrument_data(request: Request, c: Container, p: Reader, symbol: Symbol
                          ) -> dict[str, Any]:  # fmt: skip
    """Quote, 1-year daily and 10-day hourly bars, option expiries: Longbridge -> IBKR -> Yahoo,
    each section naming its source, feed and why skipped sources gave nothing."""
    return envelope(request, await c.services.broker_data.overview(symbol))
