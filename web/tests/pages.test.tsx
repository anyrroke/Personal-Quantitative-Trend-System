import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { BacktestPage } from "../src/pages/BacktestPage";
import {
  IngestionMonitorPage,
  IngestionView,
} from "../src/pages/IngestionMonitorPage";
import { IntelligencePage } from "../src/pages/IntelligencePage";
import {
  CuratedPanel,
  DataQualityPage,
  DataSourcesPanel,
  FilingsPage,
  FinancialsPage,
  LiveMarketPage,
  MacroPage,
  NewsPage,
  OptionsPage,
  PredictionMarketsPage,
} from "../src/pages/LiveDataPages";
import { LoginPage } from "../src/pages/LoginPage";
import { MarketOverviewPage } from "../src/pages/MarketOverviewPage";
import { OptionsIntelPage } from "../src/pages/OptionsIntelPage";
import { PortfolioPage } from "../src/pages/PortfolioPage";
import { StockResearchPage } from "../src/pages/StockResearchPage";
import { TechnicalPage } from "../src/pages/TechnicalPage";
import { ProviderMonitorPage } from "../src/pages/ProviderMonitorPage";
import { PreNewsPage } from "../src/pages/PreNewsPage";
import { ValuationPage } from "../src/pages/ValuationPage";
import { WatchlistPage } from "../src/pages/WatchlistPage";
import type { IngestionProviderRow } from "../src/api/types";
import { MISSING } from "../src/format";
import {
  NO_SOURCE,
  envelope,
  errorBody,
  json,
  mockFetch,
  mockRoutes,
  never,
} from "./helpers";
import { setLang } from "../src/i18n";

// these page tests were written against the English UI: run them in English
beforeEach(() => setLang("en"));

const risk = {
  level: "R2",
  anticipation: 0.4,
  confirmation: 0.2,
  coverage: 0.9,
  evidence: ["breadth falling"],
  counter_evidence: ["credit calm"],
};
const opp = {
  type: "BREAKOUT",
  status: "ACTIVE",
  generated_at: "2026-11-30T10:00:00Z",
  expires_at: "2099-01-01T00:00:00Z",
  momentum_score: 71.5,
  entry_safety_score: null,
  bull_evidence: ["volume expansion"],
  risk_evidence: ["earnings next week"],
  invalidation: ["close below 180"],
  watch_zone: [181, 185],
};

const ROW: IngestionProviderRow = {
  provider: "fake_a",
  status: "DEGRADED",
  conditions: ["RATE_LIMITED"],
  reasons: [],
  feed_type: "DELAYED",
  last_success: "2026-12-04T10:00:00Z",
  last_event_time: "2026-12-04T09:45:00Z",
  data_latency_s: 900,
  consecutive_failures: 1,
  last_error: "RATE_LIMIT:RateLimitedError",
  task_state: "PARTIAL",
  data_quality: "VALID",
  completeness: 0.5,
};

