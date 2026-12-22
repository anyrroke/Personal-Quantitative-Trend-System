"""Pydantic v2 request / response models of API contract v1 (docs/audits/phase-9-research-
dashboard/api-contract.md). Response models forbid unknown fields so a drift between a service
and the contract fails loudly in tests instead of leaking into the API."""

from __future__ import annotations

from datetime import date
from typing import Any, Generic, Literal, TypeVar

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

T = TypeVar("T")
StatusLit = Literal[
    "OK", "PARTIAL", "STALE", "INSUFFICIENT_DATA", "NOT_COMPARABLE", "INVALID_INPUT"
]
Level = Literal["R0", "R1", "R2", "R3", "R4"]


class Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class In(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


# ---- envelope ------------------------------------------------------------------------------------


class Meta(Out):
    status: StatusLit
    trust: Literal["VERIFIED", "UNVERIFIED"]
    calibration: Literal["UNVALIDATED"]
    as_of: str | None
    known_at: str | None
    sources: list[str]
    flags: list[str]
    errors: list[str]
    request_id: str


class Page(Out):
    limit: int
    next_cursor: str | None


class Envelope(Out, Generic[T]):
    meta: Meta
    data: T | None


class PagedEnvelope(Out, Generic[T]):
    meta: Meta
    data: T | None
    page: Page


class ErrorBody(Out):
    code: Literal[
        "NOT_FOUND",
        "VALIDATION_ERROR",
        "UNAUTHENTICATED",
        "FORBIDDEN",
        "RATE_LIMITED",
        "TIMEOUT",
        "INTERNAL_ERROR",
    ]
    message: str
    request_id: str


class ErrorResponse(Out):
    error: ErrorBody


# ---- health / auth -------------------------------------------------------------------------------


class Health(Out):
    service: str
    version: str
    auth_store: str
    event_bus: str


class LoginIn(In):
    username: str = Field(min_length=1, max_length=150)
    password: str = Field(min_length=1, max_length=1024)


class UserOut(Out):
    id: str
    username: str
    permissions: list[Literal["research:read", "research:run"]]


class AuthOut(Out):
    user: UserOut


# ---- research ------------------------------------------------------------------------------------


class IndexQuote(Out):
    symbol: str
    close: float | None
    change_pct: float | None
    as_of: str | None


class Regime(Out):
    primary: str
    secondary: list[str]
    confidence: float | None


class RiskSummary(Out):
    level: Level | None
    anticipation: float | None
    confirmation: float | None
    coverage: float | None
    evidence: list[str]
    counter_evidence: list[str]


class DataQuality(Out):
    source: str
    status: str
    detail: str


class RegimeState(Out):
    """R10-3: one market state with its rule basis and input freshness."""

    state: str
    label: str
    status: str  # ACTIVE / INACTIVE / UNKNOWN (inputs missing)
    basis: str
    inputs: list[str]
    missing_inputs: list[str]
    confidence: float | None
    newest_input: str | None


class MarketOverview(Out):
    indices: list[IndexQuote]
    regime: Regime
    market_risk: RiskSummary
    data_quality: list[DataQuality]
    states: list[RegimeState] = []


class WatchlistSummary(Out):
    id: str
    name: str
    size: int


class WatchlistRow(Out):
    instrument_id: int
    symbol: str | None
    last: float | None
    change_pct: float | None
    momentum: float | None
    entry_safety: float | None
    risk_level: Level | None
    status: StatusLit


class WatchlistDetail(Out):
    id: str
    name: str
    rows: list[WatchlistRow]


class MomentumOut(Out):
    score: float | None
    grade: str | None
    confidence: float | None
    confidence_level: str | None
    flags: list[str]
    refusal_reasons: list[str]


class SafetyOut(Out):
    score: float | None
    grade: str | None
    state: str | None
    confidence: float | None
    confidence_level: str | None
    data_status: str | None
    flags: list[str]
    refusal_reasons: list[str]


class PeriodOut(Out):
    interval: str
    trend: str
    status: str
    flags: list[str]


class InstrumentDetail(Out):
    instrument_id: int
    symbol: str
    name: str | None
    asset_type: str
    last: float | None
    as_of: str | None
    momentum: MomentumOut
    entry_safety: SafetyOut
    periods: list[PeriodOut]


class BarOut(Out):
    ts: str
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    volume: float | None
    is_final: bool


class OpportunityOut(Out):
    type: str
    status: str
    generated_at: str | None
    expires_at: str | None
    momentum_score: float | None
    entry_safety_score: float | None
    bull_evidence: list[str]
    risk_evidence: list[str]
    invalidation: list[str]
    watch_zone: list[float] | None


class NewsOut(Out):
    title: str
    published_at: str | None
    classification: str
    direction: str


class Intelligence(Out):
    opportunities: list[OpportunityOut]
    stock_risk: RiskSummary
    news: list[NewsOut]


class ScenarioOut(Out):
    name: Literal["BULL", "BASE", "BEAR", "EXTREME_BEAR"]
    fair_value: float | None
    status: str


class SensitivityCell(Out):
    wacc: float | None
    g: float | None
    value: float | None


class Valuation(Out):
    scenarios: list[ScenarioOut]
    fair_value: float | None
    margin_of_safety: float | None
    valuation_status: str
    data_status: str
    wacc: float | None
    terminal_growth: float | None
    sensitivity: list[SensitivityCell]
    disabled_downstream: Literal[True]


# ---- back-tests ----------------------------------------------------------------------------------


class RuleIn(In):
    signal: str = Field(min_length=1, max_length=64)
    op: Literal[">=", ">", "<=", "<"]
    threshold: float


class StrategyIn(In):
    strategy_id: str = Field(min_length=1, max_length=64)
    version: str = Field("1", min_length=1, max_length=32)
    rules: list[RuleIn] = Field(default_factory=list, max_length=20)
    rank_by: str | None = Field(None, max_length=64)
    max_positions: int = Field(10, ge=1, le=100)
    rebalance_every: int = Field(21, ge=1, le=252)


class CostsIn(In):
    commission_bps: float = Field(1.0, ge=0, le=1000)
    commission_per_share: float = Field(0.0, ge=0, le=10)
    commission_min: float = Field(0.0, ge=0, le=1000)
    slippage_bps: float = Field(5.0, ge=0, le=1000)
    half_spread_bps: float = Field(5.0, ge=0, le=1000)
    impact_coeff: float = Field(0.1, ge=0, le=10)
    max_participation: float | None = Field(0.10, gt=0, le=1)


class BacktestIn(In):
    strategy: StrategyIn
    start: date
    end: date
    costs: CostsIn | None = None


class BacktestSubmitted(Out):
    run_id: str
    status: str


class DatedValue(Out):
    date: str
    value: float | None


class BacktestMetrics(Out):
    cagr: float | None
    volatility: float | None
    sharpe: float | None
    max_drawdown: float | None
    win_rate: float | None
    trades: int


class BacktestDetail(Out):
    run_id: str
    equity: list[DatedValue]
    drawdown: list[DatedValue]
    metrics: BacktestMetrics
    trades: list[dict[str, Any]]
    parameters: dict[str, Any]
    out_of_sample: dict[str, Any] | None
    warnings: list[str]


# ---- portfolio -----------------------------------------------------------------------------------


class HoldingIn(In):
    instrument_id: int = Field(ge=1)
    symbol: str = Field(min_length=1, max_length=32)
    quantity: float
    cost_basis: float | None = None
    sector: str | None = Field(None, max_length=64)


class PortfolioAnalysisIn(In):
    as_of: AwareDatetime | None = None
    base_currency: str = Field("USD", min_length=3, max_length=3)
    cash: float
    holdings: list[HoldingIn] = Field(max_length=200)
    optimization: (
        Literal["EQUAL_WEIGHT", "INVERSE_VOLATILITY", "RISK_PARITY", "MIN_VARIANCE"] | None
    ) = None
    max_weight: float | None = Field(None, gt=0, le=1)


class PositionOut(Out):
    symbol: str
    quantity: float | None
    price: float | None
    market_value: float | None
    weight: float | None
    status: str
    flags: list[str]


class PortfolioRiskMetrics(Out):
    volatility: float | None
    max_drawdown: float | None
    current_drawdown: float | None
    average_correlation: float | None
    hhi: float | None
    effective_n: float | None
    max_days_to_liquidate: float | None
    level: Level | None


class CorrelationOut(Out):
    a: str
    b: str
    value: float | None


class LimitOut(Out):
    name: str
    value: float | None
    limit: float | None
    status: str


class OptimizationOut(Out):
    method: str
    weights: dict[str, float | None]
    status: str
    converged: bool
    optimality_gap: float | None


class PortfolioReport(Out):
    positions: list[PositionOut]
    total_value: float | None
    cash_weight: float | None
    risk: PortfolioRiskMetrics
    correlation: list[CorrelationOut]
    limits: list[LimitOut]
    optimization: OptimizationOut | None


class PortfolioRisk(Out):
    risk: PortfolioRiskMetrics
    limits: list[LimitOut]


class SizingIn(In):
    symbol: str = Field(min_length=1, max_length=32)
    entry_price: float
    equity: float
    available_cash: float
    atr: float | None = None
    stop_pct: float | None = None
    asset_volatility: float | None = None
    adv_shares: float | None = None


class SizingOut(Out):
    shares: int | None
    stop: float | None
    stop_method: str | None
    binding: str | None
    candidates: dict[str, int]
    loss_at_stop: float | None
    flags: list[str]


# ---- feed / reports / jobs -----------------------------------------------------------------------


class AlertOut(Out):
    scope: Literal["MARKET", "STOCK"]
    instrument_id: int | None
    symbol: str | None
    level: Level | None
    action: str | None
    evidence: list[str]
    as_of: str | None


class FeedOpportunityOut(OpportunityOut):
    instrument_id: int
    symbol: str


class Feed(Out):
    alerts: list[AlertOut]
    opportunities: list[FeedOpportunityOut]


class ReportIn(In):
    kind: Literal["research", "valuation", "risk", "backtest"]
    subject: str = Field(min_length=1, max_length=100)


class ReportSummary(Out):
    id: str
    kind: str
    subject: str
    created_at: str | None
    status: str
    trust: Literal["VERIFIED", "UNVERIFIED"]
    fingerprint: str


class ReportFull(ReportSummary):
    content: dict[str, Any]


class JobIn(In):
    watchlist_id: str = Field(min_length=1, max_length=64)


class JobOut(Out):
    id: str
    kind: str
    state: Literal["QUEUED", "RUNNING", "SUCCEEDED", "FAILED"]
    created_at: str | None
    finished_at: str | None
    error: str | None
    report_id: str | None
