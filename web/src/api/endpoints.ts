// Typed functions for every endpoint in API contract v1 (sections 2 and 3).
import { get, post, type RequestOptions } from "./client";
import type {
  BacktestRequest,
  BacktestResult,
  BacktestSubmitted,
  TechnicalOut,
  OfficialDataOut,
  DataHealthOut,
  PreNewsOut,
  Bar,
  Envelope,
  Health,
  Instrument,
  InstrumentIntelligence,
  IngestionMonitoring,
  DataSourcesOut,
  CuratedOut,
  OiCalibration,
  OiOverview,
  OiUnderlying,
  DataQualityOut,
  FilingsOut,
  FinancialsOut,
  LiveBars,
  MacroOut,
  LiveQuote,
  NewsItem,
  OptionChainOut,
  PredictionMarketsOut,
  IntelligenceFeed,
  Job,
  MarketOverview,
  PortfolioAnalysisRequest,
  PortfolioReport,
  PortfolioRiskReport,
  ReportFull,
  ReportKind,
  ReportSummary,
  SizingRequest,
  SizingSuggestion,
  UserData,
  Valuation,
  WatchlistDetail,
  WatchlistSummary,
} from "./types";

export interface PageParams {
  limit?: number;
  cursor?: string | null;
}
export interface AsOfParams {
  as_of?: string | null;
}
type Opts = Pick<RequestOptions, "signal" | "timeoutMs">;

const enc = encodeURIComponent;

