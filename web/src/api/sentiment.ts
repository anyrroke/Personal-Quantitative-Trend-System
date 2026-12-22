// Market sentiment: VIX and the self-built fear & greed index (fear-greed-v1).
// Research only: UNVERIFIED, never an order.
import { get, type RequestOptions } from "./client";
import type { Envelope } from "./types";

export interface FgComponent {
  key: string;
  label: string;
  source: string;
  proxy: boolean;
  status: "OK" | "STALE" | "INSUFFICIENT_DATA" | "NO_DATA";
  score: number | null;
  value?: number | null;
  percentile?: number;
  as_of?: string | null;
  observations?: number;
}

export interface FearGreed {
  status: "OK" | "INSUFFICIENT_DATA";
  score: number | null;
  band?: string;
  components_used?: number;
  as_of?: string;
  rule_version: string;
  status_note: string;
  components: FgComponent[];
  history: { date: string; score: number; components_used: number }[];
}

export interface VixOut {
  status: "OK" | "NO_DATA";
  value?: number;
  value_source?: "quote" | "official_close";
  level?: string;
  percentile_1y?: number | null;
  quote?: { last: number; prev_close: number | null; time?: string; source?: string } | null;
  official_close?: { date: string; close: number } | null;
  term_structure?: {
    vix_vix3m?: { ratio: number; state: string; date: string };
    vix9d_vix?: { ratio: number; date: string };
  };
  related?: Record<string, { date: string; close: number }>;
  history?: { date: string; close: number }[];
  flags: string[];
}

export interface SentimentOut {
  vix: VixOut;
  fear_greed: FearGreed;
  unavailable: string[];
  generated_at: string;
}

export const sentimentApi = {
  get: (opts?: RequestOptions): Promise<Envelope<SentimentOut>> =>
    get<SentimentOut>("/market/sentiment", opts),
};
