// One-page stock view (edge-v1): options edge, FINRA short data, first-hand news.
// Research only (UNVERIFIED_SIGNAL, NO_ADVICE): never an instruction.
import { get, type RequestOptions } from "./client";
import type { Envelope } from "./types";

type N = number | null;

export interface RichIvRow {
  contract: string;
  type: "CALL" | "PUT";
  expiry: string;
  days: number;
  strike: number;
  iv: number;
  fair_iv: N;
  residual: N;
  smile_z: N;
  iv_over_iv30: N;
  iv_over_rv20: N;
  liquid: boolean;
  flags: string[];
}

export type SellPutVerdict = "WIN_RATE_HIGHER" | "WIN_RATE_LOWER" | "NEUTRAL" | "NO_CALL";

export interface SellPutRow {
  contract: string;
  expiry: string;
  days: number;
  strike: number;
  premium: N;
  break_even: N;
  iv: N;
  forecast_vol: N;
  p_iv: N;
  p_rv: N;
  edge: N;
  ev_per_contract: N;
  return_on_capital: N;
  annualized_yield: N;
  verdict: SellPutVerdict;
  reasons: string[];
}

export interface DeepOtmCall {
  contract: string;
  expiry: string;
  days: number;
  strike: number;
  otm_pct: number;
  delta: N;
  iv: N;
  smile_z: N;
  volume: N;
  open_interest: N;
  volume_oi: N;
  premium_traded: N;
  flags: string[];
}

export interface OptionsEdge {
  symbol: string;
  as_of: string;
  provider: string;
  data_flags: string[];
  rule_version: string;
  flags: string[];
  summary: {
    spot: N;
    iv30: N;
    atm_iv_30d_expiry: N;
    put25_iv: N;
    call25_iv: N;
    expiry_30d: string | null;
    rv20: N;
    rv60: N;
    iv30_over_rv20: N;
    iv30_rank: N;
    iv30_percentile: N;
    iv_history_sessions: number;
    iv_history_status: string;
    earnings: string | null;
  };
  iv_rich: { contracts_checked: number; rich: RichIvRow[]; rich_vs_rv: number };
  sell_put: { verdict_counts: Partial<Record<SellPutVerdict, number>>; best: SellPutRow[] };
  deep_otm_calls: { count: number; speculation: DeepOtmCall[]; overpriced: DeepOtmCall[]; top_premium: DeepOtmCall[] };
  inputs: {
    spot_source: string;
    risk_free_rate: number;
    rate_basis: string;
    expiries: string[];
    contracts: number;
    daily_closes: number;
    earnings_next: string | null;
    earnings_typical_move: N;
    earnings_history_n: number;
    earnings_source: string;
    quote_check?: { contracts: number; iv_dropped_no_quote: number; iv_dropped_below_1pct: number; share_dropped: number; chain_quotes_missing: boolean };
  };
  errors: Record<string, string>;
}

export interface ShortData {
  flags: string[];
  errors: Record<string, string>;
  daily?: { day: string; short_volume: number; total_volume: number; short_ratio: N }[];
  short_ratio_last?: N;
  short_ratio_avg20?: N;
  short_interest?: {
    settlement_date: string;
    symbol: string;
    short_interest: number;
    previous_short_interest: N;
    change_pct: N;
    avg_daily_volume: N;
    days_to_cover: N;
    market: string | null;
  }[];
}

export interface NewsRow {
  published_at: string | null;
  headline: string;
  url: string | null;
  topics: string[];
}

export interface FirstNews {
  errors: Record<string, string>;
  sec?: NewsRow[];
  prnewswire?: NewsRow[];
}

export type Section<T> = T | { error: string };

/** First fetch still running (the request waits ~7 s); poll again. */
export interface StockPageCollecting {
  symbol: string;
  collecting: true;
  note: string;
}

export const isCollecting = (d: StockPageOut | StockPageCollecting | null): d is StockPageCollecting =>
  d !== null && (d as StockPageCollecting).collecting === true;

export interface StockPageOut {
  symbol: string;
  generated_at: string;
  cached: boolean;
  age_seconds: number;
  iv_archive: string | null;
  iv_history_sessions: number;
  flags: string[];
  note: string;
  options_edge: Section<OptionsEdge>;
  short: Section<ShortData>;
  news: Section<FirstNews>;
}

export function sectionError<T extends object>(s: Section<T> | undefined): string | null {
  if (!s) return "missing";
  return "error" in s && typeof (s as { error: unknown }).error === "string" ? (s as { error: string }).error : null;
}

// the server answers within ~7 s (COLLECTING while the first fetch runs)
const PAGE_TIMEOUT_MS = 15_000;
export const POLL_MS = 3_000;

export const stockPageApi = {
  page: (symbol: string, refresh = false, opts?: RequestOptions): Promise<Envelope<StockPageOut | StockPageCollecting>> =>
    get<StockPageOut | StockPageCollecting>(`/stock-page/${encodeURIComponent(symbol)}`, {
      timeoutMs: PAGE_TIMEOUT_MS,
      ...opts,
      query: refresh ? { refresh: "true" } : undefined,
    }),
};
