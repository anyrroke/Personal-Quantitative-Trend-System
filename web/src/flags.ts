import { getLang } from "./i18n";
/** Server flags (machine codes such as "MOMENTUM:5m:MISSING") -> plain Chinese for the page.
 * The raw code stays available as a tooltip and in the "原始代码" details. Unknown codes are
 * translated word by word, so a new flag is never shown as a bare code only. */

export type FlagTone = "info" | "warn" | "bad";
export interface FlagText {
  code: string;
  text: string;
  tone: FlagTone;
}

const EXACT: Record<string, [string, string, FlagTone]> = {
  CTA_COLLECTING: [
    "正在拉取行情（首次较慢）",
    "Fetching market data (first load is slow)",
    "info",
  ],
  CTA_BACKTEST_RUNNING: ["回测正在计算", "Back-test still running", "info"],
  SIMULATED_POSITIONS_ONLY: [
    "仅模拟仓位，不会下单",
    "Simulated positions only; no orders",
    "info",
  ],
  SOME_SYMBOLS_UNAVAILABLE: [
    "部分股票取数失败",
    "Some symbols could not be loaded",
    "warn",
  ],
  SURVIVORSHIP_BIAS_PRESENT: [
    "存在幸存者偏差（只含今天仍在交易的股票）",
    "Survivorship bias present (only names still trading today)",
    "warn",
  ],
  SIMULATED_COSTS: [
    "成本、滑点、冲击为模型假设",
    "Costs, slippage and impact are model assumptions",
    "info",
  ],
  REAL_HISTORICAL_DATA: [
    "使用真实历史行情（Yahoo 延迟）",
    "Real historical prices (Yahoo, delayed)",
    "info",
  ],
  DRAWDOWN_FROM_ONE_YEAR_SIMULATION: [
    "回撤来自近一年模拟",
    "Drawdown from a one-year simulation",
    "info",
  ],
  EXTENDED_HOURS_AGAINST_SHORT_TERM: [
    "盘前盘后走势与短线相反（只削弱短线）",
    "Extended hours against the short-term view (only damps it)",
    "warn",
  ],
  SHORT_TERM_AGAINST_LONG_TERM: [
    "短线与长线方向相反",
    "Short-term view against the long-term view",
    "warn",
  ],
  ADJ_CLOSE_PARTLY_MISSING: [
    "部分复权价缺失",
    "Some adjusted closes missing",
    "warn",
  ],
  HYPOTHETICAL_PORTFOLIO: [
    "假设组合（不是真实持仓）",
    "Hypothetical portfolio (not real holdings)",
    "info",
  ],
  NOT_PERSISTED: [
    "未保存（重启后丢失）",
    "Not saved (lost on restart)",
    "info",
  ],
  IN_MEMORY_NON_PERSISTENT: [
    "仅存于内存，重启后丢失",
    "In memory only, lost on restart",
    "info",
  ],
  MODEL_COMPUTED_GREEKS: [
    "希腊值由模型计算",
    "Greeks computed by model",
    "info",
  ],
  CURATED_SELECTION: ["人工挑选的列表", "Curated selection", "info"],
  EQUAL_WEIGHT: ["等权重", "Equal weight", "info"],
  BETA_SELF_COMPUTED_1Y: [
    "贝塔为自算（一年周收益）",
    "Beta self-computed (1 year weekly)",
    "info",
  ],
  INSUFFICIENT_HISTORY: ["历史数据不够长", "History too short", "warn"],
  SHORT_HISTORY: ["历史较短", "Short history", "warn"],
  HISTORY_MISSING: ["缺历史数据", "History missing", "warn"],
  NEWS_NOT_AVAILABLE: ["没有新闻数据", "No news data", "warn"],
  BENCHMARK_UNAVAILABLE: ["没有对比基准", "No benchmark", "warn"],
  NO_SOURCE: ["没有数据源", "No data source", "warn"],
  NO_DATA_SOURCE_CONFIGURED: [
    "未配置数据源",
    "No data source configured",
    "warn",
  ],
  NO_PERMISSION: ["没有权限", "No permission", "warn"],
  NOT_CONFIGURED: ["未配置", "Not configured", "warn"],
  NOT_VERIFIED: ["未复核", "Not verified", "info"],
  NOT_CHECKED: ["未核对", "Not checked", "info"],
  MARKET_DATA_SUBSCRIPTION_REQUIRED: [
    "需要行情订阅",
    "Market data subscription required",
    "warn",
  ],
  SOME_INSTRUMENTS_WITHOUT_ELIGIBLE_SOURCE: [
    "部分标的没有可用数据源",
    "Some instruments have no eligible source",
    "warn",
  ],
  // otm-scan-v1 (Deep OTM scanner)
  DELAYED_15_MIN: ["行情延迟约 15 分钟", "Quotes delayed ~15 minutes", "info"],
  UNOFFICIAL_SOURCE: ["非官方数据接口", "Unofficial data feed", "info"],
  NO_TRADE_LEVEL_DATA: ["没有逐笔成交数据", "No trade-level data", "info"],
  TRADE_LEVEL_DATA_UNAVAILABLE: [
    "没有逐笔成交，单笔权利金无法计算",
    "No trade-level data: single-trade premium unavailable",
    "info",
  ],
  FLOW_DIRECTION_UNKNOWN: [
    "资金方向无法确认（没有主动买卖数据）",
    "Flow direction unknown (no aggressor data)",
    "warn",
  ],
  UNCALIBRATED_RULES: ["规则未经校准", "Rules not calibrated", "info"],
  HISTORY_UNAVAILABLE: [
    "还没有之前交易日的快照",
    "No earlier session snapshots yet",
    "warn",
  ],
  SOURCE_TIMESTAMP_MISMATCH: [
    "现价与期权数据的时间不一致",
    "Spot and option data times differ",
    "warn",
  ],
  OPTION_DATA_FROM_EARLIER_SESSION: [
    "期权成交量和 Greeks 来自上一个交易日",
    "Option volume and Greeks are from an earlier session",
    "warn",
  ],
  SPOT_TIME_UNKNOWN: ["现价时间未知", "Spot time unknown", "warn"],
  OPTION_TRADE_TIME_UNKNOWN: [
    "期权成交时间未知",
    "Option trade time unknown",
    "warn",
  ],
  SPOT_UNAVAILABLE: ["没有标的现价", "No underlying price", "warn"],
  FALLBACK_PROVIDER: [
    "Cboe 不可用，改用 Yahoo 备用源",
    "Cboe unavailable: Yahoo fallback used",
    "warn",
  ],
  GREEKS_MODEL_COMPUTED: ["希腊值由模型计算", "Greeks model-computed", "info"],
  EXPIRIES_LIMITED_70_DAYS: [
    "只含 70 天内到期的合约",
    "Only expiries within 70 days",
    "info",
  ],
  DATA_SOURCE_UNAVAILABLE: [
    "期权数据源不可用",
    "Option data source unavailable",
    "warn",
  ],
  OTM_SCAN_COLLECTING: ["正在拉取期权链", "Fetching the option chain", "info"],
  DELTA_UNAVAILABLE: [
    "缺 Delta，无法按 Delta 分类",
    "No delta: not classified by delta",
    "warn",
  ],
  DELTA_MODEL_COMPUTED: [
    "Delta 由 IV 模型计算",
    "Delta computed from the IV",
    "info",
  ],
  VENDOR_DELTA_INCONSISTENT_WITH_SPOT: [
    "数据商 Delta 与当前现价不一致",
    "Vendor delta inconsistent with the current spot",
    "warn",
  ],
  DELTA_DISAGREES_WITH_PRICE_STATE: [
    "Delta 与价格位置矛盾",
    "Delta disagrees with the price state",
    "warn",
  ],
  DELTA_IS_NOT_PROBABILITY: [
    "Delta 不是盈利概率",
    "Delta is not a probability of profit",
    "info",
  ],
  DELTA_UNSTABLE_NEAR_EXPIRY: [
    "临近到期，Delta 不稳定",
    "Delta unstable near expiry",
    "warn",
  ],
  IV_UNAVAILABLE: ["缺隐含波动率", "IV unavailable", "warn"],
  ZERO_DTE: ["当天到期（0 DTE）", "Expires today (0 DTE)", "warn"],
  ZERO_OPEN_INTEREST: ["未平仓量为 0", "Zero open interest", "warn"],
  NO_VOLUME_TODAY: ["当天无成交", "No volume", "info"],
  CROSSED_QUOTE: [
    "买价高于卖价（报价异常）",
    "Bid above ask (bad quote)",
    "warn",
  ],
  NO_ASK: ["没有卖盘报价", "No ask", "info"],
  PRICE_FROM_LAST_TRADE: [
    "价格用最新成交价（无双边报价）",
    "Price from last trade (no two-sided quote)",
    "info",
  ],
  MIN_TICK_PRICE: ["价格接近最小报价单位", "Price at the minimum tick", "info"],
  NON_STANDARD_MULTIPLIER: [
    "非标准合约乘数",
    "Non-standard multiplier",
    "warn",
  ],
  ADJUSTED_CONTRACT_MULTIPLIER_UNVERIFIED: [
    "调整后合约，乘数未核实（按 100 计）",
    "Adjusted contract: multiplier unverified (100 assumed)",
    "warn",
  ],
  DAY_PREMIUM_FROM_LAST_PRICE: [
    "全日权利金按最新成交价估算",
    "Day premium from the last price",
    "info",
  ],
  DAY_PREMIUM_FROM_MID: [
    "全日权利金按中间价估算",
    "Day premium from the mid",
    "info",
  ],
  MULTI_LEG_DIRECTION_UNCONFIRMED: [
    "疑似多腿组合，方向无法确认",
    "Possible multi-leg: direction unconfirmed",
    "warn",
  ],
  IMPLAUSIBLE_IV_LOW: [
    "IV 低到不可信，已剔除",
    "Implausibly low IV removed",
    "warn",
  ],
  IMPLAUSIBLE_IV: ["IV 高到不可信", "Implausibly high IV", "warn"],
  NO_IV: ["没有隐含波动率", "No IV", "warn"],
  NO_TWO_SIDED_QUOTE: ["没有双边报价", "No two-sided quote", "warn"],
  NO_OPEN_INTEREST: ["没有未平仓数据", "No open interest", "warn"],
  UNVERIFIED_SIGNAL: [
    "研究信号，未经回测验证",
    "Research signal, not backtested",
    "info",
  ],
  NO_ADVICE: ["不是投资建议", "Not investment advice", "info"],
  PORTFOLIO_RISK_COLLECTING: [
    "正在拉取组合行情（首次较慢，页面会自动刷新）",
    "Fetching portfolio prices (first load is slow; the page refreshes itself)",
    "info",
  ],
  COORDINATION_COLLECTING: [
    "正在拉取策略信号（页面会自动刷新）",
    "Fetching strategy signals (the page refreshes itself)",
    "info",
  ],
  MODEL_WEIGHTS_UNPRICED: [
    "部分模型权重没有行情，按现金处理",
    "Some model weights have no prices and stay as cash",
    "warn",
  ],
  UNVERIFIED_MODEL: ["模型未经校准", "Uncalibrated model", "info"],
  SIMULATION_ONLY: [
    "仅模拟，不改变组合",
    "Simulation only; portfolio unchanged",
    "info",
  ],
  NO_EXECUTION: ["平台不会下单", "The platform never places orders", "info"],
  USER_ENTERED_HOLDINGS: [
    "持仓为手工录入，未连接券商",
    "Holdings are user-entered; no broker feed",
    "info",
  ],
  WHAT_IF_COPY: ["假设副本", "What-if copy", "info"],
  SIMULATED_TARGET_WEIGHTS: [
    "目标权重为模拟",
    "Simulated target weights",
    "info",
  ],
  INSUFFICIENT_DATA: ["数据不足", "Insufficient data", "warn"],
  INSUFFICIENT_DATA_FORCED_SELL_ONLY: [
    "数据不足：只保留风险提示",
    "Insufficient data: risk warning only",
    "warn",
  ],
  COMPONENT_CONFLICT: [
    "各项分量方向不一致（有的偏多、有的偏空）",
    "Components disagree (some bullish, some bearish)",
    "warn",
  ],
  HINT_VALUATION_UNVERIFIED_OPT_IN: [
    "已开启估值参与提示（估值模型未经独立复核）",
    "Valuation used in the hint (model not independently reviewed)",
    "info",
  ],
  VALUATION_IN_DECISIONS_DISABLED: [
    "估值未参与提示（开关未打开）",
    "Valuation not used in the hint (switch off)",
    "info",
  ],
  VALUATION_COLLECTING: [
    "估值数据采集中，稍后刷新",
    "Collecting valuation data, refresh shortly",
    "warn",
  ],
  STOCK_PAGE_COLLECTING: [
    "数据采集中，稍后刷新",
    "Collecting data, refresh shortly",
    "warn",
  ],
  VALUATION_UNVERIFIED: [
    "估值模型未经独立复核",
    "Valuation model not independently reviewed",
    "info",
  ],
  MARKET_CONTEXT_INSUFFICIENT_DATA: [
    "大盘环境数据不足",
    "Market context: insufficient data",
    "warn",
  ],
  MARKET_CONTEXT_PARTIAL: [
    "大盘环境数据不全",
    "Market context incomplete",
    "warn",
  ],
  MARKET_CONTEXT_UNAVAILABLE: [
    "没有大盘环境数据",
    "No market context data",
    "warn",
  ],
  UNVERIFIED_MARKET_CONTEXT: [
    "大盘环境数据未经复核",
    "Market context not verified",
    "info",
  ],
  UNVERIFIED_MARKET_DATA: [
    "行情数据未经复核",
    "Market data not verified",
    "info",
  ],
  UNOFFICIAL_MARKET_DATA: [
    "非官方行情源",
    "Unofficial market data source",
    "info",
  ],
  READ_ONLY_MARKET_DATA: [
    "只读行情，不能下单",
    "Read-only market data, no orders",
    "info",
  ],
  REAL_PROVIDER_DATA: ["真实数据源", "Real data source", "info"],
  DELAYED_QUOTES: [
    "延迟行情（约 15 分钟）",
    "Delayed quotes (about 15 min)",
    "info",
  ],
  DELAYED_FROZEN: [
    "延迟行情（收盘冻结价）",
    "Delayed quotes (frozen at close)",
    "info",
  ],
  FEED_TYPE_UNKNOWN: [
    "行情实时性未知（数据源未说明是实时还是延迟）",
    "Feed timeliness unknown (source does not say real-time or delayed)",
    "warn",
  ],
  PRICE_FROZEN: ["价格为收盘冻结价", "Price frozen at close", "info"],
  STALE_DATA: ["数据过期", "Stale data", "warn"],
  STALE_PRICE: ["价格过期", "Stale price", "warn"],
  STALE_FINANCIALS: ["财报过期", "Stale financials", "warn"],
  SUSPECT_DATA: ["数据可疑", "Suspect data", "bad"],
  PRICE_DIVERGENCE: ["不同来源价格不一致", "Sources disagree on price", "bad"],
  SINGLE_QUOTE_PROVIDER: [
    "只有一个行情源，无法交叉核对",
    "Single quote source, no cross-check",
    "info",
  ],
  FUNDAMENTALS_NOT_AVAILABLE: [
    "没有基本面数据",
    "No fundamentals data",
    "warn",
  ],
  SECTOR_BENCHMARK_MISSING: ["缺行业对比基准", "No sector benchmark", "warn"],
  SECTOR_BENCHMARK_NOT_COLLECTED: [
    "行业基准 ETF 未采集",
    "Sector benchmark ETF not collected",
    "warn",
  ],
  SECTOR_UNMAPPED: [
    "行业未归类，无行业基准",
    "Sector not mapped, no sector benchmark",
    "info",
  ],
  MARKET_BENCHMARK_MISSING: ["缺大盘对比基准", "No market benchmark", "warn"],
  RS_BENCHMARK_MISSING: [
    "缺相对强弱基准",
    "No relative-strength benchmark",
    "warn",
  ],
  RSI_1H_MISSING: ["缺 1 小时 RSI", "No 1-hour RSI", "warn"],
  VOLUME_MISSING: ["缺成交量", "No volume", "warn"],
  NO_FINANCIAL_STATEMENTS: [
    "没有 SEC 财报（ETF、指数或非美股）",
    "No SEC statements (ETF, index or non-US)",
    "info",
  ],
  FINANCIALS_NOT_CONFIGURED: [
    "未配置财报数据源",
    "Financials source not configured",
    "warn",
  ],
  NO_ANALYST_CONSENSUS: ["没有分析师一致预期", "No analyst consensus", "warn"],
  STREET_FEWER_THAN_2_METHODS: [
    "可用估值方法少于 2 个，不给综合结论",
    "Fewer than 2 valuation methods, no composite",
    "warn",
  ],
  CROSSCHECK_DISAGREE: [
    "数据核对不一致，估值暂停",
    "Data cross-check failed, valuation withheld",
    "bad",
  ],
  GROWTH_LIMITED: ["增长率已按规则封顶", "Growth rate capped by rule", "info"],
  SHORT_TERM_BORROWINGS_NOT_REPORTED: [
    "财报未披露短期借款（按 0）",
    "Short-term borrowings not reported (taken as 0)",
    "info",
  ],
  DEBT_NOT_REPORTED: ["财报未披露有息负债", "Debt not reported", "warn"],
  SHARES_NOT_REPORTED: ["财报未披露股数", "Share count not reported", "warn"],
  BASIC_SHARES_USED: [
    "用基本股数代替稀释股数",
    "Basic shares used instead of diluted",
    "info",
  ],
  TAX_RATE_STATUTORY_FALLBACK: [
    "税率用法定税率代替",
    "Statutory tax rate used",
    "info",
  ],
  MODEL_UNVALIDATED: ["模型未经回测验证", "Model not backtested", "info"],
  PARAMETERS_UNVALIDATED: [
    "参数未经回测验证",
    "Parameters not backtested",
    "info",
  ],
  SEVERELY_OVERVALUED: ["严重高估", "Severely overvalued", "bad"],
  NO_DATA: ["没有数据", "No data", "warn"],
  NO_DATA_YET: ["还没有数据", "No data yet", "warn"],
  NO_BARS: ["没有 K 线数据", "No bars", "warn"],
  NO_DAILY_BARS: ["没有日线数据", "No daily bars", "warn"],
  NO_PRICE: ["没有价格", "No price", "warn"],
  NO_MARKET_PRICE: ["没有市场价格", "No market price", "warn"],
  NEWS_FEED_UNAVAILABLE: ["新闻源不可用", "News feed unavailable", "warn"],
  BROKER_DATA_NOT_CONFIGURED: [
    "未配置券商行情",
    "Broker data not configured",
    "info",
  ],
  SOME_INPUTS_UNAVAILABLE: ["部分输入缺失", "Some inputs missing", "warn"],
  SOME_SECTIONS_UNAVAILABLE: [
    "部分板块没有数据",
    "Some sections have no data",
    "warn",
  ],
  RATE_LIMITED: [
    "数据源限流，稍后再试",
    "Source rate-limited, try later",
    "warn",
  ],
  CIRCUIT_OPEN: [
    "数据源连续出错，暂时停用",
    "Source paused after repeated errors",
    "warn",
  ],
  IBKR_NOT_CONNECTED_YET: ["盈透尚未连接", "IBKR not connected yet", "info"],
  IB_GATEWAY_NOT_RUNNING: [
    "IB Gateway 未运行",
    "IB Gateway not running",
    "info",
  ],
  PIT_UNPROVEN: [
    "时间点数据未经证明（可能含事后信息）",
    "Point-in-time not proven (may include later data)",
    "info",
  ],
  PIT_VIOLATION: [
    "时间点违规：用了当时还不知道的数据",
    "Point-in-time violation: used data not yet known",
    "bad",
  ],
  LATEST_VINTAGE_ONLY: [
    "只有最新一版数据（无历史版本）",
    "Latest vintage only (no history)",
    "info",
  ],
  BREADTH_IS_PROXY: ["市场宽度为近似值", "Market breadth is a proxy", "info"],
  HIGH_VOLATILITY: ["波动率高", "High volatility", "warn"],
  RISK_ON: ["风险偏好上升", "Risk-on", "info"],
  RISK_OFF: ["避险情绪", "Risk-off", "warn"],
  TRENDING_UP: ["上升趋势", "Uptrend", "info"],
  TRENDING_DOWN: ["下降趋势", "Downtrend", "warn"],
  RANGE_BOUND: ["区间震荡", "Range-bound", "info"],
  VALUE_TRAP: ["疑似价值陷阱", "Possible value trap", "warn"],
  MODEL_DISAGREEMENT: [
    "各估值方法分歧大",
    "Valuation methods disagree widely",
    "warn",
  ],
  MODEL_DIRECTION_CONFLICT: [
    "各估值方法方向不一致",
    "Valuation methods point different ways",
    "warn",
  ],
};

