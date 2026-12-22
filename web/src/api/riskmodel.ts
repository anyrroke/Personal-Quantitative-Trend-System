// ETF factor risk model (factor-risk-etf-v1). Research only: UNVERIFIED, never an order.
import { get, type RequestOptions } from "./client";
import type { Envelope } from "./types";

export interface FactorRow {
  key: string;
  label: string;
  group: "MARKET" | "SECTOR" | "STYLE" | "STATISTICAL";
  exposure: number;
  factor_vol: number;
  contribution: number;
  share: number | null;
}

export interface AssetRow {
  symbol: string;
  weight: number;
  beta_market: number;
  contribution: number;
  share: number | null;
  r_squared: number | null;
}

export interface StressRow {
  key: string;
  label: string;
  start: string;
  end: string;
  status: "OK" | "PARTIAL" | "NO_DATA";
  model_return: number | null;
  market_return: number | null;
  actual_return: number | null;
  actual_missing: string[];
  missing_factors: string[];
  missing_exposure_share: number;
}

export interface FactorRiskOut {
  status: string;
  rule_version: string;
  status_note: string;
  estimation_window?: [string, string];
  observations?: number;
  parameters: Record<string, unknown>;
  portfolio: {
    symbols: string[];
    hypothetical: boolean;
    unavailable: string[];
  };
  unavailable_factor_etfs: string[];
  risk?: {
    status: string;
    weights: Record<string, number>;
    excluded: string[];
    predicted_vol: number;
    factor_vol: number;
    specific_vol: number;
    realized_vol: number | null;
    share: {
      factor: number | null;
      specific: number | null;
      market: number | null;
      sector: number | null;
      style: number | null;
      statistical?: number | null;
    };
    factors: FactorRow[];
    assets: AssetRow[];
  };
  stress?: StressRow[];
  flags: string[];
  missing_etfs?: string[];
  // Fama-French only (factor-risk-ff-v1)
  data_end?: string;
  lag_days?: number;
  cross_check?: CrossCheck;
  // PCA only (factor-risk-pca-v1)
  pca?: PcaInfo;
  comparison?: ModelComparison;
  stress_note?: string;
}

export interface PcaComponent {
  key: string;
  eigenvalue: number;
  explained: number;
  spy_corr: number | null;
  best_etf: string;
  best_etf_corr: number | null;
  spanned_by_etfs: boolean;
  top_loadings: { series: string; loading: number }[];
}

export interface PcaInfo {
  universe: string[];
  universe_etfs: string[];
  universe_stocks: string[];
  observations: number;
  series: number;
  lambda_plus: number;
  k: number;
  eigenvalues: number[];
  explained_by_k: number;
  components: PcaComponent[];
}

export interface ModelComparison {
  models: {
    model: string;
    rule_version: string | null;
    status: string | null;
    window: [string, string] | null;
    predicted_vol: number | null;
    realized_vol: number | null;
    factor_share: number | null;
    specific_share: number | null;
  }[];
  pca_vs_etf_vol_gap: number | null;
  flags: string[];
}

export interface CrossCheck {
  status: "OK" | "NOT_AVAILABLE";
  windows?: { etf: [string, string] | null; ff: [string, string] | null };
  predicted_vol?: { etf: number; ff: number; relative_gap: number | null };
  market_beta?: { etf: number | null; ff: number | null; gap: number | null };
  styles?: {
    ff: string;
    etf: string;
    ff_exposure: number | null;
    etf_exposure: number | null;
    verdict: "AGREE" | "DISAGREE" | "NOT_SIGNIFICANT" | "NOT_AVAILABLE";
  }[];
  flags: string[];
}

export type RiskModelKind = "etf" | "ff" | "pca";

export const riskApi = {
  factorModel: (
    symbols: string,
    weights: string,
    opts?: RequestOptions,
  ): Promise<Envelope<FactorRiskOut>> =>
    get<FactorRiskOut>("/risk/factor-model", {
      ...opts,
      query: {
        symbols: symbols.trim() || undefined,
        weights: weights.trim() || undefined,
      },
    }),
  pca: (
    symbols: string,
    weights: string,
    opts?: RequestOptions,
  ): Promise<Envelope<FactorRiskOut>> =>
    get<FactorRiskOut>("/risk/pca", {
      ...opts,
      query: {
        symbols: symbols.trim() || undefined,
        weights: weights.trim() || undefined,
      },
    }),
  famaFrench: (
    symbols: string,
    weights: string,
    opts?: RequestOptions,
  ): Promise<Envelope<FactorRiskOut>> =>
    get<FactorRiskOut>("/risk/fama-french", {
      ...opts,
      query: {
        symbols: symbols.trim() || undefined,
        weights: weights.trim() || undefined,
      },
    }),
};
