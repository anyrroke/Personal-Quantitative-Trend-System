// Types for API contract v1 (docs/audits/phase-9-research-dashboard/api-contract.md).
// Numbers the server may omit are typed `number | null`; the UI renders null as "—", never 0.

export const STATUSES = [
  "OK",
  "PARTIAL",
  "STALE",
  "INSUFFICIENT_DATA",
  "NOT_COMPARABLE",
  "INVALID_INPUT",
] as const;
export type Status = (typeof STATUSES)[number];

export const TRUSTS = ["VERIFIED", "UNVERIFIED"] as const;
export type Trust = (typeof TRUSTS)[number];

export type Calibration = "UNVALIDATED";

export const ERROR_CODES = [
  "NOT_FOUND",
  "VALIDATION_ERROR",
  "UNAUTHENTICATED",
  "FORBIDDEN",
  "RATE_LIMITED",
  "TIMEOUT",
  "INTERNAL_ERROR",
] as const;
/** Contract error codes plus client-side codes for transport problems. */
export type ErrorCode = (typeof ERROR_CODES)[number] | "NETWORK_ERROR" | "INVALID_RESPONSE";

export interface Meta {
  status: Status;
  trust: Trust;
  calibration: Calibration;
  as_of: string | null;
  known_at: string | null;
  sources: string[];
  flags: string[];
  errors: string[];
  request_id: string;
}

export interface Page {
  limit: number;
  next_cursor: string | null;
}

export interface Envelope<T> {
  meta: Meta;
  data: T | null;
  page?: Page;
}

export interface ErrorBody {
  error: { code: string; message: string; request_id: string };
}

export const FLAG_NO_DATA_SOURCE = "NO_DATA_SOURCE_CONFIGURED";

export type RiskLevel = "R0" | "R1" | "R2" | "R3" | "R4";

// ---- auth ----
export type Permission = "research:read" | "research:run";
export interface User {
  id: string;
  username: string;
  permissions: Permission[];
}
export interface UserData {
  user: User;
}

// ---- health ----
export interface Health {
  service: string;
  version: string;
  auth_store: string;
  event_bus: string;
}

// ---- market ----
export interface IndexQuote {
  symbol: string;
  close: number | null;
  change_pct: number | null;
  as_of: string | null;
}
export interface Regime {
  primary: string | null;
  secondary: string[];
  confidence: number | null;
}
export interface RiskAssessment {
  level: RiskLevel | null;
  anticipation: number | string | null;
  confirmation: number | string | null;
  coverage: number | string | null;
  evidence: unknown[];
  counter_evidence: unknown[];
}
export interface DataQualityItem {
  source: string;
  status: string;
  detail: string | null;
}
export interface MarketOverview {
  indices: IndexQuote[];
  regime: Regime | null;
  market_risk: RiskAssessment | null;
  data_quality: DataQualityItem[];
}

// ---- watchlists ----
export interface WatchlistSummary {
  id: string;
  name: string;
  size: number | null;
}
export interface WatchlistRow {
  instrument_id: number;
  symbol: string;
  last: number | null;
  change_pct: number | null;
  momentum: number | null;
  entry_safety: number | null;
  risk_level: RiskLevel | null;
  status: string;
}
export interface WatchlistDetail {
  id: string;
  name: string;
  rows: WatchlistRow[];
}

// ---- instruments ----
export interface PeriodSignal {
  interval: string;
  trend: string | null;
  status: string;
  flags: string[];
}
export interface Instrument {
  instrument_id: number;
  symbol: string;
  name: string | null;
  asset_type: string | null;
  last: number | null;
  as_of: string | null;
  momentum: Record<string, unknown> | null;
  entry_safety: Record<string, unknown> | null;
  periods: PeriodSignal[];
}
export interface Bar {
  ts: string;
  open: number | null;
  high: number | null;
  low: number | null;
  close: number | null;
  volume: number | null;
  is_final: boolean;
}
export interface Opportunity {
  type: string;
  status: string;
  generated_at: string | null;
  expires_at: string | null;
  momentum_score: number | null;
  entry_safety_score: number | null;
  bull_evidence: unknown[];
  risk_evidence: unknown[];
  invalidation: unknown[];
  watch_zone: [number | null, number | null] | null;
  symbol?: string;
  instrument_id?: number;
}
export interface NewsItem {
  title: string;
  published_at: string | null;
  classification: string | null;
  direction: string | null;
}
export interface InstrumentIntelligence {
  opportunities: Opportunity[];
  stock_risk: RiskAssessment | null;
  news: NewsItem[];
}

