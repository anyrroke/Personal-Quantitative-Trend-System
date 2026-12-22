"""Research read endpoints. Each handler parses / validates, calls ONE service method and
serialises the result - no business logic here."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Path, Query, Request, Response

from pqp.api.deps import AsOf, Container, Paging, Reader
from pqp.api.envelope import envelope, paged
from pqp.api.schemas import (
    BarOut,
    Envelope,
    Feed,
    Health,
    InstrumentDetail,
    Intelligence,
    MarketOverview,
    PagedEnvelope,
    Valuation,
    WatchlistDetail,
    WatchlistSummary,
)
from pqp.core.enums import Interval

router = APIRouter(tags=["research"])
public = APIRouter(tags=["health"])
InstrumentId = Annotated[int, Path(ge=1, le=2**53)]
WatchlistId = Annotated[str, Path(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]


@public.get("/health", response_model=Envelope[Health])
def health(request: Request, c: Container) -> dict[str, Any]:
    return envelope(request, c.services.health.health())


@public.get("/health/live", response_model=Envelope[dict[str, Any]])
def liveness(request: Request, c: Container) -> dict[str, Any]:
    """The process answers (no dependency is checked)."""
    return envelope(request, c.services.health.liveness())


@public.get("/health/ready", response_model=Envelope[dict[str, Any]])
def readiness(request: Request, response: Response, c: Container) -> dict[str, Any]:
    """Dependencies answer; 503 when not ready or draining (no configuration value shown)."""
    res = c.services.health.readiness(draining=request.app.state.draining.is_set())
    if not (res.value or {}).get("ready"):
        response.status_code = 503
    return envelope(request, res)


@router.get("/system/status", response_model=Envelope[dict[str, Any]])
def system_status(request: Request, c: Container, p: Reader) -> dict[str, Any]:
    """Business availability per component (authenticated)."""
    n = request.app.state.ws_connections.value
    return envelope(request, c.services.health.system_status(n, p.user_id))


@router.get("/monitoring/ingestion", response_model=Envelope[dict[str, Any]])
def ingestion_monitoring(request: Request, c: Container, p: Reader) -> dict[str, Any]:
    """Phase 3D ingestion / provider health (in memory; INSUFFICIENT_DATA without a source)."""
    return envelope(request, c.services.monitoring.ingestion())


@router.get("/market/overview", response_model=Envelope[MarketOverview])
def market_overview(
    request: Request, c: Container, _: Reader, as_of: AsOf = None
) -> dict[str, Any]:
    return envelope(request, c.services.market.overview(as_of))


@router.get("/watchlists", response_model=PagedEnvelope[list[WatchlistSummary]])
def watchlists(request: Request, c: Container, _: Reader, page: Paging) -> dict[str, Any]:
    return paged(request, c.services.watchlists.list(page), page.limit)


@router.get("/watchlists/{watchlist_id}", response_model=PagedEnvelope[WatchlistDetail])
def watchlist(
    request: Request,
    c: Container,
    _: Reader,
    watchlist_id: WatchlistId,
    page: Paging,
    as_of: AsOf = None,
) -> dict[str, Any]:
    return paged(request, c.services.watchlists.detail(watchlist_id, page, as_of), page.limit)


@router.get("/instruments/{instrument_id}", response_model=Envelope[InstrumentDetail])
def instrument(
    request: Request, c: Container, _: Reader, instrument_id: InstrumentId, as_of: AsOf = None
) -> dict[str, Any]:
    return envelope(request, c.services.instruments.detail(instrument_id, as_of))


@router.get("/instruments/{instrument_id}/bars", response_model=PagedEnvelope[list[BarOut]])
def bars(
    request: Request,
    c: Container,
    _: Reader,
    instrument_id: InstrumentId,
    page: Paging,
    interval: Annotated[Interval, Query()] = Interval.D1,
) -> dict[str, Any]:
    return paged(request, c.services.instruments.bars(instrument_id, interval, page), page.limit)


@router.get("/instruments/{instrument_id}/technical", response_model=Envelope[dict[str, Any]])
def technical(
    request: Request,
    c: Container,
    _: Reader,
    instrument_id: InstrumentId,
    timeframe: Annotated[str, Query(pattern=r"^(15m|1h|4h|1d|1w)$")] = "1d",
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    as_of: AsOf = None,
) -> dict[str, Any]:
    """R9-5: MA / BB / RSI / WR / MTM / MA-MTM / MACD / ATR / volume / RS on final bars."""
    return envelope(
        request, c.services.instruments.technical(instrument_id, timeframe, as_of, limit)
    )


@router.get("/instruments/{instrument_id}/intelligence", response_model=Envelope[Intelligence])
def intelligence(
    request: Request, c: Container, _: Reader, instrument_id: InstrumentId, as_of: AsOf = None
) -> dict[str, Any]:
    return envelope(request, c.services.instruments.intelligence(instrument_id, as_of))


@router.get("/instruments/{instrument_id}/valuation", response_model=Envelope[Valuation])
def valuation(
    request: Request, c: Container, _: Reader, instrument_id: InstrumentId, as_of: AsOf = None
) -> dict[str, Any]:
    """Phase 6 valuation: meta.trust is ALWAYS UNVERIFIED; disabled_downstream is always
    true. There is no parameter that enables valuation in decisions."""
    return envelope(request, c.services.valuation.valuation(instrument_id, as_of))


@router.get("/intelligence/feed", response_model=PagedEnvelope[Feed])
def feed(
    request: Request, c: Container, _: Reader, page: Paging, as_of: AsOf = None
) -> dict[str, Any]:
    return paged(request, c.services.feed.feed(page, as_of), page.limit)
