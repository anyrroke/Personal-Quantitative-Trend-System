import { get, type RequestOptions } from "./client";
import type { Envelope } from "./types";

/** dcf-input-v1 + Phase 6: valuation of any US stock from its SEC filings (UNVERIFIED). */
export interface ValAssumption {
  name: string;
  base: number | null;
  bear: number | null;
  bull: number | null;
  formula: string;
  inputs: Record<string, unknown>;
}

export interface ValQuote {
  value: number | null;
  date: string;
  source: string;
}

export interface ValFinancialRow {
  period: string;
  period_end: string;
  filed_at: string | null;
  [field: string]: number | string | null;
}

export interface ValInputs {
  rule_version: string;
  calibration: string;
  company: {
    symbol: string;
    name: string | null;
    cik: string | null;
    sic: string | null;
    industry: string | null;
  };
  fetched_at: string;
  sources: string[];
  notes: string[];
  applicable: boolean;
  reasons: string[];
  input_flags: string[];
  assumptions: ValAssumption[];
  market: {
    price: ValQuote | null;
    price_1y_ago: ValQuote | null;
    risk_free: ValQuote | null;
    beta: ValQuote | null;
  };
  financials: ValFinancialRow[];
  fundamentals: ValFundamentals | null;
  crosscheck: ValCrossCheck | null;
}

export interface ValCheckItem {
  item: string;
  primary: number | null;
  primary_source: string;
  other: number | null;
  other_source: string | null;
  difference: number | null;
  status: "OK" | "DISAGREE" | "NOT_CHECKED";
  note: string;
}

export interface ValCrossCheck {
  rule_version: string;
  threshold: number;
  blocking: boolean;
  items: ValCheckItem[];
}

export interface StreetMethod {
  name: string;
  value: number | null;
  low: number | null;
  high: number | null;
  confidence: "HIGH" | "MEDIUM" | "LOW";
  formula: string;
  inputs: Record<string, unknown>;
  reason: string | null;
}

export interface StreetValuation {
  rule_version: string;
  band: number;
  methods: StreetMethod[];
  price: number | null;
  central: number | null;
  low: number | null;
  high: number | null;
  verdict: string;
  indicators: Record<string, unknown>;
  flags: string[];
}

export interface ValAnchor {
  name: string;
  per_share: number | null;
  formula: string;
  inputs: Record<string, number | null>;
  reason: string | null;
}

export interface ValFundamentals {
  rule_version: string;
  price: number | null;
  shares: number | null;
  shares_source: string | null;
  anchors: ValAnchor[];
  growth_premium: number | null;
  implied_growth: number | null;
  implied_growth_formula: string;
  trend: Record<string, number | string | null>[];
  flags: string[];
}

export interface ValReport {
  scenarios: { name: string; fair_value: number | null; status: string }[];
  fair_value: number | null;
  margin_of_safety: number | null;
  valuation_status: string;
  data_status: string;
  wacc: number | null;
  terminal_growth: number | null;
  valuation_score: number | null;
  confidence: number | null;
  current_price: number | null;
  scenario_reasons: Record<string, string[]>;
}

export interface StockValuation {
  report: ValReport | null;
  inputs: ValInputs;
  street?: StreetValuation | null;
}

export const valuationApi = {
  stock: (
    symbol: string,
    opts?: RequestOptions,
  ): Promise<Envelope<StockValuation>> =>
    get<StockValuation>(`/valuation/${encodeURIComponent(symbol)}`, opts),
};
