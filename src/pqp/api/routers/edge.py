"""One-page stock view (options edge + FINRA short data + first-hand news; design:
docs/project/options-edge-and-one-page-research-design.md). Read-only; the handler validates,
calls ONE service method and serialises. Research only: UNVERIFIED_SIGNAL, NO_ADVICE."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Path, Query, Request

from pqp.api.deps import Container, Reader
from pqp.api.envelope import envelope
from pqp.api.schemas import Envelope

router = APIRouter(tags=["stock page"])
TICKER_PATTERN = r"^\^?[A-Za-z][A-Za-z0-9.\-]{0,9}$"  # ^SPX: index options
Ticker = Annotated[str, Path(min_length=1, max_length=16, pattern=TICKER_PATTERN)]


@router.get("/stock-page/{symbol}", response_model=Envelope[dict[str, Any] | None])
async def stock_page(
    request: Request,
    c: Container,
    p: Reader,
    symbol: Ticker,
    refresh: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    """Rich implied volatility, sell-put win rate, deep OTM calls, FINRA short volume / short
    interest and SEC + PR Newswire news for any US ticker (cached 10 minutes)."""
    return envelope(request, await c.services.edge.page(symbol, refresh))


ContractCode = Annotated[str, Path(min_length=10, max_length=32, pattern=r"^[A-Za-z0-9_]+$")]
OptType = Annotated[str | None, Query(pattern=r"^(CALL|PUT|call|put)$")]


@router.get("/options/otm-scan/{symbol}", response_model=Envelope[dict[str, Any] | None])
async def otm_scan(
    request: Request,
    c: Container,
    p: Reader,
    symbol: Ticker,
    option_type: OptType = None,
    classes: Annotated[str | None, Query(max_length=200)] = None,
    delta_min: Annotated[float | None, Query(ge=0, le=1)] = None,
    delta_max: Annotated[float | None, Query(ge=0, le=1)] = None,
    dte_min: Annotated[int | None, Query(ge=0, le=3650)] = None,
    dte_max: Annotated[int | None, Query(ge=0, le=3650)] = None,
    iv_min: Annotated[float | None, Query(ge=0, le=10)] = None,
    iv_max: Annotated[float | None, Query(ge=0, le=10)] = None,
    min_premium: Annotated[float | None, Query(ge=0)] = None,
    min_vol_oi: Annotated[float | None, Query(ge=0)] = None,
    signals_only: Annotated[bool, Query()] = False,
    sort: Annotated[str, Query(max_length=16)] = "premium",
    ascending: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    refresh: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    """Deep OTM scanner (otm-scan-v1): every contract of one underlying classified ITM / ATM /
    OTM / DEEP_OTM / VERY_DEEP_OTM / EXTREME_OTM from its real delta, with DTE, premium, buyer
    risk and unusual-activity signals; filtered, sorted and paged. Research only."""
    from pqp.services.otm import OtmFilter

    flt = OtmFilter(
        option_type=option_type.upper() if option_type else None,
        classes=tuple(x.strip().upper() for x in classes.split(",") if x.strip())
        if classes else (),
        delta_min=delta_min, delta_max=delta_max, dte_min=dte_min, dte_max=dte_max,
        iv_min=iv_min, iv_max=iv_max, min_premium=min_premium, min_vol_oi=min_vol_oi,
        signals_only=signals_only,
    )  # fmt: skip
    result = await c.services.otm.scan(symbol, flt, sort, not ascending, limit, refresh)
    return envelope(request, result)


@router.get(
    "/options/otm-scan/{symbol}/contract/{contract}",
    response_model=Envelope[dict[str, Any] | None],
)
async def otm_contract(
    request: Request, c: Container, p: Reader, symbol: Ticker, contract: ContractCode
) -> dict[str, Any]:
    """One contract's detail: OTM depth, delta / gamma, IV and its history (if recorded),
    volume / OI, quote, source and time, buyer risk."""
    return envelope(request, await c.services.otm.contract(symbol, contract))
