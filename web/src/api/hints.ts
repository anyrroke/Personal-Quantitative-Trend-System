// Stock search + BUY / SELL research hints (hint-v1). Research only: never an instruction.
import { get, type RequestOptions } from "./client";
import type { Envelope } from "./types";

export interface SearchHit {
  ticker: string;
  name: string | null;
  cik: string | null;
  in_watchlist: boolean;
  instrument_ref: string; // seed id ("7") or "adhoc:TICKER"
  match: "EXACT" | "PREFIX" | "NAME";
}

export interface SearchOut {
  query: string;
  results: SearchHit[];
  flags: string[];
  ticker_map_as_of?: string | null;
}

export type HintCode = "BUY_WATCH" | "LEAN_BUY" | "NEUTRAL" | "LEAN_SELL" | "SELL_WATCH" | "INSUFFICIENT_DATA";

export interface HintComponent {
  name: "V" | "M" | "O" | "N" | "R";
  label: string;
  x: number;
  confidence: number;
  weight: number;
  raw: unknown;
  source: string;
  as_of: string | null;
}

export interface HintOut {
  hint: HintCode;
  hint_label: string;
  score: number | null;
  coverage: number;
  components: HintComponent[];
  reasons: string[];
  blocked_by: string[];
  invalidation: string[];
  flags: string[];
  rule_version: string;
  status: string;
  note: string;
  instrument: { ref: string; symbol: string; name: string | null; adhoc: boolean };
  missing_components: string[];
}

export const hintsApi = {
  search: (q: string, opts?: RequestOptions): Promise<Envelope<SearchOut>> =>
    get<SearchOut>("/search/instruments", { ...opts, query: { q, limit: 20 } }),
  hint: (ref: string, opts?: RequestOptions): Promise<Envelope<HintOut>> =>
    get<HintOut>(`/hints/${encodeURIComponent(ref)}`, opts),
};
