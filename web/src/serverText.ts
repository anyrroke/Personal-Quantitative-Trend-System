/** English for the fixed Chinese texts the server puts in its data (labels, reasons, notes).
 * Applied to response data only in English mode (api/client.parseEnvelope). Only an exact
 * phrase or one of the known sentence patterns is replaced; anything else - news titles,
 * tickers, numbers, codes - passes through unchanged. */
import { getLang } from "./i18n";

const PHRASE: Record<string, string> = {
  // hint (pqp.intelligence.hint)
  买入提示: "Buy watch",
  偏多观察: "Lean buy",
  中性: "Neutral",
  偏空观察: "Lean sell",
  卖出提示: "Sell watch",
  "数据不足, 不给提示": "Insufficient data, no hint",
  估值: "Valuation",
  价格动量: "Momentum",
  期权情绪: "Options sentiment",
  新闻: "News",
  个股风险: "Stock risk",
  "个股风险 R4 (EXIT_THESIS_INVALIDATED): 强制卖出提示":
    "Stock risk R4 (EXIT_THESIS_INVALIDATED): forced sell watch",
  "严重高估且动量分 < 40: 至少偏空观察":
    "Severely overvalued and momentum < 40: at least lean sell",
  "估值缺失: 最多偏多观察": "Valuation missing: at most lean buy",
  "个股风险未知: 最多偏多观察": "Stock risk unknown: at most lean buy",
  "入场状态未知: 最多偏多观察": "Entry state unknown: at most lean buy",
  "大盘风险 R4: 不给买入档": "Market risk R4: no buy tier",
  "大盘风险未知: 最多偏多观察": "Market risk unknown: at most lean buy",
  "个股风险升到 R3 或以上": "Stock risk rises to R3 or higher",
  "动量分跌破 50": "Momentum score falls below 50",
  "个股风险回落到 R2 或以下": "Stock risk falls back to R2 or lower",
  "估值回到 FAIRLY_VALUED 或更便宜":
    "Valuation back to FAIRLY_VALUED or cheaper",
  "动量分回到 50 以上": "Momentum score back above 50",
  // instrument kinds
  股票: "Stock",
  基金: "Fund",
  指数: "Index",
  期货: "Future",
  期权: "Option",
  加密货币: "Crypto",
  外汇: "FX",
  // risk-model factors / sectors / styles
  科技: "Technology",
  金融: "Financials",
  能源: "Energy",
  医疗: "Health care",
  工业: "Industrials",
  可选消费: "Consumer discretionary",
  必选消费: "Consumer staples",
  公用事业: "Utilities",
  材料: "Materials",
  地产: "Real estate",
  通信: "Communication",
  动量: "Momentum",
  价值: "Value",
  质量: "Quality",
  低波动: "Low volatility",
  小盘: "Small cap",
  大盘: "Market",
  市场超额: "Market excess return",
  "规模(小减大)": "Size (small minus big)",
  "价值(高减低)": "Value (high minus low)",
  "盈利(强减弱)": "Profitability (robust minus weak)",
  "投资(保守减激进)": "Investment (conservative minus aggressive)",
  "2008 金融危机": "2008 financial crisis",
  "2018 四季度加息下跌": "Q4 2018 rate-hike sell-off",
  "2020 新冠暴跌": "2020 COVID crash",
  "2022 加息熊市": "2022 rate-hike bear market",
  // momentum / entry safety / quadrants (pqp.factors)
  趋势: "Trend",
  相对强弱: "Relative strength",
  量能: "Volume",
  突破: "Breakout",
  振荡确认: "Oscillator confirmation",
  波动率标准化收益: "Volatility-scaled return",
  均线排列: "Moving-average alignment",
  相对市场强弱: "Strength vs market",
  相对行业强弱: "Strength vs sector",
  "MACD 柱": "MACD histogram",
  "VWAP 偏离": "VWAP deviation",
  方向性量能: "Directional volume",
  量价背离: "Price-volume divergence",
  突破确认: "Breakout confirmation",
  趋势结构: "Trend structure",
  均线延伸: "Stretch from moving average",
  支撑距离: "Distance to support",
  波动率: "Volatility",
  过热程度: "Overheating",
  市场与行业环境: "Market and sector backdrop",
  回撤保护上限: "Drawdown-protection cap",
  状态上限: "State cap",
  "趋势健康、位置合理,可进入后续评级与风控评估":
    "Healthy trend at a reasonable level: go on to rating and risk checks",
  "动量强但位置过热或追高,等待回踩或整理":
    "Strong momentum but overheated or chasing: wait for a pullback or consolidation",
  "位置合理但缺乏动能,观察并等待动能确认":
    "Reasonable level but little momentum: watch and wait for confirmation",
  "动量弱且位置不安全,回避": "Weak momentum at an unsafe level: avoid",
  "上升趋势中的正常回踩,止损位较明确":
    "Normal pullback in an uptrend; the stop level is clear",
  "下跌趋势中的弱反弹:量能不足,仍在下降均线之下":
    "Weak bounce in a downtrend: low volume, still below falling moving averages",
  "价格偏低但趋势仍在恶化;基本面未检查(数据不可用)":
    "Price looks low but the trend is still worsening; fundamentals not checked (no data)",
  "追高风险:价格远离短期均线或支撑,止损距离过大":
    "Chasing risk: price far above short-term averages or support, stop too far away",
  没有明确的位置优势: "No clear advantage in the price level",
  "基本面数据不可用,未扣分": "Fundamentals unavailable, no deduction",
  "分数主要依赖单一因子族(NARROW_SUPPORT)":
    "Score relies mainly on one factor family (NARROW_SUPPORT)",
  "数据不足,至少一个评分被拒绝":
    "Insufficient data: at least one score was rejected",
  "至少一个评分处于中间区间,没有明确结论":
    "At least one score is in the middle range: no clear conclusion",
  "权重与阈值未经历史验证(UNVALIDATED)":
    "Weights and thresholds not validated on history (UNVALIDATED)",
  "本库不生成买入、卖出或仓位建议":
    "This library gives no buy, sell or position advice",
  "扫描结果和四象限只是分类,不构成买卖建议":
    "Scan results and quadrants are classifications only, not buy or sell advice",
};