const TECH_ROW = {
  ts: "2026-12-18T14:30:00Z",
  open: 100,
  high: 102,
  low: 99,
  close: 101,
  rsi14: 61.2,
  wr14: -22.5,
  mtm12: 3.1,
  ma_mtm6: 2.0,
  macd: 1.1,
  macd_signal: 0.9,
  macd_hist: 0.2,
  atr14: 2.4,
  bb_lower: 95,
  bb_mid: 99,
  bb_upper: 103,
  bb_pct_b: 0.75,
  bb_width: 0.08,
  ma5: 100,
  ma20: 99,
  ma50: 97,
  ma200: null,
  volume: 1000,
  volume_ma20: 900,
  rs: 104.2,
  rs_change_20: 0.01,
};
const DATA: Record<string, Record<string, unknown>> = {
  prenews: {
    "GET /prenews": envelope({
      as_of: "2026-12-19T10:00:00Z",
      rule_version: "prenews-v1",
      disclaimer: "NOT a claim that news is known",
      monitoring_interval_s: { kalshi: 300 },
      feed_errors: {},
      feed_checked_at: null,
      clusters: [
        {
          event_key: "NVDA:CEO_LEADERSHIP",
          level: 1,
          level_text: "Level 1 — Single Source Anomaly",
          evidence: 0.7,
          families: ["PREDICTION_MARKET"],
          reasons: ["single family"],
          groups: [],
          alert: null,
          kalshi: [
            {
              ticker: "KXNVDACEO-29JAN-JENS",
              title: "t",
              outcome: "Jensen Huang",
              mid: 0.165,
              as_of: "2026-11-23T09:00:00Z",
              change_1h: 0.01,
            },
          ],
          notes: ["options activity: no historical options feed - not scored"],
        },
      ],
    }),
  },
  providers: {
    "GET /data-sources": envelope({
      sources: {
        ecb: { status: "CONFIGURED", collection: "LIVE_VERIFIED" },
        tiingo: {
          status: "BLOCKED_CREDENTIALS",
          detail: "empty: TIINGO_API_KEY",
        },
      },
    }),
    "GET /data-health": envelope({
      as_of: "2026-12-19T10:00:00Z",
      window_days: 30,
      series: [
        {
          symbol: "NVDA",
          interval: "1d",
          source: "yahoo_market",
          basis: "SPLIT",
          bars: 20,
          expected_in_window: 21,
          missing_ratio: 0.0476,
          first_missing: null,
          last_bar_start: "2026-12-18T14:30:00Z",
          last_received_at: "2026-12-19T09:00:00Z",
          age_s: 3600,
        },
      ],
      providers: [],
      market_store: { mode: "MEMORY_ONLY" },
      failover: {
        primary: "yahoo_market",
        basis: "SPLIT",
        skipped: [["tiingo", "BLOCKED_CREDENTIALS"]],
        flags: ["SINGLE_SOURCE_UNVERIFIED"],
      },
      quota_note: "q",
    }),
    "GET /official-data": envelope({
      providers: {
        ecb: {
          status: "LIVE_VERIFIED",
          checked_at: null,
          last_success: "2026-12-19T10:00:00Z",
          rows: 22,
          latency_ms: 900,
          consecutive_failures: 0,
          paused_until: null,
          detail: "",
          data_age_s: 5,
          stale: false,
        },
      },
      data: { ecb: [{ period: "2026-12-18", value: "1.1702" }] },
    }),
  },
  technical: {
    "GET /instruments/2/technical": envelope({
      instrument_id: 2,
      symbol: "NVDA",
      timeframe: "1d",
      bars_used: 1,
      rows: [TECH_ROW],
      latest: TECH_ROW,
      forming_bar: null,
      benchmark: "SPX",
      params: {},
    }),
  },
  market: {
    "GET /market/overview": envelope({
      indices: [
        {
          symbol: "SPX",
          close: 6000.5,
          change_pct: 0.42,
          as_of: "2026-11-30T21:00:00Z",
        },
      ],
      regime: { primary: "RISK_ON", secondary: ["LOW_VOL"], confidence: 0.7 },
      market_risk: risk,
      data_quality: [{ source: "eod", status: "OK", detail: "fresh" }],
    }),
  },
  watchlist: {
    "GET /watchlists": envelope([{ id: "w1", name: "Core", size: 1 }]),
    "GET /watchlists/w1": envelope({
      id: "w1",
      name: "Core",
      rows: [
        {
          instrument_id: "i1",
          symbol: "AAPL",
          last: null,
          change_pct: 1.2,
          momentum: 55,
          entry_safety: null,
          risk_level: "R1",
          status: "OK",
        },
      ],
    }),
  },
  research: {
    "GET /instruments/i1": envelope({
      instrument_id: "i1",
      symbol: "AAPL",
      name: "Apple",
      asset_type: "EQUITY",
      last: 190.1,
      as_of: "2026-11-30T21:00:00Z",
      momentum: { score: 70 },
      entry_safety: { score: null },
      periods: [{ interval: "1d", trend: "UP", status: "OK", flags: [] }],
    }),
    "GET /instruments/i1/bars": envelope([
      {
        ts: "2026-11-27T00:00:00Z",
        open: 1,
        high: 2,
        low: 0.5,
        close: 1.5,
        volume: 10,
        is_final: true,
      },
      {
        ts: "2026-11-28T00:00:00Z",
        open: 1.5,
        high: 2.5,
        low: 1,
        close: 1.2,
        volume: 12,
        is_final: false,
      },
    ]),
    "GET /instruments/i1/intelligence": envelope({
      opportunities: [opp],
      stock_risk: risk,
      news: [],
    }),
  },
  valuation: {
    "GET /instruments/i1/valuation": envelope(
      {
        scenarios: [
          { name: "BULL", fair_value: 250, status: "OK" },
          { name: "BASE", fair_value: 200, status: "OK" },
          { name: "BEAR", fair_value: 150, status: "OK" },
        ],
        fair_value: 200,
        margin_of_safety: 0.05,
        valuation_status: "UNVERIFIED",
        wacc: 0.09,
        terminal_growth: 0.02,
        data_status: "PARTIAL",
        sensitivity: [
          { wacc: 0.08, g: 0.02, value: 230 },
          { wacc: 0.08, g: 0.03, value: 260 },
          { wacc: 0.1, g: 0.02, value: 180 },
          { wacc: 0.1, g: 0.03, value: null },
        ],
        disabled_downstream: true,
      },
      { trust: "UNVERIFIED" },
    ),
  },
  backtest: {
    "GET /backtests/r1": envelope({
      run_id: "r1",
      equity: [
        { date: "2025-01-01", value: 100 },
        { date: "2025-01-02", value: 101 },
      ],
      drawdown: [
        { date: "2025-01-01", value: 0 },
        { date: "2025-01-02", value: -0.01 },
      ],
      metrics: {
        cagr: 0.1,
        volatility: 0.2,
        sharpe: 1.23,
        max_drawdown: -0.15,
        win_rate: 0.55,
        trades: 12,
      },
      trades: [{ symbol: "AAPL", pnl: 3.2 }],
      parameters: { fast: 20 },
      out_of_sample: { sharpe: 0.8 },
      warnings: ["synthetic data"],
    }),
  },
  portfolio: {
    "GET /portfolio": envelope({
      positions: [
        {
          symbol: "AAPL",
          quantity: 10,
          price: 190,
          market_value: 1900,
          weight: 0.5,
          status: "OK",
          flags: [],
        },
      ],
      total_value: 3800,
      cash_weight: 0.5,
      risk: {
        volatility: 0.2,
        max_drawdown: -0.1,
        current_drawdown: null,
        average_correlation: 0.3,
        hhi: 0.5,
        effective_n: 2,
        max_days_to_liquidate: 0.1,
        level: "R1",
      },
      correlation: [{ a: "AAPL", b: "MSFT", value: 0.6 }],
      limits: [
        { name: "max_weight", value: 0.5, limit: 0.4, status: "BREACH" },
      ],
      optimization: {
        method: "EQUAL_WEIGHT",
        weights: { AAPL: 0.5, MSFT: 0.5 },
        status: "OK",
        converged: true,
        optimality_gap: 0,
      },
    }),
  },
  intelligence: {
    "GET /intelligence/feed": envelope({
      alerts: [
        {
          title: "Risk level raised",
          level: "R3",
          generated_at: "2026-11-30T12:00:00Z",
          expires_at: null,
        },
      ],
      opportunities: [{ ...opp, symbol: "MSFT" }],
    }),
    "GET /instruments/i1/intelligence": envelope({
      opportunities: [opp],
      stock_risk: risk,
      news: [
        {
          title: "Apple ships thing",
          published_at: "2026-11-29T00:00:00Z",
          classification: "PRODUCT",
          direction: "POSITIVE",
        },
      ],
    }),
  },
};

