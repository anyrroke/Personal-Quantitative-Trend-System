// Phase 11 portfolio risk (portfolio-risk-v1) and strategy coordination (coordination-v1).
// GET /portfolio-risk/{config,portfolios,report/{id}}, POST /portfolio-risk/{portfolios,
// whatif/{id},stress/{id},optimize/{id}}, GET /coordination/overview/{id},
// POST /coordination/whatif/{id}. Every number is computed by the server; this file only types it.
import { get, post, type RequestOptions } from "./client";
import type { Envelope } from "./types";

type N = number | null;
export const PR_COLLECTING = "PORTFOLIO_RISK_COLLECTING";
const TIMEOUT_MS = 45_000;

export interface Metric {
  value: N;
  status: string;
  formula: string;
  unit: string;
  reason: string | null;
  inputs: Record<string, unknown>;
}

export interface PortfolioMeta {
  id: string;
  name: string;
  kind: string;
  base_currency?: string;
  version?: string;
  source?: string;
  nav?: number;
  positions?: number;
  cash_weight?: number;
}

export interface ValuedPosition {
  symbol: string;
  asset_type: string;
  underlying: string;
  quantity: number;
  price: N;
  currency: string;
  fx: N;
  market_value: N;
  weight: N;
  unrealized_pnl: N;
  status: string;
  flags: string[];
}

export interface VarRow {
  confidence: number;
  horizon_days: number;
  historical: Metric;
  historical_es: Metric;
  parametric: Metric;
  parametric_es: Metric;
  monte_carlo?: Metric;
  monte_carlo_es?: Metric;
}

export interface AssetRisk {
  weight: N;
  delta_equivalent_weight: N;
  volatility: N;
  beta: N;
  marginal_var_95_1d: N;
  component_var_95_1d: N;
  risk_contribution: N;
  max_drawdown: N;
}

export interface ExposureRow {
  group: string;
  capital_weight: N;
  gross: N;
  net: N;
  risk_contribution: N;
  members: string[];
}

export interface StressAsset {
  symbol: string;
  weight?: N;
  return?: N;
  pnl: N;
  option?: boolean;
  method?: string;
}

export interface Scenario {
  key: string;
  label: string;
  method: string;
  group: string;
  status?: string;
  reason?: string;
  pnl: N;
  pnl_value?: N;
  liquidity_cost?: N;
  residual_band_95?: [number, number] | null;
  shocks?: Record<string, number>;
  assets?: StressAsset[];
  sectors?: Record<string, number>;
  worst_contributors?: StressAsset[];
  best_offsets?: StressAsset[];
  window?: string[];
}

export interface Proposal {
  action: string;
  scale?: N;
  feasible: boolean;
  metric_after?: N;
  weight_changes: Record<string, number>;
  note?: string;
}

export interface BudgetCheck {
  object: string;
  metric: string;
  current: N;
  allowed: N;
  status: string;
  contributors?: { symbol: string; risk_contribution: N; weight: N }[];
  proposals?: Proposal[];
}

export interface OptionRow {
  code: string;
  underlying: string;
  right: string;
  strike: number;
  expiry: string;
  contracts: number;
  multiplier: number;
  side: string;
  spot: N;
  iv: N;
  greeks_source: string;
  premium_value: N;
  notional: N;
  status: string;
  quote_time: string | null;
  source: string;
  dollar_delta: N;
  dollar_gamma_1pct: N;
  vega_per_vol_point: N;
  theta_per_day: N;
}

