// Deep OTM scanner (otm-scan-v1): GET /options/otm-scan/{symbol} and its contract detail.
// Every number is computed by the server's deterministic engine; this file only types it.
import { get, type RequestOptions } from "./client";
import type { Envelope } from "./types";

export const OTM_CLASSES = [
  "NEAR_ATM",
  "OTM",
  "DEEP_OTM",
  "VERY_DEEP_OTM",
  "EXTREME_OTM",
  "ITM",
  "DEEP_ITM",
  "VERY_DEEP_ITM",
  "EXTREME_ITM",
  "UNCLASSIFIED",
] as const;
export type OtmClass = (typeof OTM_CLASSES)[number];
export const OTM_SORTS = [
  "premium",
  "delta",
  "volume",
  "otm",
  "iv",
  "dte",
  "vol_oi",
] as const;
export type OtmSort = (typeof OTM_SORTS)[number];

export interface OtmRisk {
  side: string;
  max_loss_per_contract: number | null;
  breakeven: number | null;
  breakeven_distance_pct: number | null;
  move_to_itm_pct: number | null;
  spread_pct: number | null;
  liquidity_risk: "LOW" | "MEDIUM" | "HIGH";
  liquidity_reasons: string[];
  delta: number | null;
  iv: number | null;
  dte: number;
  note: string;
}

export interface OtmRow {
  symbol: string;
  contract: string;
  option_type: "CALL" | "PUT";
  strike: number;
  expiration: string;
  spot: number;
  bid: number | null;
  ask: number | null;
  mid: number | null;
  last: number | null;
  prev_close: number | null;
  delta: number | null;
  gamma: number | null;
  theta: number | null;
  vega: number | null;
  iv: number | null;
  greeks_basis: string;
  model_delta: number | null;
  price_state: "ITM" | "ATM" | "OTM";
  otm_pct: number;
  moneyness: number;
  delta_class: string;
  classification: OtmClass;
  classification_confidence: "HIGH" | "MEDIUM" | "LOW";
  dte: number;
  dte_bucket: string;
  open_interest: number | null;
  volume: number | null;
  volume_oi: number | null;
  multiplier: number;
  unit_price: number | null;
  unit_price_basis: string | null;
  day_premium: number | null;
  single_trade_premium: number | null;
  risk: OtmRisk;
  activity: "NORMAL" | "UNUSUAL" | "LARGE";
  tags: string[];
  signals: string[];
  not_evaluated: string[];
  direction: string;
  multi_leg_partners: string[];
  data_source: string;
  data_timestamp: string | null;
  quote_timestamp: string | null;
  quality: string;
  flags: string[];
}

export interface OtmCluster {
  kind: "STRIKE_CLUSTER" | "CONSECUTIVE_STRIKES";
  type: "CALL" | "PUT";
  expiration?: string;
  strikes: number[];
  contracts: string[];
}

export interface OtmScanOut {
  symbol: string;
  version?: string;
  provider?: string;
  spot?: number | null;
  spot_source?: string;
  spot_at?: string | null;
  chain_at?: string | null;
  newest_trade_at?: string | null;
  session?: string;
  counts?: {
    contracts: number;
    expired_excluded: number;
    matched: number;
    by_class: Record<string, number>;
    invalid: number;
    with_signals: number;
  };
  rows: OtmRow[];
  total: number;
  clusters?: OtmCluster[];
  history_sessions?: number;
  history_rules?: string;
  history_persistent?: boolean;
  field_availability?: Record<string, string>;
  flags?: string[];
  errors?: Record<string, string>;
  error?: "DATA_SOURCE_UNAVAILABLE" | "NO_DATA";
  detail?: string | null;
  collecting?: boolean;
  note?: string;
}

export interface OtmDetail extends OtmRow {
  iv_history: {
    session: string;
    iv: number | null;
    volume: number | null;
    open_interest: number | null;
  }[];
  iv_history_note: string | null;
  multi_leg_note: string | null;
  spot_source: string;
  spot_at: string | null;
  provider: string;
  field_availability: Record<string, string>;
  version: string;
}

export interface OtmQuery {
  option_type?: "CALL" | "PUT";
  classes?: OtmClass[];
  delta_min?: number;
  delta_max?: number;
  dte_min?: number;
  dte_max?: number;
  iv_min?: number;
  iv_max?: number;
  min_premium?: number;
  min_vol_oi?: number;
  signals_only?: boolean;
  sort?: OtmSort;
  ascending?: boolean;
  limit?: number;
  refresh?: boolean;
}

export const OTM_COLLECTING = "OTM_SCAN_COLLECTING";
const TIMEOUT_MS = 20_000;

function toQuery(q: OtmQuery): Record<string, string | number | undefined> {
  return {
    option_type: q.option_type,
    classes: q.classes && q.classes.length ? q.classes.join(",") : undefined,
    delta_min: q.delta_min,
    delta_max: q.delta_max,
    dte_min: q.dte_min,
    dte_max: q.dte_max,
    iv_min: q.iv_min,
    iv_max: q.iv_max,
    min_premium: q.min_premium,
    min_vol_oi: q.min_vol_oi,
    signals_only: q.signals_only ? "true" : undefined,
    sort: q.sort,
    ascending: q.ascending ? "true" : undefined,
    limit: q.limit,
    refresh: q.refresh ? "true" : undefined,
  };
}

export const otmApi = {
  scan: (
    symbol: string,
    q: OtmQuery = {},
    opts?: RequestOptions,
  ): Promise<Envelope<OtmScanOut>> =>
    get<OtmScanOut>(`/options/otm-scan/${encodeURIComponent(symbol)}`, {
      timeoutMs: TIMEOUT_MS,
      ...opts,
      query: toQuery(q),
    }),
  contract: (
    symbol: string,
    contract: string,
    opts?: RequestOptions,
  ): Promise<Envelope<OtmDetail>> =>
    get<OtmDetail>(
      `/options/otm-scan/${encodeURIComponent(symbol)}/contract/${encodeURIComponent(contract)}`,
      { timeoutMs: TIMEOUT_MS, ...opts },
    ),
};