DATA.monitoring = {
  "GET /monitoring/ingestion": envelope({
    configured: true,
    overall: "DEGRADED",
    conditions: [],
    durability: "IN_MEMORY_NOT_RECOVERABLE",
    synthetic: true,
    providers: [ROW],
  }),
};

const NEWS = {
  id: "yahoo_news:1",
  provider: "yahoo_news",
  headline: "Fed holds rates",
  summary: "s",
  url: "https://finance.yahoo.com/n/1.html",
  source_name: "Reuters",
  published_at: null,
  updated_at: null,
  fetched_at: "2026-12-12T16:00:00Z",
  first_seen_at: "2026-12-12T16:00:00Z",
  time_basis: "MISSING",
  age_seconds: null,
  symbols: { SPY: "PROVIDER_TAGGED", NVDA: "TEXT_MATCH" },
  categories: ["MACRO_FED"],
  category_basis: "RULE_BASED",
  sentiment: null,
  sentiment_label: "NOT_AVAILABLE",
  sentiment_provider: null,
  quality: "SUSPECT",
  quality_flags: ["PUBLISHED_TIME_MISSING"],
  cluster_id: "c",
};
DATA.live = {
  "GET /live/quotes": envelope([
    {
      symbol: "AAPL",
      instrument_id: 1,
      source: "yahoo_market",
      last: 190.5,
      open: null,
      high: null,
      low: null,
      prev_close: 189,
      volume: null,
      currency: "USD",
      event_time: null,
      received_at: "2026-12-12T16:00:00Z",
      timestamp_basis: "RECEIVED",
      feed: "UNKNOWN",
      quality: "VALID",
      flags: [],
    },
  ]),
};
DATA.news = { "GET /news": envelope([NEWS]) };
DATA.options = {
  "GET /options/SPY": envelope({
    underlying: "SPY",
    expiry: "2026-12-19",
    received_at: "2026-12-12T16:00:00Z",
    source: "yahoo_market",
    expirations_available: ["2026-12-19"],
    contracts: [
      {
        contract: "SPY261219C00600000",
        right: "CALL",
        strike: 600,
        last: 5.1,
        bid: 5,
        ask: 5.2,
        volume: 10,
        open_interest: 1200,
        implied_volatility: 0.18,
        last_trade_at: "2026-12-12T15:59:00Z",
        feed: "UNKNOWN",
      },
    ],
  }),
};
DATA.prediction = {
  "GET /prediction-markets": envelope({
    received_at: "2026-12-12T16:00:00Z",
    source: "kalshi",
    note: "contract prices in USD; implied probability is price-implied, not a forecast",
    markets: [
      {
        ticker: "K1",
        event_ticker: "E",
        title: "Fed cut in March?",
        outcome: "Yes",
        status: "open",
        yes_bid: 0.41,
        yes_ask: 0.43,
        last_price: 0.42,
        implied_probability: 0.42,
        volume: 10,
        open_interest: 5,
        close_time: null,
        updated_time: "2026-12-12T15:58:00Z",
        flags: ["PRICE_IMPLIED_NOT_FORECAST"],
      },
    ],
  }),
};

DATA.macro = {
  "GET /macro": envelope({
    collected: 1,
    note: "latest vintage only",
    series: [
      {
        series_id: "UNRATE",
        name: "unemployment_rate",
        frequency: "M",
        units: "Percent",
        seasonal_adjustment: "SA",
        id_verification: "documentation",
        source: "fred",
        received_at: "2026-12-12T16:00:00Z",
        latest: {
          date: "2026-10-01",
          value: 4.3,
          vintage_date: "2026-11-07",
          published_at: null,
          knowledge_time: null,
        },
        observations: [
          {
            date: "2026-09-01",
            value: 4.2,
            vintage_date: "2026-10-03",
            published_at: null,
            knowledge_time: null,
          },
          {
            date: "2026-10-01",
            value: 4.3,
            vintage_date: "2026-11-07",
            published_at: null,
            knowledge_time: null,
          },
        ],
        unavailable: [],
      },
      {
        series_id: "GDP",
        name: "gdp_nominal",
        frequency: "Q",
        units: "Billions of Dollars",
        seasonal_adjustment: "SAAR",
        id_verification: "documentation",
        source: "fred",
        received_at: null,
        latest: null,
        observations: [],
        unavailable: [],
      },
    ],
  }),
};
DATA.filings = {
  "GET /filings": envelope({
    source: "sec_edgar",
    companies: ["NVDA"],
    time_rule: "published_at = the later reading",
    filings: [
      {
        symbol: "NVDA",
        cik: "0001045810",
        cik_verification: "UNVERIFIED",
        received_at: "2026-12-12T16:00:00Z",
        accession_no: "0001045810-26-000101",
        form: "10-Q",
        filed_at: "2026-11-19T05:00:00Z",
        accepted_at: "2026-11-19T21:21:05Z",
        accepted_at_raw: "2026-11-19T16:21:05.000Z",
        published_at: "2026-11-19T21:21:05Z",
        period_of_report: "2026-10-26",
        is_amendment: false,
        items: null,
        url: "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000101/n.htm",
      },
      {
        symbol: "NVDA",
        cik: "0001045810",
        cik_verification: "UNVERIFIED",
        received_at: "2026-12-12T16:00:00Z",
        accession_no: "0001045810-26-000090",
        form: "8-K",
        filed_at: "2026-08-27T04:00:00Z",
        accepted_at: null,
        accepted_at_raw: null,
        published_at: "2026-08-28T04:00:00Z",
        period_of_report: null,
        is_amendment: false,
        items: "2.02,9.01",
        url: null,
      },
    ],
  }),
};
DATA.financials = {
  "GET /financials/NVDA": envelope({
    symbol: "NVDA",
    source: "fmp",
    received_at: "2026-12-12T16:00:00Z",
    profile: {
      name: "NVIDIA Corporation",
      exchange: "NASDAQ",
      currency: "USD",
      sector: "Technology",
      industry: "Semiconductors",
      country: "US",
      cik: "0001045810",
      is_etf: false,
    },
    statements: {
      income: [
        {
          period_end: "2026-01-25",
          period: "FY",
          fiscal_year: "2026",
          currency: "USD",
          filing_date: "2026-02-26",
          accepted_at_as_delivered: "2026-02-26 16:30:00",
          flags: ["ZONE_UNSPECIFIED"],
          values: { revenue: 130497000000, netIncome: null },
        },
      ],
      balance: [],
      cashflow: [],
    },
  }),
};
DATA.quality = {
  "GET /data-quality": envelope({
    quotes: {
      total: 24,
      by_quality: { VALID: 24 },
      by_feed: { UNKNOWN: 24 },
      by_timestamp_basis: { RECEIVED: 24 },
      flags: {},
    },
    bars: {
      series: 1,
      by_quality: { VALID: 1 },
      rows: [
        {
          symbol: "AAPL",
          quality: "VALID",
          error: null,
          event_time: "2026-12-11T14:30:00Z",
          received_at: "2026-12-12T16:00:00Z",
          feed: "HISTORICAL",
          new: 274,
          duplicates: 0,
          flags: [],
        },
      ],
    },
    news: {
      stories: 188,
      by_quality: { VALID: 180, SUSPECT: 8 },
      by_time_basis: { PROVIDER_AWARE: 188 },
      flags: {},
    },
    providers: [
      {
        provider: "yahoo_market",
        status: "DEGRADED",
        conditions: ["FEED_UNKNOWN"],
      },
    ],
    job_errors: {},
    news_failover_events: [
      {
        at: "2026-12-12T15:00:00Z",
        kind: "FAILOVER",
        from: "alphavantage_news",
        to: "fmp_news",
        reason: "alphavantage_news: RATE_LIMITED",
      },
    ],
  }),
};

