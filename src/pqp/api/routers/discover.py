"""Stock search and research hints (hint-v1, docs/project/buy-sell-hint-and-symbol-search-
design.md). Read-only; each handler validates, calls ONE service method and serialises.

A hint is a research aid for a human decision: never an instruction, never executed, always
UNVERIFIED_SIGNAL until validated on history."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Path, Query, Request

from pqp.api.deps import Container, Reader
from pqp.api.envelope import envelope
from pqp.api.schemas import Envelope

router = APIRouter(tags=["search and hints"])
# a seed instrument id ("7") or an ad-hoc stock ("adhoc:AAPL", "adhoc:BRK.B")
InstrumentRef = Annotated[
    str, Path(min_length=1, max_length=24, pattern=r"^(\d{1,9}|adhoc:[A-Za-z][A-Za-z0-9.\-]{0,9})$")
]


@router.get("/search/instruments", response_model=Envelope[dict[str, Any]])
async def search_instruments(
    request: Request,
    c: Container,
    p: Reader,
    q: Annotated[str, Query(min_length=1, max_length=64)],
    limit: Annotated[int, Query(ge=1, le=20)] = 20,
) -> dict[str, Any]:
    """Any US-listed stock by ticker or company name (SEC ticker map + seed watch list)."""
    return envelope(request, await c.services.hints.search(q, limit))


@router.get("/hints/{ref}", response_model=Envelope[dict[str, Any] | None])
async def research_hint(request: Request, c: Container, p: Reader, ref: InstrumentRef
                        ) -> dict[str, Any]:  # fmt: skip
    """BUY / SELL research hint (UNVERIFIED_SIGNAL, not investment advice)."""
    return envelope(request, await c.services.hints.hint(ref))
