"""Phase 11 portfolio risk (Modules 1-9; docs/project/phase11-design.md). Each handler validates,
calls ONE service method and serialises. Everything is research / simulation: the platform has
no order route, and what-if / optimisation never change a stored portfolio."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from pqp.api.deps import Container, Reader, Runner
from pqp.api.envelope import envelope
from pqp.api.errors import ApiError
from pqp.api.schemas import Envelope
from pqp.services.portfolio_risk import PortfolioRiskService

router = APIRouter(prefix="/portfolio-risk", tags=["portfolio-risk"])
Pid = Annotated[str, Path(min_length=1, max_length=40, pattern=r"^[a-z0-9][a-z0-9\-]{0,39}$")]
Sym = Annotated[str, Field(min_length=1, max_length=12, pattern=r"^\^?[A-Za-z0-9.\-]{1,11}$")]


def _svc(c: Any) -> PortfolioRiskService:
    s = c.services.portfolio_risk
    if s is None:
        raise ApiError(503, "portfolio risk service not configured")
    assert isinstance(s, PortfolioRiskService)
    return s


class PositionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: Sym | None = None
    asset_type: Literal["STOCK", "ETF", "OPTION"] = "STOCK"
    quantity: float = Field(allow_inf_nan=False)
    currency: str = Field("USD", pattern=r"^[A-Z]{3}$")
    cost_basis: float | None = Field(None, ge=0, allow_inf_nan=False)
    underlying: Sym | None = None
    right: Literal["C", "P"] | None = None
    strike: float | None = Field(None, gt=0, allow_inf_nan=False)
    expiry: date | None = None
    multiplier: float | None = Field(None, gt=0, le=10_000, allow_inf_nan=False)
    iv: float | None = Field(None, gt=0, le=10, allow_inf_nan=False)
    price: float | None = Field(None, ge=0, allow_inf_nan=False)


class PortfolioIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9\-]{0,39}$")
    name: str = Field("", max_length=80)
    kind: Literal["ACTUAL", "MANUAL", "PAPER", "MODEL"] = "MANUAL"
    base_currency: str = Field("USD", pattern=r"^[A-Z]{3}$")
    positions: list[PositionIn] = Field(default_factory=list, max_length=60)
    cash: dict[str, float] = Field(default_factory=dict, max_length=10)
    allow_short: bool = False


class EditsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    edits: list[dict[str, Any]] = Field(min_length=1, max_length=30)


class ScenarioIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field("custom", max_length=60)
    method: Literal["FACTOR", "LINEAR", "HISTORICAL", "CORRELATION"] = "FACTOR"
    shocks: dict[str, float] = Field(default_factory=dict, max_length=10)
    overlays: dict[str, float] = Field(default_factory=dict, max_length=10)
    asset_shocks: dict[str, float] = Field(default_factory=dict, max_length=60)
    start: date | None = None
    end: date | None = None
    theta: float = Field(0.5, ge=0, le=1)
    iv_shift: float | None = Field(None, ge=-0.9, le=5)
    liquidity_cost_bps: float = Field(0.0, ge=0, le=1000)
    horizon_days: int = Field(10, ge=1, le=60)


class OptimizeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: str = Field("MIN_VARIANCE", max_length=24)
    add_symbols: list[Sym] = Field(default_factory=list, max_length=20)
    lower: dict[str, float] = Field(default_factory=dict, max_length=80)
    upper: dict[str, float] = Field(default_factory=dict, max_length=80)
    max_weight: float = Field(1.0, gt=0, le=1)
    min_cash: float = Field(0.0, ge=0, le=1)
    max_cash: float | None = Field(None, ge=0, le=1)
    allow_short: bool = False
    sector_caps: dict[str, float] = Field(default_factory=dict, max_length=30)
    theme_caps: dict[str, float] = Field(default_factory=dict, max_length=30)
    turnover_max: float | None = Field(None, ge=0, le=4)
    max_deviation: float | None = Field(None, ge=0, le=1)
    target_volatility: float | None = Field(None, gt=0, le=2)
    risk_aversion: float | None = Field(None, gt=0, le=100)
    cost_bps: float | None = Field(None, ge=0, le=500)
    expected_returns: Literal["EQUILIBRIUM", "SHRUNK_HISTORICAL", "USER"] | None = None
    mu: dict[str, float] = Field(default_factory=dict, max_length=80)


@router.get("/config", response_model=Envelope[dict[str, Any] | None])
async def risk_config(request: Request, c: Container, p: Reader) -> dict[str, Any]:
    """Risk, budget, optimiser and regime settings (with hashes), taxonomy and scenarios."""
    from pqp.services.result import ContractStatus, ServiceResult, Trust

    return envelope(request, ServiceResult(ContractStatus.OK, _svc(c).config(), Trust.VERIFIED))


@router.get("/portfolios", response_model=Envelope[dict[str, Any] | None])
async def list_portfolios(request: Request, c: Container, p: Reader) -> dict[str, Any]:
    """MODEL portfolios from configuration plus the user's MANUAL / PAPER / ACTUAL ones."""
    return envelope(request, _svc(c).portfolios())


@router.post("/portfolios", response_model=Envelope[dict[str, Any] | None])
async def create_portfolio(
    body: PortfolioIn, request: Request, c: Container, p: Runner
) -> dict[str, Any]:
    """Create or replace a user portfolio (memory; JSON file only if configured)."""
    return envelope(request, _svc(c).create(body.model_dump(mode="json", exclude_none=True)))


@router.get("/report/{pid}", response_model=Envelope[dict[str, Any] | None])
async def risk_report(
    request: Request, c: Container, p: Reader, pid: Pid,
    refresh: Annotated[bool, Query()] = False,
) -> dict[str, Any]:  # fmt: skip
    """Full risk report: valuation / P&L, exposure, VaR / ES, contributions, drawdown, windows,
    stress tests, factors, budgets, options and data quality, with governance metadata."""
    return envelope(request, await _svc(c).report(pid, refresh))


@router.post("/whatif/{pid}", response_model=Envelope[dict[str, Any] | None])
async def risk_whatif(
    body: EditsIn, request: Request, c: Container, p: Runner, pid: Pid
) -> dict[str, Any]:
    """Edit shares / weights / cash / contracts / targets on a WHAT_IF copy; before / after."""
    return envelope(request, await _svc(c).whatif(pid, body.edits))


@router.post("/stress/{pid}", response_model=Envelope[dict[str, Any] | None])
async def risk_custom_stress(
    body: ScenarioIn, request: Request, c: Container, p: Runner, pid: Pid
) -> dict[str, Any]:
    """Run one custom stress scenario on the portfolio."""
    return envelope(request, await _svc(c).stress_custom(pid, body.model_dump(mode="json")))


@router.post("/optimize/{pid}", response_model=Envelope[dict[str, Any] | None])
async def risk_optimize(
    body: OptimizeIn, request: Request, c: Container, p: Runner, pid: Pid
) -> dict[str, Any]:
    """Constrained optimisation (simulated target weights, before / after, sensitivity)."""
    return envelope(request, await _svc(c).optimize(pid, body.model_dump(exclude_none=True)))