/** "KEY:detail" flags: the key gives the subject, the detail is translated. */
const PREFIX: Record<string, string> = {
  TIMEFRAME_MISSING: "缺少周期",
  NO_INTRADAY: "没有日内数据",
  SHORT_HISTORY: "历史太短",
  MISSING_SESSIONS: "缺少交易日",
  MOMENTUM: "价格动量",
  ENTRY_SAFETY: "入场安全",
  SECTOR_BENCHMARK: "行业基准",
  NON_FINITE_RESULT: "计算结果无效",
  MODEL_DISAGREEMENT: "各估值方法分歧",
  VALUATION_UNVERIFIED: "估值未经复核",
  NEWS: "新闻",
  OPTIONS: "期权",
  RISK: "风险",
  MARKET_CONTEXT: "大盘环境",
};

const TF: Record<string, string> = {
  "1m": "1 分钟线",
  "5m": "5 分钟线",
  "15m": "15 分钟线",
  "1h": "1 小时线",
  "1d": "日线",
};

const WORD: Record<string, string> = {
  MISSING: "缺失",
  NOT: "未",
  NO: "没有",
  AVAILABLE: "可用",
  CONFIGURED: "配置",
  DATA: "数据",
  INSUFFICIENT: "不足",
  STALE: "过期",
  UNVERIFIED: "未复核",
  VERIFIED: "已复核",
  PARTIAL: "部分",
  INVALID: "无效",
  PRICE: "价格",
  BARS: "K线",
  HISTORY: "历史",
  SHORT: "短",
  FAILED: "失败",
  REPORTED: "披露",
  BENCHMARK: "基准",
  SECTOR: "行业",
  MARKET: "市场",
  VALUATION: "估值",
  FUNDAMENTALS: "基本面",
  NEWS: "新闻",
  OPTIONS: "期权",
  QUOTE: "报价",
  QUOTES: "报价",
  DELAYED: "延迟",
  SOURCE: "数据源",
  UNAVAILABLE: "不可用",
  COLLECTING: "采集中",
  LIMITED: "受限",
  ERROR: "错误",
  OK: "正常",
  DISAGREE: "不一致",
  AGREE: "一致",
  ONLY: "仅",
  CHECK: "核对",
};