const OI_COMP = {
  score: -0.6,
  confidence: 0.8,
  inputs_present: 2,
  inputs: 2,
  flags: ["UNCALIBRATED"],
};
const OI_UNDERLYING = {
  underlying: "SPY",
  instrument_id: 21,
  asset_type: "ETF",
  provider: "yahoo_market",
  as_of: "2026-12-19T09:30:00Z",
  status: "PARTIAL_DATA",
  underlying_price: 727.39,
  underlying_price_source: "yahoo_market quote",
  rule_version: "options-sentiment-v1",
  metrics: {
    iv30: {
      name: "iv30",
      value: 0.146,
      formula: "constant-maturity ATM IV",
      unit: "decimal",
      confidence: 0.8,
      inputs: {},
      assumptions: [],
      flags: [],
    },
    iv_rank: {
      name: "iv_rank",
      value: null,
      formula: "rank",
      unit: "0..1",
      confidence: 0,
      inputs: {},
      assumptions: [],
      flags: ["INSUFFICIENT_IV_HISTORY"],
    },
  },
  components: {
    directional_optimism: OI_COMP,
    tail_risk: { ...OI_COMP, score: -0.12 },
  },
  unusual_activity: [],
  flow: { flags: ["NO_TRADES"] },
  liquidity_open_interest: 1e6,
  flags: ["NO_TRADES", "UNOFFICIAL_SOURCE"],
};
DATA["options-intel"] = {
  "GET /options-intel": envelope({
    as_of: "2026-12-19T09:30:00Z",
    rule_version: "options-sentiment-v1",
    risk_free_rate: { value: 0.0429, basis: "FRED DTB3 2026-12-17" },
    persistence: "NOT_PERSISTED",
    groups: {
      sp500: {
        group: "sp500",
        kind: "INDEX_CLUSTER",
        members: ["SPX", "SPY"],
        status: "PARTIAL_DATA",
        components: {
          tail_risk: { value: -0.12, representative: "SPY", cross_check: {} },
        },
        breadth: {},
        notes: ["SPX via tracking ETF SPY (PROXY_VIA_TRACKING_ETF)"],
      },
      energy: {
        group: "energy",
        kind: "STOCKS",
        members: [],
        status: "DATA_UNAVAILABLE",
        components: {},
        breadth: {},
        notes: ["no registered stock with sector = Energy"],
      },
    },
    answers: {
      q1_market_overly_optimistic: {
        answer: "NO",
        rule: "optimism > 0.3 AND crowding > 0.3",
      },
      q7_nonlinear_feedback_risk: {
        answer: "ELEVATED",
        rule: "gamma fragility > 0.2",
      },
    },
    coverage: { SPY: "PARTIAL_DATA" },
    providers: {
      orats: {
        status: "BLOCKED_CREDENTIALS",
        detail: "primary when configured",
      },
    },
    errors: {},
  }),
  "GET /options-intel/SPY": envelope(OI_UNDERLYING),
  "GET /options-intel/calibration": envelope({
    status: "OK",
    source: "FRED",
    first: "2016-12-19",
    last: "2026-12-17",
    walk_forward: [
      {
        event: "SP500 20d return < -5%",
        feature: "vix_term_ratio",
        horizon_days: 20,
        sample_size: 87,
        brier: 0.0732,
        climatology_brier: 0.075,
        brier_skill: 0.024,
        calibration_error: 0.009,
        brier_ci90: [0.05, 0.09],
        base_rate: 0.07,
        current_probability: 0.06,
      },
    ],
    history: [],
  }),
};