// ---- valuation ----
export type ScenarioName = "BULL" | "BASE" | "BEAR" | "EXTREME_BEAR";
export interface Scenario {
  name: ScenarioName;
  fair_value: number | null;
  status: string;
}
export interface SensitivityCell {
  wacc: number | null;
  g: number | null;
  value: number | null;
}
export interface Valuation {
  scenarios: Scenario[];
  fair_value: number | null;
  margin_of_safety: number | null;
  valuation_status: string;
  wacc: number | null;
  terminal_growth: number | null;
  sensitivity: SensitivityCell[];
  disabled_downstream: boolean;
  /** point-in-time status of the valuation INPUTS (server field; separate from meta.status) */
  data_status?: string;
}

// ---- backtests ----
export interface BacktestRequest {
  strategy: Record<string, unknown>;
  start: string;
  end: string;
  costs?: Record<string, unknown>;
}
export interface BacktestSubmitted {
  run_id: string;
  status: string;
}
export interface SeriesPoint {
  date: string;
  value: number | null;
}
export interface BacktestMetrics {
  cagr: number | null;
  volatility: number | null;
  sharpe: number | null;
  max_drawdown: number | null;
  win_rate: number | null;
  trades: number | null;
}
export interface BacktestResult {
  run_id: string;
  equity: SeriesPoint[];
  drawdown: SeriesPoint[];
  metrics: BacktestMetrics;
  trades: Record<string, unknown>[];
  parameters: Record<string, unknown>;
  out_of_sample: Record<string, unknown> | null;
  warnings: string[];
}

// ---- portfolio ----
export type OptimizationMethod = "EQUAL_WEIGHT" | "INVERSE_VOLATILITY" | "RISK_PARITY" | "MIN_VARIANCE";
export interface HoldingInput {
  instrument_id: number;
  symbol: string;
  quantity: number;
  cost_basis?: number;
  sector?: string;
}
export interface PortfolioAnalysisRequest {
  as_of?: string;
  base_currency: string;
  cash: number;
  holdings: HoldingInput[];
  optimization?: OptimizationMethod;
  max_weight?: number;
}
export interface Position {
  symbol: string;
  quantity: number | null;
  price: number | null;
  market_value: number | null;
  weight: number | null;
  status: string;
  flags: string[];
}
export interface PortfolioRisk {
  volatility: number | null;
  max_drawdown: number | null;
  current_drawdown: number | null;
  average_correlation: number | null;
  hhi: number | null;
  effective_n: number | null;
  max_days_to_liquidate: number | null;
  level: RiskLevel | null;
}
export interface CorrelationCell {
  a: string;
  b: string;
  value: number | null;
}
export interface LimitCheck {
  name: string;
  value: number | null;
  limit: number | null;
  status: string;
}
export interface OptimizationSuggestion {
  method: string;
  weights: Record<string, number | null>;
  status: string;
  converged: boolean | null;
  optimality_gap: number | null;
}
export interface PortfolioReport {
  positions: Position[];
  total_value: number | null;
  cash_weight: number | null;
  risk: PortfolioRisk | null;
  correlation: CorrelationCell[];
  limits: LimitCheck[];
  optimization: OptimizationSuggestion | null;
}
export interface PortfolioRiskReport {
  risk: PortfolioRisk | null;
  limits: LimitCheck[];
}

