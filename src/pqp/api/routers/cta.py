"""CTA-1 trend-following research (`cta-v1`; docs/project/cta1-design.md). Read-only: each
handler validates, calls ONE service method and serialises. Signals and positions are
research / simulation only - the platform has no order route."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Path, Query, Request

from pqp.api.deps import Container, Reader
from pqp.api.envelope import envelope
from pqp.api.schemas import Envelope

router = APIRouter(prefix="/cta", tags=["cta"])
Symbols = Annotated[str | None, Query(max_length=400, pattern=r"^[A-Za-z0-9.,\-^ ]*$")]
Symbol = Annotated[str, Path(min_length=1, max_length=12, pattern=r"^\^?[A-Za-z0-9.\-]{1,11}$")]
Equity = Annotated[float, Query(gt=0, le=1e12)]


@router.get("/config", response_model=Envelope[dict[str, Any] | None])
async def cta_config(request: Request, c: Container, p: Reader) -> dict[str, Any]:
    """Parameter set (version + hash), observation pool, timeframes, back-test modes."""
    from pqp.services.result import ContractStatus, ServiceResult, Trust

    return envelope(
        request, ServiceResult(ContractStatus.OK, c.services.cta.config(), Trust.VERIFIED)
    )


@router.get("/overview", response_model=Envelope[dict[str, Any] | None])
async def cta_overview(
    request: Request,
    c: Container,
    p: Reader,
    symbols: Symbols = None,
    sector: Annotated[str | None, Query(max_length=40)] = None,
    timeframe: Annotated[str | None, Query(pattern=r"^(1d|4h|1h|30m|15m)$")] = None,
    direction: Annotated[str | None, Query(pattern=r"^(LONG|SHORT|NEUTRAL)$")] = None,
    sort: Annotated[str, Query(max_length=16)] = "trend_score",
    equity: Equity = 1_000_000.0,
    refresh: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    """Trend ranking, regimes, breakout / momentum scanners and volatility monitor for the
    observation pool (or `symbols`), filterable by sector, timeframe and direction."""
    return envelope(
        request,
        await c.services.cta.overview(symbols, sector, timeframe, direction, sort, equity, refresh),
    )


@router.get("/signal/{symbol}", response_model=Envelope[dict[str, Any] | None])
async def cta_signal(
    request: Request,
    c: Container,
    p: Reader,
    symbol: Symbol,
    equity: Equity = 1_000_000.0,
    refresh: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    """One symbol: trend score, direction, confidence, regime, references, position size and
    the full explanation of every strategy family and timeframe."""
    return envelope(request, await c.services.cta.signal(symbol, equity, refresh))


@router.get("/portfolio", response_model=Envelope[dict[str, Any] | None])
async def cta_portfolio(
    request: Request,
    c: Container,
    p: Reader,
    symbols: Symbols = None,
    equity: Equity = 1_000_000.0,
    refresh: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    """Simulated CTA positions: gross / net / sector exposure, correlation, risk contribution,
    portfolio heat, volatility-target scale, drawdown and limit breaches."""
    return envelope(request, await c.services.cta.portfolio(symbols, equity, refresh))


@router.get("/backtest", response_model=Envelope[dict[str, Any] | None])
async def cta_backtest(
    request: Request,
    c: Container,
    p: Reader,
    symbols: Symbols = None,
    start: Annotated[date | None, Query()] = None,
    end: Annotated[date | None, Query()] = None,
    walk_forward: Annotated[bool, Query()] = True,
    sensitivity: Annotated[bool, Query()] = True,
    refresh: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    """Historical back-test on real daily data: the CTA ensemble vs each family alone, buy &
    hold and the SMA50/200 rule, with costs, slippage, impact and gap risk; walk-forward
    out-of-sample and parameter sensitivity."""
    return envelope(
        request,
        await c.services.cta.backtest(symbols, start, end, walk_forward, sensitivity, refresh),
    )