const PAGES: { name: string; el: () => ReactElement; expectText: RegExp }[] = [
  {
    name: "options-intel",
    el: () => <OptionsIntelPage />,
    expectText: /Market Options Overview/,
  },
  {
    name: "technical",
    el: () => <TechnicalPage id="2" />,
    expectText: /RS vs SPX/,
  },
  {
    name: "providers",
    el: () => <ProviderMonitorPage />,
    expectText: /BLOCKED_CREDENTIALS/,
  },
  {
    name: "prenews",
    el: () => <PreNewsPage />,
    expectText: /Single Source Anomaly/,
  },
  { name: "macro", el: () => <MacroPage />, expectText: /UNRATE/ },
  {
    name: "filings",
    el: () => <FilingsPage />,
    expectText: /0001045810-26-000101/,
  },
  {
    name: "financials",
    el: () => <FinancialsPage />,
    expectText: /NVIDIA Corporation/,
  },
  {
    name: "quality",
    el: () => <DataQualityPage />,
    expectText: /yahoo_market/,
  },
  { name: "live", el: () => <LiveMarketPage />, expectText: /yahoo_market/ },
  { name: "news", el: () => <NewsPage />, expectText: /Fed holds rates/ },
  { name: "options", el: () => <OptionsPage />, expectText: /2026-12-19/ },
  {
    name: "prediction",
    el: () => <PredictionMarketsPage />,
    expectText: /Fed cut in March/,
  },
  {
    name: "monitoring",
    el: () => <IngestionMonitorPage />,
    expectText: /RATE_LIMIT:RateLimitedError/,
  },
  { name: "market", el: () => <MarketOverviewPage />, expectText: /RISK_ON/ },
  {
    name: "watchlist",
    el: () => <WatchlistPage id="w1" />,
    expectText: /AAPL/,
  },
  {
    name: "research",
    el: () => <StockResearchPage id="i1" />,
    expectText: /close below 180/,
  },
  {
    name: "valuation",
    el: () => <ValuationPage id="i1" />,
    expectText: /Extreme bear/,
  },
  {
    name: "backtest",
    el: () => <BacktestPage runId="r1" />,
    expectText: /synthetic data/,
  },
  { name: "portfolio", el: () => <PortfolioPage />, expectText: /BREACH/ },
  {
    name: "intelligence",
    el: () => <IntelligencePage id="i1" />,
    expectText: /Apple ships thing/,
  },
];

describe.each(PAGES)("$name page", ({ name, el, expectText }) => {
  it("renders the loading state", async () => {
    mockFetch(() => never());
    render(el());
    expect(
      (await screen.findAllByRole("status")).some((s) =>
        /Loading/.test(s.textContent ?? ""),
      ),
    ).toBe(true);
  });

  it("renders server data with MetaBar provenance", async () => {
    mockRoutes(DATA[name]!);
    render(el());
    expect((await screen.findAllByText(expectText)).length).toBeGreaterThan(0);
    expect(screen.getAllByLabelText("Data provenance").length).toBeGreaterThan(
      0,
    );
    expect(screen.getAllByTestId("meta-sources")[0]?.textContent).toBe(
      "test-source",
    );
  });

  it("renders INSUFFICIENT_DATA / NO_DATA_SOURCE_CONFIGURED as 'no data source configured'", async () => {
    mockFetch(() => json(NO_SOURCE));
    render(el());
    expect(
      (await screen.findAllByText("No data source configured")).length,
    ).toBeGreaterThan(0);
  });

  it("renders the error state", async () => {
    mockFetch(() => errorBody("INTERNAL_ERROR", "server exploded"));
    render(el());
    expect(
      (await screen.findAllByText(/Request failed \(INTERNAL_ERROR\)/)).length,
    ).toBeGreaterThan(0);
    expect(screen.getAllByText("server exploded").length).toBeGreaterThan(0);
  });
});

describe("valuation UNVERIFIED banner", () => {
  const cases: [string, () => void][] = [
    ["loading", () => mockFetch(() => never())],
    ["data", () => mockRoutes(DATA["valuation"]!)],
    ["no data source", () => mockFetch(() => json(NO_SOURCE))],
    ["error", () => mockFetch(() => errorBody("INTERNAL_ERROR"))],
  ];
  it.each(cases)("is present in the %s state", async (_n, setup) => {
    setup();
    render(<ValuationPage id="i1" />);
    expect(
      screen.getByTestId("valuation-unverified-banner").textContent,
    ).toMatch(/pending independent review/);
    await new Promise((r) => setTimeout(r, 10));
    expect(screen.getByTestId("valuation-unverified-banner")).toBeTruthy();
  });

  it("is present with no instrument selected", () => {
    render(<ValuationPage id={null} />);
    expect(screen.getByTestId("valuation-unverified-banner")).toBeTruthy();
  });

  it("lays out scenarios and the sensitivity grid, missing cells as —", async () => {
    mockRoutes(DATA["valuation"]!);
    render(<ValuationPage id="i1" />);
    const table = await screen.findByRole("table", { name: /sensitivity/i });
    const cells = within(table)
      .getAllByRole("cell")
      .map((c) => c.textContent);
    expect(cells).toEqual(["230.00", "260.00", "180.00", MISSING]);
    const extreme = screen.getByText("Extreme bear").closest("tr");
    expect(extreme?.textContent).toContain(MISSING);
    expect(screen.getByTestId("unverified-notice")).toBeTruthy();
    const pit = screen.getByText("Input data (PIT)").closest("div, tr, li");
    expect(pit?.textContent).toContain("PARTIAL"); // server's PIT status of the inputs is shown
  });
});