const SIDE: Record<string, string> = {
  偏多: "bullish",
  偏空: "bearish",
  中性: "neutral",
};

const PATTERNS: [RegExp, (m: RegExpMatchArray) => string][] = [
  [
    /^(.+?)(偏多|偏空|中性) \(原始值 (.*), 置信度 ([0-9.]+), 来源 (.*)\)$/,
    (m) =>
      `${PHRASE[m[1]!] ?? m[1]} ${SIDE[m[2]!]} (raw ${m[3]}, confidence ${m[4]}, source ${m[5]})`,
  ],
  [
    /^估值状态 (.+): 不给买入档$/,
    (m) => `Valuation status ${m[1]}: no buy tier`,
  ],
  [
    /^个股风险 (\S+) 高于 R2: 不给买入档$/,
    (m) => `Stock risk ${m[1]} above R2: no buy tier`,
  ],
  [/^入场状态 (.+): 不给买入档$/, (m) => `Entry state ${m[1]}: no buy tier`],
  [/^估值转为 (.+)$/, (m) => `Valuation turns ${m[1]}`],
  [/^入场状态变为 (.+)$/, (m) => `Entry state becomes ${m[1]}`],
  [/^主成分 (\d+)$/, (m) => `Principal component ${m[1]}`],
  [/^拒绝评分: (.+)$/, (m) => `Score rejected: ${m[1]}`],
  [
    /^(.+)族方向相反, 贡献 ([+-][0-9.]+) 分$/,
    (m) => `${PHRASE[m[1]!] ?? m[1]} family points the other way, ${m[2]} pts`,
  ],
  [
    /^(.*?)(\S+) 贡献 ([+-][0-9.]+) 分$/,
    (m) => `${m[1]}${PHRASE[m[2]!] ?? m[2]} contributes ${m[3]} pts`,
  ],
  [
    /^(.+) ([0-9]+) 生效,调整 ([+-][0-9.]+) 分$/,
    (m) => `${PHRASE[m[1]!] ?? m[1]} ${m[2]} applied, ${m[3]} pts`,
  ],
];

export function serverEn(text: string): string {
  const p = PHRASE[text];
  if (p) return p;
  if (!/[\u4e00-\u9fa5]/.test(text)) return text;
  for (const [re, f] of PATTERNS) {
    const m = text.match(re);
    if (m) return f(m);
  }
  return text;
}

/** Deep copy of `data` with server phrases in English (English mode only). */
export function localiseData<T>(data: T): T {
  if (getLang() !== "en") return data;
  const walk = (v: unknown): unknown => {
    if (typeof v === "string") return serverEn(v);
    if (Array.isArray(v)) return v.map(walk);
    if (v && typeof v === "object") {
      const out: Record<string, unknown> = {};
      for (const [k, x] of Object.entries(v)) out[k] = walk(x);
      return out;
    }
    return v;
  };
  return walk(data) as T;
}