// ---- sizing ----
export interface SizingRequest {
  symbol: string;
  entry_price: number;
  equity: number;
  available_cash: number;
  atr?: number;
  stop_pct?: number;
  asset_volatility?: number;
  adv_shares?: number;
}
export interface SizingSuggestion {
  shares: number | null;
  stop: number | null;
  stop_method: string | null;
  binding: string | null;
  candidates: Record<string, unknown>;
  loss_at_stop: number | null;
  flags: string[];
}

// ---- intelligence feed ----
export interface IntelligenceFeed {
  alerts: Record<string, unknown>[];
  opportunities: Opportunity[];
}

// ---- reports & jobs ----
export type ReportKind = "research" | "valuation" | "risk" | "backtest";
export interface ReportSummary {
  id: string;
  kind: ReportKind;
  subject: string;
  created_at: string;
  status: string;
  /** worst trust across the report's sections; valuation reports are always UNVERIFIED */
  trust: Trust;
  fingerprint: string;
}
export interface ReportFull extends ReportSummary {
  content: Record<string, unknown>;
}
export type JobState = "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED";
export interface Job {
  id: string;
  kind: string;
  report_id: string | null;
  state: JobState;
  created_at: string;
  finished_at: string | null;
  error: string | null;
}

// ---- Phase 3D ingestion monitoring (GET /monitoring/ingestion) ----
export type ProviderHealth = "HEALTHY" | "DEGRADED" | "UNAVAILABLE" | "UNKNOWN";
export interface IngestionProviderRow {
  provider: string;
  status: ProviderHealth;
  conditions: string[];
  reasons: string[];
  feed_type: string | null;
  last_success: string | null;
  last_event_time: string | null;
  data_latency_s: number | null;
  consecutive_failures: number;
  last_error: string | null;
  task_state: string | null;
  data_quality: string | null;
  completeness: number | null;
}
export interface IngestionMonitoring {
  configured: boolean;
  overall: ProviderHealth;
  conditions: string[];
  providers: IngestionProviderRow[];
  durability: string;
  note?: string;
  synthetic?: boolean;
  generated_at?: string;
}

// ---- live real-provider data (Phase 3C-R2 / 3E) ----
export interface LiveQuote {
  symbol: string; instrument_id: number | null; source: string; last: number | null;
  open: number | null; high: number | null; low: number | null; prev_close: number | null;
  volume: number | null; currency: string | null; event_time: string | null; received_at: string;
  timestamp_basis: string; feed: string; quality: string; flags: string[];
}
export interface LiveBar { ts: string; open: number | null; high: number | null; low: number | null;
  close: number | null; volume: number | null; received_at: string; }
export interface LiveBars { symbol: string; source: string; interval: string; adjustment: string;
  feed: string; timestamp_basis: string; bar_time_rule: string; unavailable: string[]; bars: LiveBar[]; }
export interface NewsItem {
  id: string; provider: string; headline: string; summary: string | null; url: string | null;
  source_name: string | null; published_at: string | null; updated_at: string | null;
  fetched_at: string; first_seen_at: string | null; time_basis: string; age_seconds: number | null;
  symbols: Record<string, string>; categories: string[]; category_basis: string;
  sentiment: number | null; sentiment_label: string; sentiment_provider: string | null;
  quality: string; quality_flags: string[]; cluster_id: string | null;
  canonical_news_id?: string | null; is_primary?: boolean;
  other_sources?: { provider: string; source_name: string | null; url: string | null; published_at: string | null }[];
}
export interface OptionContract { contract: string; right: string; strike: number | null;
  last: number | null; bid: number | null; ask: number | null; volume: number | null;
  open_interest: number | null; implied_volatility: number | null; last_trade_at: string | null; feed: string; }
export interface OptionChainOut { underlying: string; expiry: string; received_at: string; source: string;
  expirations_available: string[]; contracts: OptionContract[]; }
export interface PredictionMarketRow { ticker: string; event_ticker: string | null; title: string | null;
  outcome: string | null; status: string | null; yes_bid: number | null; yes_ask: number | null;
  last_price: number | null; implied_probability: number | null; volume: number | null;
  open_interest: number | null; close_time: string | null; updated_time: string | null; flags: string[]; }