const PHRASE: [RegExp, string][] = [
  [/NOT_AVAILABLE/g, "UNAVAILABLE"],
  [/NOT_CONFIGURED/g, "NOTCONFIGURED"],
  [/NOT_REPORTED/g, "NOTREPORTED"],
  [/NOT_COLLECTED/g, "NOTCOLLECTED"],
];
const PHRASE_WORD: Record<string, string> = {
  NOTCONFIGURED: "未配置",
  NOTREPORTED: "未披露",
  NOTCOLLECTED: "未采集",
};

function words(raw: string): string {
  const code = PHRASE.reduce((c, [re, to]) => c.replace(re, to), raw);
  const parts = code.split("_");
  const out = parts.map(
    (p) =>
      WORD[p] ??
      PHRASE_WORD[p] ??
      (TF[p.toLowerCase()] ? TF[p.toLowerCase()] : null),
  );
  if (out.some((x) => x === null)) return raw; // keep the code rather than half-translate
  return out.join("");
}

function tone(code: string): FlagTone {
  if (/DISAGREE|VIOLATION|INVALID|SUSPECT|FAILED|ERROR/.test(code))
    return "bad";
  if (
    /MISSING|INSUFFICIENT|STALE|NOT_AVAILABLE|UNAVAILABLE|COLLECTING|NO_|PARTIAL/.test(
      code,
    )
  )
    return "warn";
  return "info";
}

