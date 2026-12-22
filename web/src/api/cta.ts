// CTA-1 trend following (cta-v1): GET /cta/overview, /cta/signal/{symbol}, /cta/portfolio,
// /cta/backtest, /cta/config. Every number is computed by the server; this file only types it.
import { get, type RequestOptions } from "./client";
import type { Envelope } from "./types";

export const CTA_COLLECTING = "CTA_COLLECTING";
export const CTA_TIMEFRAMES = ["1d", "4h", "1h", "30m", "15m"] as const;
export const CTA_SORTS = [
  "trend_score",
  "momentum",
  "strength",
  "confidence",
  "volatility",
  "symbol",
] as const;
export type CtaSort = (typeof CTA_SORTS)[number];
export type Direction = "LONG" | "SHORT" | "NEUTRAL";
export type Regime = "TRENDING" | "RANGING" | "HIGH_VOLATILITY" | "TRANSITION";
type N = number | null;

export interface Position {
  weight: number;
  shares: number;
  notional: number;
  risk_to_stop: number;
  binding: string;
  components: Record<string, number | string | null>;
}

export interface References {
  entry?: N;
  entry_trigger?: N;
  entry_trigger_long?: N;
  entry_trigger_short?: N;
  exit?: N;
  stop?: N;
  basis: string;
}

export interface CtaRow {
  symbol: string;
  sector: string;
  is_index: boolean;
  date: string;
  close: number;
  trend_score: N;
  composite: N;
  direction: Direction;
  strength: N;
  strength_label: string | null;
  confidence: number;
  confidence_label: string;
  regime: Regime | null;
  momentum: N;
  momentum_lookbacks: Record<string, N>;
  moving_average: N;
  breakout: N;
  breakout_strength: N;
  recent_breakouts: { system: string; event: string; bars_ago: number }[];
  vol_trend: N;
  multi_timeframe: N;
  long_term: N;
  short_term: N;
  timeframes: Record<string, N>;
  atr_pct: N;
  hv20: N;
  hv60: N;
  ewma_vol: N;
  sizing_vol: N;
  vol_percentile: N;
  references: References;
  position: Position;
  action: { action: string; note: string; [k: string]: unknown };
  flags: string[];
  selected_timeframe_score?: N;
}

export interface FailedRow {
  symbol: string;
  error: string;
  detail: string | null;
  sector: string;
}

export interface CtaOverview {
  version: string;
  params_hash: string;
  rows: CtaRow[];
  failed: FailedRow[];
  regime_counts: Record<string, number>;
  direction_counts: Record<string, number>;
  indexes: CtaRow[];
  breakouts: {
    symbol: string;
    system: string;
    event: string;
    bars_ago: number;
  }[];
  momentum_ranking: {
    symbol: string;
    momentum: N;
    lookbacks: Record<string, N>;
  }[];
  filters: Record<string, unknown>;
  sectors: string[];
  collecting?: string[];
}

export interface Explain {
  [k: string]: unknown;
}

export interface CtaSignal extends CtaRow {
  explanation: {
    momentum: Explain;
    moving_average: Explain;
    breakout: Explain;
    vol_trend: Explain;
    regime: Explain;
    multi_timeframe: Explain;
    ensemble: {
      contributions: Record<
        string,
        {
          score: number;
          weight: number;
          base_weight: number;
          correlation_penalty: number;
          contribution: number;
        }
      >;
      missing_families?: string[];
      correlation?: Record<string, Record<string, N>>;
    };
  };
  chart: {
    date: string;
    open: number;
    high: number;
    low: number;
    close: number;
    composite: N;
    regime: string | null;
  }[];
  data_quality: Record<string, Record<string, unknown>>;
  errors: Record<string, string>;
  config: { version: string; params_hash: string; [k: string]: unknown };
  error?: string;
  detail?: string | null;
}

