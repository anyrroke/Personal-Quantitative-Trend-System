"""Live real-provider data (Phase 3C-R2 / 3E, 2026-12-12). Read-only; each handler validates,
calls ONE service method and serialises - no business logic here."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Path, Query, Request

from pqp.api.deps import Container, Reader
from pqp.api.envelope import envelope
from pqp.api.schemas import Envelope

router = APIRouter(tags=["live data"])
Symbol = Annotated[str, Path(min_length=1, max_length=16, pattern=r"^[A-Za-z0-9.^=-]+$")]
CATEGORIES = ("EARNINGS", "SEC_FILINGS", "ANALYST_RATINGS", "M_AND_A", "PRODUCT_TECHNOLOGY",
              "SEMICONDUCTOR_AI", "MACRO_FED", "MARKET_WIDE", "GEOPOLITICAL_POLICY",
              "COMPANY_NEWS")  # fmt: skip


@router.get("/data-sources", response_model=Envelope[dict[str, Any]])
def data_sources(request: Request, c: Container, p: Reader) -> dict[str, Any]:
    """Which real providers are configured and their verified status (no credential shown)."""
    return envelope(request, c.services.live.data_sources())


@router.get("/live/quotes", response_model=Envelope[list[dict[str, Any]]])
def live_quotes(request: Request, c: Container, p: Reader) -> dict[str, Any]:
    return envelope(request, c.services.live.quotes())


@router.get("/live/bars/{symbol}", response_model=Envelope[dict[str, Any] | None])
def live_bars(request: Request, c: Container, p: Reader, symbol: Symbol) -> dict[str, Any]:
    return envelope(request, c.services.live.bars(symbol.upper()))


@router.get("/news", response_model=Envelope[list[dict[str, Any]]])
def news(
    request: Request,
    c: Container,
    p: Reader,
    symbol: Annotated[str | None, Query(max_length=16, pattern=r"^[A-Za-z0-9.^=-]+$")] = None,
    category: Annotated[str | None, Query(max_length=32)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    cat = category if category in CATEGORIES else None
    return envelope(request, c.services.live.news(symbol.upper() if symbol else None, cat, limit))


@router.get("/options/{symbol}", response_model=Envelope[dict[str, Any] | None])
def options(request: Request, c: Container, p: Reader, symbol: Symbol) -> dict[str, Any]:
    return envelope(request, c.services.live.options(symbol.upper()))


@router.get("/prediction-markets", response_model=Envelope[dict[str, Any] | None])
def prediction_markets(
    request: Request, c: Container, p: Reader, limit: Annotated[int, Query(ge=1, le=500)] = 100
) -> dict[str, Any]:
    return envelope(request, c.services.live.prediction_markets(limit))


@router.get("/prenews", response_model=Envelope[dict[str, Any] | None])
def prenews(request: Request, c: Container, p: Reader) -> dict[str, Any]:
    """MI-5B: observable anomalies per event cluster - never a claim that news is known."""
    return envelope(request, c.services.live.prenews())


@router.get("/data-health", response_model=Envelope[dict[str, Any] | None])
def data_health(request: Request, c: Container, p: Reader) -> dict[str, Any]:
    """R10-4: per series missing ratio / freshness, provider status, primary-backup sources."""
    return envelope(request, c.services.live.data_health())


@router.get("/official-data", response_model=Envelope[dict[str, Any] | None])
def official_data(request: Request, c: Container, p: Reader) -> dict[str, Any]:
    """R9: free official data sets with per-provider collection status (Provider Monitor)."""
    return envelope(request, c.services.live.official_data())


@router.get("/macro", response_model=Envelope[dict[str, Any] | None])
def macro(request: Request, c: Container, p: Reader) -> dict[str, Any]:
    """Configured macro series (FRED): observation date, vintage date, value as reported."""
    return envelope(request, c.services.live.macro())


@router.get("/filings", response_model=Envelope[dict[str, Any] | None])
def filings(
    request: Request,
    c: Container,
    p: Reader,
    symbol: Annotated[str | None, Query(max_length=16, pattern=r"^[A-Za-z0-9.^=-]+$")] = None,
) -> dict[str, Any]:
    """SEC EDGAR filings of the watch list's companies (newest first)."""
    return envelope(request, c.services.live.filings(symbol.upper() if symbol else None))


@router.get("/financials/{symbol}", response_model=Envelope[dict[str, Any] | None])
def financials(request: Request, c: Container, p: Reader, symbol: Symbol) -> dict[str, Any]:
    """Company profile and annual statements as the vendor (FMP) reported them."""
    return envelope(request, c.services.live.financials(symbol.upper()))


@router.get("/data-quality", response_model=Envelope[dict[str, Any] | None])
def data_quality(request: Request, c: Container, p: Reader) -> dict[str, Any]:
    """Quality of the live data collected by this server process (counts, no values)."""
    return envelope(request, c.services.live.data_quality())


@router.get("/live/curated", response_model=Envelope[dict[str, Any] | None])
def live_curated(request: Request, c: Container, p: Reader) -> dict[str, Any]:
    """One selected quote per instrument across providers, with reasons and alternatives."""
    return envelope(request, c.services.live.curated_quotes())


@router.get("/options-intel", response_model=Envelope[dict[str, Any] | None])
def options_intel_overview(request: Request, c: Container, p: Reader) -> dict[str, Any]:
    """Market-wide options sentiment (deterministic rules; UNCALIBRATED) with data health."""
    return envelope(request, c.services.live.options_overview())


@router.get("/options-intel/calibration", response_model=Envelope[dict[str, Any] | None])
def options_intel_calibration(request: Request, c: Container, p: Reader) -> dict[str, Any]:
    """Point-in-time walk-forward calibration on official FRED history."""
    return envelope(request, c.services.live.options_calibration())


@router.get("/options-intel/{symbol}", response_model=Envelope[dict[str, Any] | None])
def options_intel_underlying(
    request: Request, c: Container, p: Reader, symbol: Symbol
) -> dict[str, Any]:
    """One underlying: metrics (formula, inputs, assumptions, confidence) and components."""
    return envelope(request, c.services.live.options_underlying(symbol.upper()))