const PREFIX_EN: Record<string, string> = {
  TIMEFRAME_MISSING: "Timeframe missing",
  NO_INTRADAY: "No intraday data",
  SHORT_HISTORY: "Short history",
  MISSING_SESSIONS: "Missing sessions",
  MOMENTUM: "Momentum",
  ENTRY_SAFETY: "Entry safety",
  SECTOR_BENCHMARK: "Sector benchmark",
  NON_FINITE_RESULT: "Invalid result",
  MODEL_DISAGREEMENT: "Valuation methods disagree",
  VALUATION_UNVERIFIED: "Valuation not reviewed",
  NEWS: "News",
  OPTIONS: "Options",
  RISK: "Risk",
  MARKET_CONTEXT: "Market context",
};
const TF_EN: Record<string, string> = {
  "1m": "1-minute bars",
  "5m": "5-minute bars",
  "15m": "15-minute bars",
  "1h": "1-hour bars",
  "1d": "daily bars",
};
const SRC_EN: Record<string, string> = {
  longbridge: "Longbridge",
  ibkr: "IBKR",
  yahoo: "Yahoo",
};

/** "NOT_AVAILABLE" -> "Not available" (English fallback for codes without a text). */
function human(code: string): string {
  const t = code.replace(/_/g, " ").toLowerCase().trim();
  return t ? t[0]!.toUpperCase() + t.slice(1) : code;
}

