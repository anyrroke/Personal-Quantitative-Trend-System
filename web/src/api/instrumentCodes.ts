// Search by code (stocks, ETFs, indices, futures, single option contracts, crypto pairs) and
// the quote page of a derivative / index code. Vendor (Yahoo) data: unofficial, delayed.
import { get, type RequestOptions } from "./client";
import type { Envelope } from "./types";

type N = number | null;

export type CodeKind =
  "STOCK" | "ETF" | "FUND" | "INDEX" | "FUTURE" | "OPTION" | "CRYPTO" | "FX";

export interface CodeHit {
  ticker: string;
  name: string | null;
  kind: CodeKind;
  kind_label: string;
  instrument_ref: string; // adhoc:VOO | option:NVDA261231C00150000 | future:ES=F | index:^VIX
  page: "stock" | "instrument";
  verified: boolean;
  details: Record<string, unknown>;
  match: "CODE" | "NAME";
  source?: "yahoo_market" | "ibkr"; // ibkr = IBKR contract search (symbol or company name)
}

export interface CodeSearchOut {
  query: string;
  results: CodeHit[];
  flags: string[];
}

export interface HistoryStats {
  last_close: N;
  last_close_date: string | null;
  change_1d: N;
  change_1m: N;
  change_3m: N;
  change_1y: N;
  high_52w: N;
  low_52w: N;
  rv20: N;
  rv60: N;
  closes_60: [string, number][];
}

export interface VendorQuote {
  lastPrice?: N;
  open?: N;
  dayHigh?: N;
  dayLow?: N;
  lastVolume?: N;
  previousClose?: N;
  currency?: string | null;
  exchange?: string | null;
}

export interface OptionContractRow {
  symbol: string;
  type: "CALL" | "PUT";
  expiry: string;
  days: number;
  strike: number;
  bid: N;
  ask: N;
  last: N;
  mid: N;
  volume: N;
  open_interest: N;
  iv: N;
  moneyness: N;
  liquidity_issues: string[];
  greeks: {
    price: number;
    delta: number;
    gamma: number;
    theta: number;
    vega: number;
    rho: number;
  } | null;
  greeks_basis: string;
}

export interface InstrumentQuote extends Partial<CodeHit> {
  ref: string;
  as_of?: string;
  error?: string;
  code?: string;
  quote?: VendorQuote;
  history?: HistoryStats;
  contract?:
    | OptionContractRow
    | {
        front_month_of: string | null;
        contract: string | null;
        expires: string | null;
        note: string;
      };
  options_hint?: string | null;
  underlying?: string;
  underlying_quote?: VendorQuote;
  underlying_history?: Partial<HistoryStats>;
  iv_check?: {
    fair_iv: N;
    residual: N;
    smile_z: N;
    iv_over_rv20: N;
    liquid: boolean;
    flags: string[];
  } | null;
  sell_put?: {
    p_iv: N;
    p_rv: N;
    edge: N;
    ev_per_contract: N;
    break_even: N;
    forecast_vol: N;
    annualized_yield: N;
    verdict: "WIN_RATE_HIGHER" | "WIN_RATE_LOWER" | "NEUTRAL" | "NO_CALL";
    reasons: string[];
  };
  deep_otm?: {
    otm_pct: number;
    delta: N;
    volume_oi: N;
    premium_traded: N;
    flags: string[];
  } | null;
  earnings_next?: string | null;
  rate_basis?: string;
  rule_version?: string;
  flags?: string[];
  quote_check?: {
    contracts: number;
    share_dropped: number;
    chain_quotes_missing: boolean;
  };
  errors?: Record<string, string>;
}

export const isOptionRow = (
  c: InstrumentQuote["contract"],
): c is OptionContractRow =>
  !!c && (c as OptionContractRow).strike !== undefined;

export const codesApi = {
  search: (
    q: string,
    opts?: RequestOptions,
  ): Promise<Envelope<CodeSearchOut>> =>
    get<CodeSearchOut>("/search/codes", { ...opts, query: { q } }),
  quote: (
    ref: string,
    opts?: RequestOptions,
  ): Promise<Envelope<InstrumentQuote>> =>
    get<InstrumentQuote>("/instrument-quote", { ...opts, query: { ref } }),
};
