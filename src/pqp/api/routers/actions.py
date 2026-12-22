"""Back-tests, portfolio & risk, sizing, reports and jobs. Handlers convert the validated
request into the service's request type, call ONE service method and serialise. Every output
is research / a suggestion - no endpoint places, changes or cancels an order."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Path, Request

from pqp.api.deps import AsOf, Container, Paging, Reader, Runner
from pqp.api.envelope import envelope, paged
from pqp.api.schemas import (
    BacktestDetail,
    BacktestIn,
    BacktestSubmitted,
    Envelope,
    JobIn,
    JobOut,
    PagedEnvelope,
    PortfolioAnalysisIn,
    PortfolioReport,
    PortfolioRisk,
    ReportFull,
    ReportIn,
    ReportSummary,
    SizingIn,
    SizingOut,
)
from pqp.services.backtests import BacktestRequest, CostRequest, RuleRequest, StrategyRequest
from pqp.services.portfolio import AnalysisRequest, SizingInput
from pqp.services.repositories import HoldingRecord

router = APIRouter()
Hex = Annotated[str, Path(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]


# ---- back-tests ------------------------------------------------------------------------------


@router.post("/backtests", response_model=Envelope[BacktestSubmitted], tags=["backtests"])
def submit_backtest(body: BacktestIn, request: Request, c: Container, p: Runner) -> dict[str, Any]:
    s = body.strategy
    req = BacktestRequest(
        StrategyRequest(
            s.strategy_id,
            s.version,
            tuple(RuleRequest(r.signal, r.op, r.threshold) for r in s.rules),
            s.rank_by,
            s.max_positions,
            s.rebalance_every,
        ),
        body.start,
        body.end,
        CostRequest(**body.costs.model_dump()) if body.costs is not None else None,
    )
    return envelope(request, c.services.backtests.submit(req, p.user_id))


@router.get("/backtests/{run_id}", response_model=Envelope[BacktestDetail], tags=["backtests"])
def get_backtest(run_id: Hex, request: Request, c: Container, p: Reader) -> dict[str, Any]:
    return envelope(request, c.services.backtests.get(run_id, p.user_id))


# ---- portfolio -------------------------------------------------------------------------------


@router.get("/portfolio", response_model=Envelope[PortfolioReport], tags=["portfolio"])
def portfolio(request: Request, c: Container, _: Reader, as_of: AsOf = None) -> dict[str, Any]:
    return envelope(request, c.services.portfolio.stored(as_of))


@router.post("/portfolio/analysis", response_model=Envelope[PortfolioReport], tags=["portfolio"])
def portfolio_analysis(
    body: PortfolioAnalysisIn, request: Request, c: Container, _: Runner
) -> dict[str, Any]:
    req = AnalysisRequest(
        body.base_currency,
        body.cash,
        tuple(
            HoldingRecord(h.instrument_id, h.symbol, h.quantity, h.cost_basis, h.sector)
            for h in body.holdings
        ),
        body.as_of,
        body.optimization,
        body.max_weight,
    )
    return envelope(request, c.services.portfolio.analyse(req))


@router.get("/portfolio/risk", response_model=Envelope[PortfolioRisk], tags=["portfolio"])
def portfolio_risk(request: Request, c: Container, _: Reader, as_of: AsOf = None) -> dict[str, Any]:
    return envelope(request, c.services.portfolio.risk(as_of))


@router.post("/sizing", response_model=Envelope[SizingOut], tags=["portfolio"])
def sizing(body: SizingIn, request: Request, c: Container, _: Runner) -> dict[str, Any]:
    req = SizingInput(
        body.symbol,
        body.entry_price,
        body.equity,
        body.available_cash,
        body.atr,
        body.stop_pct,
        body.asset_volatility,
        body.adv_shares,
    )
    return envelope(request, c.services.portfolio.sizing(req))


# ---- reports & jobs --------------------------------------------------------------------------


@router.post("/reports", response_model=Envelope[ReportSummary], tags=["reports"])
def create_report(body: ReportIn, request: Request, c: Container, p: Runner) -> dict[str, Any]:
    return envelope(request, c.services.reports.create(body.kind, body.subject, p.user_id))


@router.get("/reports", response_model=PagedEnvelope[list[ReportSummary]], tags=["reports"])
def list_reports(request: Request, c: Container, p: Reader, page: Paging) -> dict[str, Any]:
    return paged(request, c.services.reports.list(page, p.user_id), page.limit)


@router.get("/reports/{report_id}", response_model=Envelope[ReportFull], tags=["reports"])
def get_report(report_id: Hex, request: Request, c: Container, p: Reader) -> dict[str, Any]:
    return envelope(request, c.services.reports.get(report_id, p.user_id))


@router.post("/jobs/watchlist-analysis", response_model=Envelope[JobOut], tags=["jobs"])
def watchlist_job(body: JobIn, request: Request, c: Container, p: Runner) -> dict[str, Any]:
    return envelope(request, c.services.jobs.watchlist_analysis(body.watchlist_id, p.user_id))


@router.get("/jobs", response_model=PagedEnvelope[list[JobOut]], tags=["jobs"])
def list_jobs(request: Request, c: Container, p: Reader, page: Paging) -> dict[str, Any]:
    return paged(request, c.services.jobs.list(page, p.user_id), page.limit)


@router.get("/jobs/{job_id}", response_model=Envelope[JobOut], tags=["jobs"])
def get_job(job_id: Hex, request: Request, c: Container, p: Reader) -> dict[str, Any]:
    return envelope(request, c.services.jobs.get(job_id, p.user_id))