function flagTextEn(code: string): FlagText {
  const exact = EXACT[code];
  if (exact) return { code, text: exact[1], tone: exact[2] };
  const i = code.indexOf(":");
  if (i < 0) return { code, text: human(code), tone: tone(code) };
  const key = code.slice(0, i);
  const rest = code.slice(i + 1);
  if (key === "MOMENTUM_LIVE_BARS") {
    const parts = rest.split(",").map((p) => {
      const [tf, src] = p.split("=");
      return `${TF_EN[tf ?? ""] ?? tf} from ${SRC_EN[src ?? ""] ?? src}`;
    });
    return {
      code,
      text: `Momentum uses broker data: ${parts.join(", ")}`,
      tone: "info",
    };
  }
  if (key.startsWith("CROSSCHECK_")) {
    const st = key.slice("CROSSCHECK_".length);
    const what =
      st === "DISAGREE"
        ? "mismatch"
        : st === "OK"
          ? "match"
          : human(st).toLowerCase();
    return { code, text: `Data check ${rest}: ${what}`, tone: tone(st) };
  }
  const subject = PREFIX_EN[key] ?? EXACT[key]?.[1] ?? human(key);
  if (key === "MOMENTUM") {
    const [tf, what] = rest.split(":");
    const t = TF_EN[tf ?? ""] ?? tf;
    return {
      code,
      text: `${subject}: ${t}${what ? ` ${human(what).toLowerCase()}` : ""}`,
      tone: tone(rest),
    };
  }
  if (key === "SECTOR_BENCHMARK")
    return { code, text: `${subject}: ${rest.split(" ")[0]}`, tone: "info" };
  const detail =
    EXACT[rest]?.[1] ?? (/^[A-Z0-9_]+$/.test(rest) ? human(rest) : rest);
  return { code, text: `${subject}: ${detail}`, tone: tone(code) };
}