describe("missing values", () => {
  it("watchlist renders null last / entry_safety as —, not 0", async () => {
    mockRoutes(DATA["watchlist"]!);
    render(<WatchlistPage id="w1" />);
    const row = (await screen.findByText("AAPL")).closest("tr")!;
    const cells = within(row)
      .getAllByRole("cell")
      .map((c) => c.textContent);
    expect(cells[1]).toBe(MISSING);
    expect(cells[4]).toBe(MISSING);
    expect(cells).not.toContain("0.00");
  });

  it("portfolio renders null current drawdown as —", async () => {
    mockRoutes(DATA["portfolio"]!);
    render(<PortfolioPage />);
    const dt = await screen.findByText("Current drawdown");
    expect(dt.nextElementSibling?.textContent).toBe(MISSING);
  });
});

describe("forms", () => {
  it("login posts credentials with the CSRF header and calls back with the user", async () => {
    const f = mockFetch(() =>
      json(
        envelope({
          user: { id: "1", username: "alice", permissions: ["research:read"] },
        }),
      ),
    );
    let user: unknown = null;
    render(<LoginPage onLoggedIn={(u) => (user = u)} />);
    fireEvent.change(screen.getByLabelText("Username"), {
      target: { value: "alice" },
    });
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "pw" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(user).toMatchObject({ username: "alice" }));
    const init = f.mock.calls[0]?.[1];
    expect(String(f.mock.calls[0]?.[0])).toBe("/api/v1/auth/login");
    expect((init?.headers as Record<string, string>)["X-Requested-With"]).toBe(
      "pqp-web",
    );
    expect(init?.credentials).toBe("include");
    expect((screen.getByLabelText("Password") as HTMLInputElement).value).toBe(
      "",
    );
  });

  it("login shows an error and does not redirect on bad credentials", async () => {
    mockFetch(() => errorBody("UNAUTHENTICATED", "Invalid credentials", 401));
    render(<LoginPage onLoggedIn={() => undefined} />);
    fireEvent.change(screen.getByLabelText("Username"), {
      target: { value: "a" },
    });
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "b" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("Invalid credentials")).toBeTruthy();
  });

  it("backtest form POSTs /backtests and navigates to the run", async () => {
    const f = mockRoutes({
      "POST /backtests": envelope({ run_id: "r9", status: "QUEUED" }),
    });
    render(<BacktestPage runId={null} />);
    fireEvent.change(screen.getByLabelText("Strategy (JSON)"), {
      target: { value: '{"name":"x"}' },
    });
    fireEvent.change(screen.getByLabelText("Start"), {
      target: { value: "2020-01-01" },
    });
    fireEvent.change(screen.getByLabelText("End"), {
      target: { value: "2021-01-01" },
    });
    fireEvent.submit(screen.getByRole("form", { name: "Backtest form" }));
    await waitFor(() => expect(window.location.hash).toBe("#/backtest/r9"));
    expect(JSON.parse(String(f.mock.calls[0]?.[1]?.body))).toEqual({
      strategy: { name: "x" },
      start: "2020-01-01",
      end: "2021-01-01",
    });
  });

  it("backtest form rejects invalid JSON without calling the API", () => {
    const f = mockFetch(() => json(envelope(null)));
    render(<BacktestPage runId={null} />);
    fireEvent.change(screen.getByLabelText("Strategy (JSON)"), {
      target: { value: "{nope" },
    });
    fireEvent.submit(screen.getByRole("form", { name: "Backtest form" }));
    expect(screen.getByRole("alert").textContent).toMatch(/not valid JSON/);
    expect(f).not.toHaveBeenCalled();
  });

  it("portfolio analysis refuses a non-numeric instrument ID instead of sending it", async () => {
    const f = mockRoutes({ "GET /portfolio": NO_SOURCE });
    render(<PortfolioPage />);
    fireEvent.change(screen.getByLabelText("Instrument ID"), {
      target: { value: "i1" },
    });
    fireEvent.change(screen.getAllByLabelText("Symbol")[0]!, {
      target: { value: "AAPL" },
    });
    fireEvent.change(screen.getByLabelText("Quantity"), {
      target: { value: "10" },
    });
    fireEvent.submit(
      screen.getByRole("form", { name: "Portfolio analysis form" }),
    );
    expect(await screen.findByText(/numeric instrument ID/)).toBeTruthy();
    expect(
      f.mock.calls.some((c) => String(c[0]).includes("/portfolio/analysis")),
    ).toBe(false);
  });

  it("portfolio analysis POSTs holdings and shows the result labelled as a suggestion", async () => {
    const f = mockRoutes({
      "GET /portfolio": NO_SOURCE,
      "POST /portfolio/analysis": DATA["portfolio"]!["GET /portfolio"],
    });
    render(<PortfolioPage />);
    fireEvent.change(screen.getByLabelText("Instrument ID"), {
      target: { value: "1" },
    });
    fireEvent.change(screen.getAllByLabelText("Symbol")[0]!, {
      target: { value: "AAPL" },
    });
    fireEvent.change(screen.getByLabelText("Quantity"), {
      target: { value: "10" },
    });
    fireEvent.change(screen.getByLabelText("Cash"), {
      target: { value: "1900" },
    });
    fireEvent.change(screen.getByLabelText("Optimisation (opt.)"), {
      target: { value: "RISK_PARITY" },
    });
    fireEvent.submit(
      screen.getByRole("form", { name: "Portfolio analysis form" }),
    );
    expect((await screen.findAllByText("BREACH")).length).toBeGreaterThan(0);
    const post = f.mock.calls.find((c) => c[1]?.method === "POST");
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({
      base_currency: "USD",
      cash: 1900,
      holdings: [{ instrument_id: 1, symbol: "AAPL", quantity: 10 }],
      optimization: "RISK_PARITY",
    });
    expect(
      screen
        .getAllByTestId("suggestion-label")
        .every((e) => /Suggestion, not an order/.test(e.textContent ?? "")),
    ).toBe(true);
  });

  it("sizing POSTs /sizing and labels the result as a suggestion, not an order", async () => {
    const f = mockRoutes({
      "GET /portfolio": NO_SOURCE,
      "POST /sizing": envelope({
        shares: 40,
        stop: 180.5,
        stop_method: "ATR",
        binding: "risk",
        candidates: { atr: 40 },
        loss_at_stop: null,
        flags: [],
      }),
    });
    render(<PortfolioPage />);
    const form = screen.getByRole("form", { name: "Sizing form" });
    fireEvent.change(within(form).getByLabelText("Symbol"), {
      target: { value: "AAPL" },
    });
    fireEvent.change(within(form).getByLabelText("Entry price"), {
      target: { value: "190" },
    });
    fireEvent.change(within(form).getByLabelText("Equity"), {
      target: { value: "10000" },
    });
    fireEvent.change(within(form).getByLabelText("Available cash"), {
      target: { value: "5000" },
    });
    fireEvent.change(within(form).getByLabelText("ATR (opt.)"), {
      target: { value: "3" },
    });
    fireEvent.submit(form);
    const shares = await screen.findByText("Suggested shares");
    expect(shares.nextElementSibling?.textContent).toBe("40");
    expect(
      screen.getByText("Loss at stop").nextElementSibling?.textContent,
    ).toBe(MISSING);
    const post = f.mock.calls.find((c) => String(c[0]).endsWith("/sizing"));
    expect(
      (post?.[1]?.headers as Record<string, string>)["X-Requested-With"],
    ).toBe("pqp-web");
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({
      symbol: "AAPL",
      entry_price: 190,
      equity: 10000,
      available_cash: 5000,
      atr: 3,
    });
    expect(
      screen.getAllByText(/Suggestion, not an order/).length,
    ).toBeGreaterThanOrEqual(2);
  });
});

