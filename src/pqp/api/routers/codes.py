"""Search by code (stocks, ETFs, indices, futures, single option contracts, crypto pairs) and
the quote page of a derivative / index code. Read-only; each handler validates, calls ONE
service method and serialises. Vendor data unofficial and delayed; research only."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Request

from pqp.api.deps import Container, Reader
from pqp.api.envelope import envelope
from pqp.api.schemas import Envelope

router = APIRouter(tags=["search by code"])


@router.get("/search/codes", response_model=Envelope[dict[str, Any] | None])
async def search_codes(
    request: Request,
    c: Container,
    p: Reader,
    q: Annotated[str, Query(min_length=1, max_length=40)],
) -> dict[str, Any]:
    """Resolve a code: `NVDA261231C00150000` / `NVDA 2026-12-31 150 C` (option), `^VIX` or
    `VIX` (index), `ES=F` / `ES` / `ESH27` (future), `BTC-USD`, or any ticker (`VOO`)."""
    return envelope(request, await c.services.codes.lookup(q))


@router.get("/instrument-quote", response_model=Envelope[dict[str, Any] | None])
async def instrument_quote(
    request: Request,
    c: Container,
    p: Reader,
    ref: Annotated[
        str,
        Query(
            min_length=7,
            max_length=40,
            pattern=r"^(option|future|index|crypto):[A-Za-z0-9^=.\-]{1,24}$",
        ),
    ],
) -> dict[str, Any]:
    """Quote + 1-year history; for an option contract also the edge-v1 checks on it."""
    return envelope(request, await c.services.codes.quote(ref))