export interface PredictionMarketsOut { received_at: string | null; source: string; note: string;
  markets: PredictionMarketRow[]; }
export interface NewsFailoverEvent { at: string; kind: string; from: string | null; to: string | null; reason: string; }
export interface NewsSnapshot { mode: string; chain: string[]; active: string | null;
  failover_events: NewsFailoverEvent[]; rule_version?: string; store?: string; }
export interface GatewayProbe { state: string; host: string; port: number; client_id: number; installed: boolean;
  install_paths: string[]; version: string | null; process: string | null; port_open: boolean | null;
  environment: string; read_only: string; detail: string; guide: string; official_download: string; }
export interface SourceEntry { status?: string; detail?: string; health?: string; collection?: string; news_role?: string;
  gateway?: GatewayProbe; api_state?: string; last_success?: string | null; consecutive_failures?: number; last_error?: string | null; }
export interface DataSourcesOut { durability?: string; watchlist_basis?: string;
  jobs_errors?: Record<string, string>; note?: string; news?: NewsSnapshot | null;
  sources: Record<string, SourceEntry>; }
export interface CuratedSource { provider: string; symbol: string; last: number | null; feed: string;
  timestamp_basis: string; quality: string; freshness: string; health: string; event_time: string | null;
  received_at: string; eligible: boolean; reason: string; comparison: string; difference_pct: number | null; }
export interface CuratedRow { symbol: string; instrument_id: number; status: string; selected: CuratedSource | null;
  selection_reason: string; alternatives: CuratedSource[]; findings: string[]; rule_version: string; }
export interface CuratedOut { quotes: CuratedRow[]; providers: string[]; rule_version: string | null; }
export interface MacroObservation { date: string; value: number | null; vintage_date: string;
  published_at: string | null; knowledge_time: string | null; }
export interface MacroSeriesOut { series_id: string; name: string; frequency: string; units: string;
  seasonal_adjustment: string; id_verification: string; source: string | null; received_at: string | null;
  latest: MacroObservation | null; observations: MacroObservation[]; unavailable: string[]; }
export interface MacroOut { series: MacroSeriesOut[]; collected: number; note: string; }
export interface FilingRow { symbol: string; cik: string; cik_verification: string; received_at: string | null;
  accession_no: string; form: string; filed_at: string | null; accepted_at: string | null;
  accepted_at_raw: string | null; published_at: string | null; period_of_report: string | null;
  is_amendment: boolean; items: string | null; url: string | null; }
export interface FilingsOut { filings: FilingRow[]; companies: string[]; source: string | null; time_rule: string; }
export interface StatementRow { period_end: string | null; period: string | null; fiscal_year: string | null;
  currency: string | null; filing_date: string | null; accepted_at_as_delivered: string | null;
  flags: string[]; values: Record<string, number | null>; }
export interface FinancialsOut { symbol: string; source: string | null; received_at: string | null;
  profile: { name: string | null; exchange: string | null; currency: string | null; sector: string | null;
    industry: string | null; country: string | null; cik: string | null; is_etf: boolean | null } | null;
  statements: Record<string, StatementRow[]>; }
export interface DataQualityOut {
  quotes: { total: number; by_quality: Record<string, number>; by_feed: Record<string, number>;
    by_timestamp_basis: Record<string, number>; flags: Record<string, number> };
  bars: { series: number; by_quality: Record<string, number>; rows: { symbol: string; quality: string | null;
    error: string | null; event_time: string | null; received_at: string | null; feed: string | null;
    new: number; duplicates: number; flags: string[] }[] };
  news: { stories: number; by_quality: Record<string, number>; by_time_basis: Record<string, number>;
    flags: Record<string, number> };
  providers: { provider: string; status: string; conditions: string[] }[];
  job_errors: Record<string, string>; news_failover_events: NewsFailoverEvent[]; }

// ---- options intelligence (2026-12-19) ----
export interface OiMetric { name: string; value: number | null; formula: string; unit: string; confidence: number;
  inputs: Record<string, unknown>; assumptions: string[]; flags: string[]; }