export const api = {
  // ---- auth ----
  login: (username: string, password: string, o?: Opts): Promise<Envelope<UserData>> =>
    post<UserData>("/auth/login", { username, password }, o),
  refresh: (o?: Opts): Promise<Envelope<UserData>> => post<UserData>("/auth/refresh", undefined, o),
  logout: (o?: Opts): Promise<Envelope<null>> => post<null>("/auth/logout", undefined, o),
  me: (o?: Opts): Promise<Envelope<UserData>> => get<UserData>("/auth/me", o),

  // ---- research ----
  health: (o?: Opts): Promise<Envelope<Health>> => get<Health>("/health", o),
  ingestionMonitoring: (o?: Opts): Promise<Envelope<IngestionMonitoring>> =>
    get<IngestionMonitoring>("/monitoring/ingestion", o),
  prenews: (o?: Opts): Promise<Envelope<PreNewsOut | null>> => get<PreNewsOut | null>("/prenews", o),
  dataHealth: (o?: Opts): Promise<Envelope<DataHealthOut | null>> =>
    get<DataHealthOut | null>("/data-health", o),
  officialData: (o?: Opts): Promise<Envelope<OfficialDataOut | null>> =>
    get<OfficialDataOut | null>("/official-data", o),
  dataSources: (o?: Opts): Promise<Envelope<DataSourcesOut>> => get<DataSourcesOut>("/data-sources", o),
  liveQuotes: (o?: Opts): Promise<Envelope<LiveQuote[]>> => get<LiveQuote[]>("/live/quotes", o),
  liveBars: (symbol: string, o?: Opts): Promise<Envelope<LiveBars | null>> =>
    get<LiveBars | null>(`/live/bars/${enc(symbol)}`, o),
  news: (p: { symbol?: string | null; category?: string | null; limit?: number } = {}, o?: Opts):
    Promise<Envelope<NewsItem[]>> =>
    get<NewsItem[]>("/news", { ...o, query: { symbol: p.symbol, category: p.category, limit: p.limit } }),
  options: (symbol: string, o?: Opts): Promise<Envelope<OptionChainOut | null>> =>
    get<OptionChainOut | null>(`/options/${enc(symbol)}`, o),
  predictionMarkets: (o?: Opts): Promise<Envelope<PredictionMarketsOut | null>> =>
    get<PredictionMarketsOut | null>("/prediction-markets", o),
  curated: (o?: Opts): Promise<Envelope<CuratedOut | null>> => get<CuratedOut | null>("/live/curated", o),
  optionsIntel: (o?: Opts): Promise<Envelope<OiOverview | null>> => get<OiOverview | null>("/options-intel", o),
  optionsIntelSymbol: (symbol: string, o?: Opts): Promise<Envelope<OiUnderlying | null>> =>
    get<OiUnderlying | null>(`/options-intel/${enc(symbol)}`, o),
  optionsCalibration: (o?: Opts): Promise<Envelope<OiCalibration | null>> =>
    get<OiCalibration | null>("/options-intel/calibration", o),
  macro: (o?: Opts): Promise<Envelope<MacroOut | null>> => get<MacroOut | null>("/macro", o),
  filings: (symbol: string | null, o?: Opts): Promise<Envelope<FilingsOut | null>> =>
    get<FilingsOut | null>("/filings", { ...o, query: { symbol } }),
  financials: (symbol: string, o?: Opts): Promise<Envelope<FinancialsOut | null>> =>
    get<FinancialsOut | null>(`/financials/${enc(symbol)}`, o),
  dataQuality: (o?: Opts): Promise<Envelope<DataQualityOut | null>> =>
    get<DataQualityOut | null>("/data-quality", o),
  marketOverview: (p: AsOfParams = {}, o?: Opts): Promise<Envelope<MarketOverview>> =>
    get<MarketOverview>("/market/overview", { ...o, query: { as_of: p.as_of } }),
  watchlists: (p: PageParams = {}, o?: Opts): Promise<Envelope<WatchlistSummary[]>> =>
    get<WatchlistSummary[]>("/watchlists", { ...o, query: { limit: p.limit, cursor: p.cursor } }),
  watchlist: (id: string, p: PageParams & AsOfParams = {}, o?: Opts): Promise<Envelope<WatchlistDetail>> =>
    get<WatchlistDetail>(`/watchlists/${enc(id)}`, {
      ...o,
      query: { as_of: p.as_of, limit: p.limit, cursor: p.cursor },
    }),
  instrument: (id: string, p: AsOfParams = {}, o?: Opts): Promise<Envelope<Instrument>> =>
    get<Instrument>(`/instruments/${enc(id)}`, { ...o, query: { as_of: p.as_of } }),
  bars: (id: string, p: PageParams & { interval?: string } = {}, o?: Opts): Promise<Envelope<Bar[]>> =>
    get<Bar[]>(`/instruments/${enc(id)}/bars`, {
      ...o,
      query: { interval: p.interval ?? "1d", limit: p.limit, cursor: p.cursor },
    }),
  technical: (id: string, p: { timeframe?: string; limit?: number } = {}, o?: Opts): Promise<Envelope<TechnicalOut>> =>
    get<TechnicalOut>(`/instruments/${enc(id)}/technical`, {
      ...o,
      query: { timeframe: p.timeframe ?? "1d", limit: p.limit },
    }),
  instrumentIntelligence: (id: string, p: AsOfParams = {}, o?: Opts): Promise<Envelope<InstrumentIntelligence>> =>
    get<InstrumentIntelligence>(`/instruments/${enc(id)}/intelligence`, { ...o, query: { as_of: p.as_of } }),
  valuation: (id: string, p: AsOfParams = {}, o?: Opts): Promise<Envelope<Valuation>> =>
    get<Valuation>(`/instruments/${enc(id)}/valuation`, { ...o, query: { as_of: p.as_of } }),
  submitBacktest: (body: BacktestRequest, o?: Opts): Promise<Envelope<BacktestSubmitted>> =>
    post<BacktestSubmitted>("/backtests", body, o),
  backtest: (runId: string, o?: Opts): Promise<Envelope<BacktestResult>> =>
    get<BacktestResult>(`/backtests/${enc(runId)}`, o),
  portfolio: (p: AsOfParams = {}, o?: Opts): Promise<Envelope<PortfolioReport>> =>
    get<PortfolioReport>("/portfolio", { ...o, query: { as_of: p.as_of } }),
  portfolioAnalysis: (body: PortfolioAnalysisRequest, o?: Opts): Promise<Envelope<PortfolioReport>> =>
    post<PortfolioReport>("/portfolio/analysis", body, o),
  portfolioRisk: (p: AsOfParams = {}, o?: Opts): Promise<Envelope<PortfolioRiskReport>> =>
    get<PortfolioRiskReport>("/portfolio/risk", { ...o, query: { as_of: p.as_of } }),
  sizing: (body: SizingRequest, o?: Opts): Promise<Envelope<SizingSuggestion>> =>
    post<SizingSuggestion>("/sizing", body, o),
  intelligenceFeed: (p: PageParams & AsOfParams = {}, o?: Opts): Promise<Envelope<IntelligenceFeed>> =>
    get<IntelligenceFeed>("/intelligence/feed", {
      ...o,
      query: { as_of: p.as_of, limit: p.limit, cursor: p.cursor },
    }),
  createReport: (kind: ReportKind, subject: string, o?: Opts): Promise<Envelope<ReportSummary>> =>
    post<ReportSummary>("/reports", { kind, subject }, o),
  reports: (p: PageParams = {}, o?: Opts): Promise<Envelope<ReportSummary[]>> =>
    get<ReportSummary[]>("/reports", { ...o, query: { limit: p.limit, cursor: p.cursor } }),
  report: (id: string, o?: Opts): Promise<Envelope<ReportFull>> => get<ReportFull>(`/reports/${enc(id)}`, o),
  submitWatchlistAnalysis: (watchlistId: string, o?: Opts): Promise<Envelope<Job>> =>
    post<Job>("/jobs/watchlist-analysis", { watchlist_id: watchlistId }, o),
  jobs: (o?: Opts): Promise<Envelope<Job[]>> => get<Job[]>("/jobs", o),
  job: (id: string, o?: Opts): Promise<Envelope<Job>> => get<Job>(`/jobs/${enc(id)}`, o),
};

export type Api = typeof api;