export interface CtaPortfolio {
  version: string;
  positions: {
    symbol: string;
    sector: string;
    direction: Direction;
    weight: number;
    weight_after_caps: number;
    binding: string;
    trend_score: N;
    regime: string | null;
  }[];
  caps_scale: number;
  equity: number;
  risk: {
    gross: number;
    net: number;
    long: number;
    short: number;
    sectors: Record<string, { gross: number; net: number }>;
    max_weight: number;
    hhi: number;
    heat: N;
    correlation: Record<string, Record<string, N>>;
    portfolio_vol: N;
    risk_contribution: Record<string, N>;
    vol_target_scale: N;
    drawdown: { current: N; max: N } | null;
    breaches: Record<string, unknown>[];
    [k: string]: unknown;
  };
  failed: string[];
  collecting?: string[];
}

export interface BtSummary {
  cagr: N;
  sharpe: N;
  sortino: N;
  calmar: N;
  max_drawdown: N;
  volatility: N;
  win_rate: N;
  profit_factor: N;
  avg_holding_sessions: N;
  turnover: N;
  exposure: N;
  time_in_market: N;
  trades: number;
  costs_paid?: number;
  stop_exits?: number;
  gap_stop_exits?: number;
  vol_matched: { k: N; cagr: N; max_drawdown: N; capped?: boolean };
  [k: string]: unknown;
}

export interface CtaBacktest {
  version: string;
  symbols: string[];
  summaries: Record<string, BtSummary>;
  comparison: Record<string, unknown>[];
  curves: Record<string, { date: string; equity: number }[]>;
  walk_forward?: {
    windows: {
      train: [string, string];
      test: [string, string];
      chosen: Record<string, unknown>;
      test_summary: BtSummary;
      default_params_test_summary: BtSummary;
    }[];
    parameter_choice_stability: number;
    [k: string]: unknown;
  };
  sensitivity?: {
    points: ({ params: Record<string, unknown> } & BtSummary)[];
    stability: string;
    rule: string;
    [k: string]: unknown;
  };
  costs: Record<string, unknown>;
  data: Record<
    string,
    { first: string; last: string; bars: number; flags: string[] }
  >;
  failed?: string[];
  running?: boolean;
  collecting?: string[];
}

export interface OverviewQuery {
  symbols?: string;
  sector?: string;
  timeframe?: string;
  direction?: string;
  sort?: CtaSort;
  equity?: number;
  refresh?: boolean;
}

const TIMEOUT_MS = 30_000;
const q = (
  o: Record<string, unknown>,
): Record<string, string | number | undefined> =>
  Object.fromEntries(
    Object.entries(o)
      .filter(
        ([, v]) => v !== undefined && v !== null && v !== "" && v !== false,
      )
      .map(([k, v]) => [
        k,
        typeof v === "boolean" ? "true" : (v as string | number),
      ]),
  );

export const ctaApi = {
  overview: (
    o: OverviewQuery,
    opts?: RequestOptions,
  ): Promise<Envelope<CtaOverview>> =>
    get<CtaOverview>("/cta/overview", {
      timeoutMs: TIMEOUT_MS,
      ...opts,
      query: q({ ...o }),
    }),
  signal: (
    symbol: string,
    equity?: number,
    opts?: RequestOptions,
  ): Promise<Envelope<CtaSignal>> =>
    get<CtaSignal>(`/cta/signal/${encodeURIComponent(symbol)}`, {
      timeoutMs: TIMEOUT_MS,
      ...opts,
      query: q({ equity }),
    }),
  portfolio: (
    symbols?: string,
    equity?: number,
    opts?: RequestOptions,
  ): Promise<Envelope<CtaPortfolio>> =>
    get<CtaPortfolio>("/cta/portfolio", {
      timeoutMs: TIMEOUT_MS,
      ...opts,
      query: q({ symbols, equity }),
    }),
  backtest: (
    symbols: string,
    start?: string,
    walkForward = true,
    opts?: RequestOptions,
  ): Promise<Envelope<CtaBacktest>> =>
    get<CtaBacktest>("/cta/backtest", {
      timeoutMs: 60_000,
      ...opts,
      query: {
        ...q({ symbols, start }),
        walk_forward: walkForward ? "true" : "false",
        sensitivity: walkForward ? "true" : "false",
      },
    }),
};