export interface OiComponent { score: number | null; confidence: number; inputs_present: number; inputs: number; flags: string[]; }
export interface OiUnderlying { underlying: string; instrument_id: number | null; asset_type: string; provider: string;
  as_of: string; status: string; underlying_price: number | null; underlying_price_source: string;
  metrics: Record<string, OiMetric>; components: Record<string, OiComponent>;
  unusual_activity: Record<string, unknown>[]; flow: Record<string, unknown>; liquidity_open_interest: number | null;
  flags: string[]; rule_version: string; iv_history_basis?: string;
  classification?: { sector: string | null; industry: string | null; source: string | null }; }
export interface OiGroup { group: string; kind: string; members: string[]; status: string;
  components: Record<string, Record<string, unknown>>; breadth: Record<string, unknown>; notes: string[]; }
export interface OiOverview { as_of: string | null; risk_free_rate: { value: number; basis: string };
  groups: Record<string, OiGroup>; answers: Record<string, Record<string, unknown>>;
  coverage: Record<string, string>; providers: Record<string, { status?: string; detail?: string }>;
  errors: Record<string, string>; rule_version: string; persistence: string; }
export interface OiCalibrationTest { event: string; feature: string; horizon_days: number; sample_size: number;
  brier: number | null; climatology_brier: number | null; brier_skill: number | null; calibration_error: number | null;
  brier_ci90: [number, number] | null; base_rate: number | null; current_probability: number | null; }
export interface OiCalibration { status: string; source?: string; observations?: number; first?: string; last?: string;
  reason?: string; walk_forward?: OiCalibrationTest[]; state_distributions?: Record<string, Record<string, unknown>>;
  history?: Record<string, unknown>[]; }

// ---- R9-5 technical research ----
export type TechnicalRow = Record<string, number | string | null> & { ts: string };
export interface TechnicalOut {
  instrument_id: number;
  symbol: string;
  timeframe: string;
  bars_used: number;
  rows: TechnicalRow[];
  latest: TechnicalRow;
  forming_bar: { ts: string; close: number | null } | null;
  benchmark: string | null;
  benchmarks?: string[];
  params: Record<string, unknown>;
}

// ---- R9 official data / provider monitor ----
export interface OfficialStatus { status: string; checked_at: string | null; last_success: string | null;
  rows: number; latency_ms: number | null; consecutive_failures: number; paused_until: string | null;
  detail: string; data_age_s: number | null; stale: boolean; }
export interface OfficialDataOut { providers: Record<string, OfficialStatus>;
  data: Record<string, Record<string, unknown>[]>; }

// ---- R10-4 data health ----
export interface HealthSeries { symbol: string; interval: string; source: string; basis: string; bars: number;
  expected_in_window: number; missing_ratio: number | null; first_missing: string | null;
  last_bar_start: string | null; last_received_at: string | null; age_s: number | null; }
export interface DataHealthOut { as_of: string; window_days: number; series: HealthSeries[];
  providers: { provider: string; status: string | null; health: string | null; collection: string | null;
    detail: string | null; errors: Record<string, string> }[];
  market_store: Record<string, unknown>;
  failover: { primary: string | null; skipped: string[][]; flags: string[]; basis: string } | null;
  quota_note: string; }

// ---- MI-5B pre-news monitor ----
export interface PnGroup { group: string; family: string; kind: string; evidence: number; source: string; text: string;
  observed_at: string; known_at: string; flags: string[]; }
export interface PnCluster { event_key: string; level: number; level_text: string; evidence: number; families: string[];
  reasons: string[]; groups: PnGroup[]; alert: { alert_id: string; revision: number; first_at: string; text: string } | null;
  kalshi: { ticker: string; title: string | null; outcome: string | null; mid: number; as_of: string; change_1h: number | null }[];
  notes: string[]; }
export interface PreNewsOut { as_of: string; rule_version: string; clusters: PnCluster[]; disclaimer: string;
  monitoring_interval_s: Record<string, number>; feed_errors: Record<string, string>; feed_checked_at: string | null; }