export interface RiskReport {
  portfolio: PortfolioMeta;
  status: string;
  pending_symbols?: string[];
  model_unpriced?: Record<string, number>;
  valuation: {
    nav: N;
    cash: N;
    cash_weight: N;
    gross: N;
    net: N;
    base_currency: string;
    positions: ValuedPosition[];
    unvalued: string[];
    status: string;
  };
  pnl: {
    realized_total: N;
    unrealized: Record<string, N>;
    unrealized_total: N;
    unrealized_missing: string[];
    fees: N;
    method: string;
  };
  risk: {
    status: string;
    window: number;
    observations: number;
    covariance_method: string;
    return_basis: string;
    flags: string[];
    covariance: {
      symbols: string[];
      correlation: number[][];
      shrinkage: N;
      condition_number: N;
      psd: boolean;
      repaired: boolean;
    } | null;
    volatility: Metric;
    beta: Metric;
    var: VarRow[];
    assets: Record<string, AssetRisk>;
    risk_contribution: Record<string, number>;
    drawdown: {
      max: Metric;
      current: Metric;
      path: { date: string; drawdown: number }[];
      rolling_window: number;
      basis: string;
    } | null;
    concentration: {
      hhi: N;
      effective_n: N;
      top5: N;
      risk_hhi: N;
      largest: { symbol: string; weight: N } | null;
      largest_risk: { symbol: string; value: N } | null;
    } | null;
  };
  windows: {
    window: number;
    status: string;
    observations: number;
    volatility: N;
    historical_var_95: N;
    parametric_var_95: N;
    historical_var_99: N;
    historical_es_95: N;
    max_drawdown: N;
  }[];
  exposure: {
    taxonomy_version: string;
    dimensions: Record<string, ExposureRow[]>;
    theme_note: string;
    theme_overlap: Record<string, string[]>;
    unclassified: string[];
    market_beta_exposure: N;
    rate_sensitivity_per_100bp: N;
    rate_formula: string;
  };
  stress: {
    factors_available: string[];
    factors_missing: string[];
    observations: number;
    scenarios: Scenario[];
    method_note: string;
  };
  factors: {
    status: string;
    factors: { key: string; label: string; definition: string }[];
    missing_factors: string[];
    exposure: Record<string, number>;
    risk_contribution: Record<string, number>;
    return_contribution_annual: Record<string, number>;
    systematic_volatility: N;
    residual_volatility: N;
    residual_share_of_variance: N;
    vif: Record<string, number>;
    interpretation: string;
    flags: string[];
  };
  budget: {
    label: string;
    limits: Record<string, number | string>;
    checks: BudgetCheck[];
    breaches: number;
    unknown: number;
    utilization: {
      object: string;
      metric: string;
      utilization: N;
      status: string;
    }[];
    note: string;
  };
  options?: {
    status: string;
    positions: OptionRow[];
    by_underlying: Record<string, Record<string, N>>;
    by_expiry: Record<string, Record<string, N>>;
    missing: string[];
    scenario_grid: {
      spot: number[];
      iv: number[];
      pnl: N[][];
      unit: string;
      status: string;
      includes: string;
    } | null;
    surface_shocks: Record<string, N | string> | null;
    note: string;
  };
  data_quality: {
    status: string;
    symbols: {
      symbol: string;
      flags: string[];
      last_close: N;
      last_date: string | null;
      source: string;
      excluded: string | null;
    }[];
    unvalued: string[];
    unsupported: string[];
    fetch_failures: Record<string, string>;
    note: string;
  };
  governance: {
    engine_version: string;
    calibration: string;
    computed_at: string;
    data_as_of: string | null;
    taxonomy_version: string;
    input_version: string;
    sources: string[];
    no_execution: string;
    risk_config: Record<string, unknown>;
    budget_config: Record<string, unknown>;
  };
}

export interface ComparisonRow {
  metric: string;
  before: N;
  after: N;
  difference: N;
}

export interface WhatIfResult {
  edits: { edit: Record<string, unknown>; status: string; reason?: string }[];
  applied: number;
  comparison: {
    rows: ComparisonRow[];
    sector_risk: Record<string, unknown>[];
    theme_exposure: Record<string, unknown>[];
    stress: Record<string, unknown>[];
  };
  positions_after: { symbol: string; quantity: number; asset_type?: string }[];
  original_untouched: boolean;
  note: string;
  translations?: Record<string, unknown>[];
  strategy_alignment?: {
    before: Record<string, N>;
    after: Record<string, N>;
    difference: Record<string, N>;
  };
  options_exposure?: Record<string, Record<string, N>>;
}

export interface OptimizeResult {
  method: string;
  result: {
    status: string;
    flags: string[];
    violations: string[];
    weights: Record<string, number>;
    cash: N;
    changes: Record<string, number>;
    before: Record<string, unknown>;
    after: Record<string, unknown>;
    solver: Record<string, unknown>;
  };
  sensitivity: Record<string, unknown> | null;
  expected_returns: { source: string; formula: string; note: string };
  note: string;
  simulation_only: string;
}

export interface Signal {
  id: string;
  instrument: string;
  strategy: string;
  family: string;
  direction: string;
  strength: N;
  score: N;
  confidence: N;
  horizon: string;
  data_time: string | null;
  model_version: string;
  validity: string;
  explanation: string;
  flags: string[];
  kind: string;
}

export interface Conflict {
  type: string;
  code: string;
  strategies: string[];
  reason: string;
  severity: string;
  handling: string;
  severe?: boolean;
}

export interface Sizing {
  symbol: string;
  status: string;
  model_target_weight: N;
  current_weight: N;
  risk_allowed_weight: N;
  suggested_weight: N;
  suggested_change: N;
  conflict_scale: N;
  binding_constraints: {
    object: string;
    metric: string;
    value: N;
    limit: N;
    status: string;
    lower_bound: boolean;
  }[];
  marginal_risk: Record<string, unknown>;
  explanation: string[];
  corr_to_book: N;
  cta_signal: string;
}

export interface Instrument {
  symbol: string;
  sector: string;
  themes: string[];
  signals: Signal[];
  consensus: {
    long_term_trend: { direction: string; strong?: boolean; signals: string[] };
    short_term_trend: {
      direction: string;
      against: string[];
      not_confirming: string[];
    };
    options_confirmation: string;
    fundamental_valuation: string;
    overall_alignment: string;
    signal_agreement: {
      rows: {
        signal: string;
        horizon: string;
        direction: string;
        relation_to_long_term: string;
      }[];
      agreeing_share: N;
      note: string;
    };
    signal_conflict: string[];
    time_horizon_conflict: boolean;
    signal_freshness: {
      signal: string;
      validity: string;
      data_time: string | null;
      flags: string[];
    }[];
    data_quality_warnings: string[];
    stale: string[];
    unknown: string[];
  };
  conflicts: Conflict[];
  sizing: Sizing | null;
}