describe("ingestion monitoring (Phase 3D)", () => {
  const CONDITIONS = [
    "UNAUTHORIZED",
    "CONNECTION_FAILED",
    "RATE_LIMITED",
    "DELAYED",
    "FROZEN",
    "BAD_QUALITY",
    "FEED_UNKNOWN",
  ];
  it("keeps every provider condition apart", () => {
    const d = {
      configured: true,
      overall: "DEGRADED" as const,
      conditions: [],
      durability: "IN_MEMORY_NOT_RECOVERABLE",
      providers: CONDITIONS.map((c, i) => ({
        ...ROW,
        provider: `p${i}`,
        conditions: [c],
      })),
    };
    const { container } = render(<IngestionView d={d} />);
    for (const c of CONDITIONS)
      expect(container.querySelector(`[data-condition="${c}"]`)).not.toBeNull();
    const labels = CONDITIONS.map(
      (c) => container.querySelector(`[data-condition="${c}"]`)?.textContent,
    );
    expect(new Set(labels).size).toBe(CONDITIONS.length);
  });
  it("without a source shows INSUFFICIENT_DATA and no provider row", async () => {
    mockRoutes({
      "GET /monitoring/ingestion": envelope(
        {
          configured: false,
          overall: "UNKNOWN",
          conditions: ["NO_SOURCE"],
          providers: [],
          durability: "IN_MEMORY_NOT_RECOVERABLE",
        },
        { status: "INSUFFICIENT_DATA", flags: ["NO_DATA_SOURCE_CONFIGURED"] },
      ),
    });
    render(<IngestionMonitorPage />);
    expect((await screen.findByTestId("no-source")).textContent).toMatch(
      /INSUFFICIENT_DATA/,
    );
    expect(screen.queryByTestId("provider-fake_a")).toBeNull();
  });
  it("labels fake providers as not real market data", async () => {
    mockRoutes(DATA.monitoring!);
    render(<IngestionMonitorPage />);
    expect((await screen.findByTestId("fake-feed")).textContent).toMatch(
      /not real market data/,
    );
  });
});

