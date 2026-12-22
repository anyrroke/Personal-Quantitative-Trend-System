import { get, type RequestOptions } from "./client";
import type { Envelope } from "./types";

/** broker-data-v1: any US stock / ETF / index, fetched on demand (Longbridge → IBKR → Yahoo). */
export interface Attempt {
  source: string;
  status: "OK" | "NO_DATA" | "ERROR" | "TIMEOUT";
  detail: string | null;
}

export interface Section<T> {
  source: string | null;
  data: T | null;
  attempts: Attempt[];
  reason?: string;
}

export interface BrokerQuote {
  last: number | null;
  prev_close: number | null;
  open?: number | null;
  high?: number | null;
  low?: number | null;
  bid: number | null;
  ask: number | null;
  volume?: number | null;
  change_pct?: number | null;
  vendor_symbol?: string;
  exchange?: string | null;
  feed: string | null;
  entitlement?: string | null;
  timestamp: string | null;
  timestamp_basis?: string | null;
}

export interface BrokerBar {
  t: string | null;
  o: number | null;
  h: number | null;
  l: number | null;
  c: number | null;
  v: number | null;
}

export interface BrokerOverview {
  rule_version: string;
  symbol: string;
  kind: "STOCK" | "INDEX";
  as_of: string;
  quote: Section<BrokerQuote>;
  bars_1d: Section<BrokerBar[]>;
  bars_1h: Section<BrokerBar[]>;
  options: Section<string[]>;
  unavailable: string[];
}

export const brokerApi = {
  instrument: (
    symbol: string,
    opts?: RequestOptions,
  ): Promise<Envelope<BrokerOverview>> =>
    get<BrokerOverview>(
      `/market/instrument/${encodeURIComponent(symbol)}`,
      opts,
    ),
};