export function flagText(code: string): FlagText {
  if (getLang() === "en") return flagTextEn(code);
  const exact = EXACT[code];
  if (exact) return { code, text: exact[0], tone: exact[2] };
  const i = code.indexOf(":");
  if (i > 0) {
    const key = code.slice(0, i);
    const rest = code.slice(i + 1);
    if (key === "MOMENTUM_LIVE_BARS") {
      const names: Record<string, string> = {
        longbridge: "长桥",
        ibkr: "盈透",
        yahoo: "Yahoo",
      };
      const parts = rest.split(",").map((p) => {
        const [tf, src] = p.split("=");
        return `${TF[tf ?? ""] ?? tf}来自${names[src ?? ""] ?? src}`;
      });
      return {
        code,
        text: `价格动量用券商行情：${parts.join("、")}`,
        tone: "info",
      };
    }
    if (key.startsWith("CROSSCHECK_")) {
      const st = key.slice("CROSSCHECK_".length);
      const what =
        st === "DISAGREE" ? "不一致" : st === "OK" ? "一致" : words(st);
      return { code, text: `数据核对 ${rest}：${what}`, tone: tone(st) };
    }
    const subject = PREFIX[key] ?? EXACT[key]?.[0] ?? words(key);
    if (key === "MOMENTUM") {
      const [tf, what] = rest.split(":");
      const t = TF[tf ?? ""] ?? tf;
      return {
        code,
        text: `${subject}：${t}${what ? (WORD[what] ?? what) : ""}`,
        tone: tone(rest),
      };
    }
    if (key === "SECTOR_BENCHMARK") {
      return { code, text: `${subject}：${rest.split(" ")[0]}`, tone: "info" };
    }
    const detail =
      EXACT[rest]?.[0] ?? (/^[A-Z0-9_]+$/.test(rest) ? words(rest) : rest);
    return { code, text: `${subject}：${detail}`, tone: tone(code) };
  }
  return { code, text: words(code), tone: tone(code) };
}

export const flagTexts = (codes: readonly string[]): FlagText[] =>
  codes.map(flagText);