export interface Plan {
  name: string;
  description: string;
  recommended: boolean;
  weight_changes: Record<string, number>;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
  difference: Record<string, N>;
  breaches_after: { object: string; metric: string; value: N; limit: N }[];
}

export interface Suggestion {
  symbol: string;
  action: string;
  suggested_change: N;
  suggested_weight: N;
  conflicts: string[];
  why: string[];
  trace: {
    signals: {
      id: string;
      direction: string;
      validity: string;
      data_time: string | null;
      model_version: string;
    }[];
    [k: string]: unknown;
  };
}

export interface CoordinationOverview {
  version: string;
  computed_at: string;
  data_as_of: string | null;
  status: string;
  portfolio: PortfolioMeta;
  regime: {
    regime: string;
    source: string;
    cta_regime: string | null;
    composite: N;
    vol_percentile: N;
    date: string | null;
    rule: string;
    override?: boolean;
    limit_changes: { limit: string; before: N; after: N }[];
    checks: { code: string; message: string }[];
    stress_frequency: string;
  };
  current_risk: {
    summary: Record<string, unknown>;
    risk_contribution: Record<string, number>;
    sector_risk: Record<string, number>;
    theme_exposure: Record<string, number>;
    checks: {
      object: string;
      metric: string;
      value: N;
      limit: N;
      status: string;
    }[];
    utilization: {
      object: string;
      metric: string;
      utilization: N;
      status: string;
    }[];
    breaches: number;
  };
  instruments: Instrument[];
  sizing_order: string[];
  plans: Plan[];
  diversifiers: {
    symbol: string;
    sector: string;
    volatility_change_per_1pct: N;
    corr_to_book: N;
    creates_breach: string[];
  }[];
  suggestions: Suggestion[];
  risk_adjustments: BudgetCheck[];
  config: Record<string, string>;
  note: string;
  no_execution: string;
  collecting: Record<string, string[]>;
  fetch_errors: Record<string, string>;
  universe: string[];
  detail_symbols: string[];
}

export type Edit = Record<string, string | number | boolean>;

const pid = (id: string) => encodeURIComponent(id);

export const portfolioRiskApi = {
  config: (o?: RequestOptions) =>
    get<Record<string, unknown>>("/portfolio-risk/config", o),
  portfolios: (o?: RequestOptions) =>
    get<{ portfolios: PortfolioMeta[]; storage: string }>(
      "/portfolio-risk/portfolios",
      o,
    ),
  create: (body: Record<string, unknown>, o?: RequestOptions) =>
    post<Record<string, unknown>>("/portfolio-risk/portfolios", body, o),
  report: (
    id: string,
    refresh = false,
    o?: RequestOptions,
  ): Promise<Envelope<RiskReport>> =>
    get<RiskReport>(`/portfolio-risk/report/${pid(id)}`, {
      timeoutMs: TIMEOUT_MS,
      ...o,
      query: refresh ? { refresh: "true" } : undefined,
    }),
  whatif: (id: string, edits: Edit[], o?: RequestOptions) =>
    post<WhatIfResult>(
      `/portfolio-risk/whatif/${pid(id)}`,
      { edits },
      { timeoutMs: TIMEOUT_MS, ...o },
    ),
  stress: (id: string, body: Record<string, unknown>, o?: RequestOptions) =>
    post<{ scenario: Scenario }>(`/portfolio-risk/stress/${pid(id)}`, body, {
      timeoutMs: TIMEOUT_MS,
      ...o,
    }),
  optimize: (id: string, body: Record<string, unknown>, o?: RequestOptions) =>
    post<OptimizeResult>(`/portfolio-risk/optimize/${pid(id)}`, body, {
      timeoutMs: TIMEOUT_MS,
      ...o,
    }),
};

export interface OverviewQuery {
  symbols?: string;
  detail?: string;
  regime?: string;
  refresh?: boolean;
}

export const coordinationApi = {
  overview: (
    id: string,
    q: OverviewQuery,
    o?: RequestOptions,
  ): Promise<Envelope<CoordinationOverview>> =>
    get<CoordinationOverview>(`/coordination/overview/${pid(id)}`, {
      timeoutMs: TIMEOUT_MS,
      ...o,
      query: {
        symbols: q.symbols || undefined,
        detail: q.detail || undefined,
        regime: q.regime || undefined,
        refresh: q.refresh ? "true" : undefined,
      },
    }),
  whatif: (id: string, edits: Edit[], o?: RequestOptions) =>
    post<WhatIfResult>(
      `/coordination/whatif/${pid(id)}`,
      { edits },
      { timeoutMs: TIMEOUT_MS, ...o },
    ),
};