describe("live real-provider pages", () => {
  it("news: unknown publication time stays unknown, sentiment NOT_AVAILABLE, text matches marked", async () => {
    mockRoutes(DATA.news!);
    render(<NewsPage />);
    const item = await screen.findByTestId("news-item");
    expect(item.textContent).toMatch(/time unknown/);
    expect(item.textContent).toMatch(/sentiment: NOT_AVAILABLE/);
    expect(item.textContent).toMatch(/NVDA\?/);
    expect(item.textContent).not.toMatch(/published 12/); // the fetch time is never shown as published
  });
  it("quotes without an event time say so", async () => {
    mockRoutes(DATA.live!);
    render(<LiveMarketPage />);
    expect((await screen.findAllByText(/unknown \(RECEIVED\)/)).length).toBe(1);
    expect(screen.getByTestId("feed").textContent).toBe("UNKNOWN");
  });
  it("news says which provider mode it runs in and lists other sources of the same story", async () => {
    const item = {
      ...NEWS,
      other_sources: [
        {
          provider: "fmp_news",
          source_name: "Benzinga",
          url: "https://b.example/x",
          published_at: null,
        },
      ],
    };
    mockRoutes({
      "GET /news": envelope([item], {
        flags: ["REAL_PROVIDER_DATA", "SINGLE_PROVIDER_MODE"],
      }),
    });
    render(<NewsPage />);
    expect((await screen.findByTestId("news-mode")).textContent).toMatch(
      /SINGLE_PROVIDER_MODE/,
    );
    expect(screen.getByTestId("other-sources").textContent).toMatch(
      /Benzinga via fmp_news/,
    );
  });
  it("news with several providers says failover is not verified", async () => {
    mockRoutes({
      "GET /news": envelope([NEWS], { flags: ["FAILOVER_NOT_VERIFIED"] }),
    });
    render(<NewsPage />);
    expect((await screen.findByTestId("news-mode")).textContent).toMatch(
      /not been verified/,
    );
  });
  it("macro series not yet collected show no value, never zero", async () => {
    mockRoutes(DATA.macro!);
    render(<MacroPage />);
    const gdp = await screen.findByTestId("macro-GDP");
    expect(gdp.textContent).toMatch(/not collected/);
    expect(gdp.textContent).not.toMatch(/\b0\b/);
  });
  it("filings can be narrowed by form", async () => {
    mockRoutes(DATA.filings!);
    render(<FilingsPage />);
    expect((await screen.findAllByTestId("filing")).length).toBe(2);
    fireEvent.change(screen.getByLabelText("Form"), {
      target: { value: "8-K" },
    });
    expect(screen.getAllByTestId("filing").length).toBe(1);
  });
  it("curated quotes name the selected provider, why, and every alternative", async () => {
    const src = (
      provider: string,
      last: number,
      feed: string,
      reason: string,
      diff: number | null,
    ) => ({
      provider,
      symbol: "AAPL",
      last,
      feed,
      timestamp_basis: feed === "UNKNOWN" ? "RECEIVED" : "VENDOR_AWARE",
      quality: "VALID",
      freshness: "FRESH",
      health: "HEALTHY",
      event_time: feed === "UNKNOWN" ? null : "2026-12-14T15:00:00Z",
      received_at: "2026-12-14T15:00:01Z",
      eligible: true,
      reason,
      comparison: "NOT_COMPARABLE",
      difference_pct: diff,
    });
    mockRoutes({
      "GET /live/curated": envelope({
        providers: ["ibkr", "yahoo_market"],
        rule_version: "live-quote-curation-v1",
        quotes: [
          {
            symbol: "AAPL",
            instrument_id: 1,
            status: "CURATED",
            rule_version: "live-quote-curation-v1",
            selected: src("ibkr", 190.1, "DELAYED", "selected", null),
            selection_reason:
              "ibkr: feed DELAYED, vendor event time, health HEALTHY, quality VALID",
            alternatives: [
              src(
                "yahoo_market",
                190.3,
                "UNKNOWN",
                "feed UNKNOWN ranks below DELAYED",
                0.105,
              ),
            ],
            findings: [],
          },
        ],
      }),
    });
    render(<CuratedPanel />);
    expect((await screen.findByTestId("selected-provider")).textContent).toBe(
      "ibkr",
    );
    expect(screen.getByTestId("alternative").textContent).toMatch(
      /yahoo_market .*feed UNKNOWN ranks below DELAYED/,
    );
    expect(screen.getByTestId("curated-row").textContent).toMatch(
      /vendor event time/,
    );
  });
  it("the IBKR gateway panel explains a missing installation with the official download page", async () => {
    mockRoutes({
      "GET /data-sources": envelope({
        sources: {
          ibkr: {
            status: "BLOCKED_NETWORK",
            detail: "IB_GATEWAY_NOT_INSTALLED",
            gateway: {
              state: "IB_GATEWAY_NOT_INSTALLED",
              host: "127.0.0.1",
              port: 4002,
              client_id: 1,
              installed: false,
              install_paths: [],
              version: null,
              process: null,
              port_open: null,
              environment: "PAPER_BY_PORT_CONVENTION",
              read_only: "NOT_VERIFIED",
              detail: "no installation",
              guide: "IB Gateway is not installed.",
              official_download:
                "https://www.interactivebrokers.com/en/trading/ibgateway-stable.php",
            },
          },
        },
      }),
    });
    render(<DataSourcesPanel />);
    expect((await screen.findByTestId("gateway-state")).textContent).toBe(
      "IB_GATEWAY_NOT_INSTALLED",
    );
    const link = screen.getByText(
      /Official IB Gateway download/,
    ) as HTMLAnchorElement;
    expect(link.href).toBe(
      "https://www.interactivebrokers.com/en/trading/ibgateway-stable.php",
    );
    expect(screen.getByTestId("gateway-ibkr").textContent).not.toMatch(
      /password/i,
    );
  });
  it("options intelligence states its limits, alerts and uncertain flow", async () => {
    mockRoutes(DATA["options-intel"]!);
    render(<OptionsIntelPage />);
    expect((await screen.findByTestId("oi-disclaimer")).textContent).toMatch(
      /UNCALIBRATED/,
    );
    expect((await screen.findByTestId("oi-alerts")).textContent).toMatch(
      /ELEVATED/,
    );
    expect((await screen.findByTestId("flow-uncertain")).textContent).toMatch(
      /FLOW_DIRECTION_UNCERTAIN/,
    );
    expect((await screen.findByTestId("group-energy")).textContent).toMatch(
      /no registered stock/,
    );
    expect(
      (await screen.findByTestId("oi-provider-orats")).textContent,
    ).toMatch(/BLOCKED_CREDENTIALS/);
    expect((await screen.findAllByTestId("cal-row")).length).toBe(1);
  });
  it("prediction markets are labelled as not forecasts", async () => {
    mockRoutes(DATA.prediction!);
    render(<PredictionMarketsPage />);
    expect((await screen.findByTestId("not-forecast")).textContent).toMatch(
      /not a forecast/,
    );
  });
});

describe("technical page timeframe tabs", () => {
  it("requests the chosen timeframe (4h is derived server-side)", async () => {
    const seen: string[] = [];
    mockFetch((_path, _init, url) => {
      seen.push(url.search);
      return json(
        envelope({
          instrument_id: 2,
          symbol: "NVDA",
          timeframe: "4h",
          bars_used: 1,
          rows: [TECH_ROW],
          latest: TECH_ROW,
          forming_bar: null,
          benchmark: "SPX",
          params: {},
        }),
      );
    });
    render(<TechnicalPage id="2" />);
    fireEvent.click(await screen.findByRole("tab", { name: "4h" }));
    await waitFor(() =>
      expect(seen.some((p) => p.includes("timeframe=4h"))).toBe(true),
    );
  });
});
