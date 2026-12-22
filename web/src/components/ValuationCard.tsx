import { useEffect } from "react";
import {
  valuationApi,
  type StockValuation,
  type ValAssumption,
  type ValCrossCheck,
  type ValFundamentals,
  type StreetValuation,
} from "../api/stockValuation";
import { useResource } from "../state/useResource";
import { Panel } from "./Common";
import { pick, tr } from "../i18n";

const VERDICT = (): Record<string, string> =>
  pick<Record<string, string>>(
    {
      UNDERVALUED: "低估",
      FAIRLY_VALUED: "合理",
      OVERVALUED: "高估",
      SEVERELY_OVERVALUED: "严重高估（高于乐观情景）",
      INSUFFICIENT_DATA: "数据不足，不下结论",
      NOT_APPLICABLE: "不适用",
    },
    {
      UNDERVALUED: "Undervalued",
      FAIRLY_VALUED: "Fairly valued",
      OVERVALUED: "Overvalued",
      SEVERELY_OVERVALUED: "Severely overvalued (above the optimistic case)",
      INSUFFICIENT_DATA: "Not enough data, no conclusion",
      NOT_APPLICABLE: "Not applicable",
    },
  );
const SCENARIO = (): Record<string, string> =>
  pick<Record<string, string>>(
    { BEAR: "悲观", BASE: "中性", BULL: "乐观" },
    { BEAR: "Pessimistic", BASE: "Neutral", BULL: "Optimistic" },
  );
const ASSUMPTION = (): Record<string, string> =>
  pick<Record<string, string>>(
    {
      revenue_growth_y1_2: "营收增长（第 1–2 年）",
      operating_margin: "营业利润率",
      da_pct_revenue: "折旧摊销 / 营收",
      capex_pct_revenue: "资本开支 / 营收",
      capex_terminal_pct_revenue:
        "资本开支 / 营收（预测末年，v1.1 收敛到折旧）",
      nwc_pct_incremental_revenue: "营运资本 / 新增营收",
      tax_rate: "税率",
      terminal_growth: "永续增长",
      wacc: "WACC（折现率）",
    },
    {
      revenue_growth_y1_2: "Revenue growth (years 1–2)",
      operating_margin: "Operating margin",
      da_pct_revenue: "Depreciation & amortization / revenue",
      capex_pct_revenue: "Capital spending / revenue",
      capex_terminal_pct_revenue:
        "Capital spending / revenue (final forecast year, v1.1 converges to depreciation)",
      nwc_pct_incremental_revenue: "Working capital / new revenue",
      tax_rate: "Tax rate",
      terminal_growth: "Terminal growth",
      wacc: "WACC (discount rate)",
    },
  );
const FIELDS = (): [string, string][] => [
  ["revenue", tr("营收", "Revenue")],
  ["operating_income", tr("营业利润", "Operating income")],
  ["net_income", tr("净利润", "Net income")],
  ["free_cash_flow", tr("自由现金流", "Free cash flow")],
  ["cash", tr("现金+短期投资", "Cash + short-term investments")],
  ["total_debt", tr("有息负债", "Interest-bearing debt")],
];

const pct = (v: number | null | undefined): string =>
  v === null || v === undefined ? "—" : `${(v * 100).toFixed(1)}%`;
const money = (v: number | null | undefined): string =>
  v === null || v === undefined ? "—" : v.toFixed(2);
const big = (v: number | string | null | undefined): string =>
  typeof v !== "number" ? "—" : `${(v / 1e9).toFixed(2)}`;

function AssumptionRow({ a }: { a: ValAssumption }) {
  return (
    <tr>
      <td>{ASSUMPTION()[a.name] ?? a.name}</td>
      <td>{pct(a.bear)}</td>
      <td>
        <b>{pct(a.base)}</b>
      </td>
      <td>{pct(a.bull)}</td>
      <td className="small muted">{a.formula}</td>
    </tr>
  );
}

const ANCHOR = (): Record<string, string> =>
  pick<Record<string, string>>(
    {
      ncav: "净流动资产（NCAV，最保守）",
      tangible_book: "有形净资产",
      book: "账面净资产",
      epv: "盈利能力价值（EPV，不含增长）",
    },
    {
      ncav: "Net current asset value (NCAV, most conservative)",
      tangible_book: "Tangible book value",
      book: "Book value",
      epv: "Earnings power value (EPV, no growth)",
    },
  );
const TREND = (): [string, string][] => [
  ["revenue_growth", tr("营收增长", "Revenue growth")],
  ["gross_margin", tr("毛利率", "Gross margin")],
  ["operating_margin", tr("营业利润率", "Operating margin")],
  ["net_margin", tr("净利率", "Net margin")],
  ["fcf_margin", tr("自由现金流率", "Free cash flow margin")],
  ["roe", "ROE"],
  ["debt_to_equity", tr("负债/净资产", "Debt / equity")],
];

export function FundamentalsLadder({ f }: { f: ValFundamentals }) {
  const ratio = (v: number | string | null | undefined): string =>
    typeof v === "number" ? pct(v) : "—";
  return (
    <div data-testid="val-fundamentals">
      <h3 className="small">
        {tr(
          `基本面阶梯（${f.rule_version}，不需要预测的价值锚，未经回测验证）`,
          `Fundamentals ladder (${f.rule_version}, value anchors that need no forecast, not backtested)`,
        )}
      </h3>
      <table className="table small">
        <thead>
          <tr>
            <th>{tr("价值锚", "Value anchor")}</th>
            <th>{tr("每股", "Per share")}</th>
            <th>{tr("公式 / 缺失原因", "Formula / why missing")}</th>
          </tr>
        </thead>
        <tbody>
          {f.anchors.map((a) => (
            <tr key={a.name}>
              <td>{ANCHOR()[a.name] ?? a.name}</td>
              <td>{money(a.per_share)}</td>
              <td className="small muted">{a.reason ?? a.formula}</td>
            </tr>
          ))}
          <tr>
            <td>{tr("现价", "Current price")}</td>
            <td>
              <b>{money(f.price)}</b>
            </td>
            <td className="small muted">
              {tr("股数", "Shares")}{" "}
              {f.shares
                ? (f.shares / 1e6).toFixed(1) + tr(" 百万", " million")
                : "—"}
              {tr("（", " (")}
              {f.shares_source ?? tr("未知", "unknown")}
              {tr("）", ")")}
            </td>
          </tr>
        </tbody>
      </table>
      <p className="small">
        {tr("增长溢价（现价 − EPV）：", "Growth premium (price − EPV): ")}
        <b data-testid="val-premium">{money(f.growth_premium)}</b>
        {" · "}
        {tr(
          "市场隐含的永续增长率：",
          "Terminal growth implied by the market: ",
        )}
        <b data-testid="val-implied">{pct(f.implied_growth)}</b>
        <span className="muted">
          {tr(
            `（${f.implied_growth_formula}）`,
            ` (${f.implied_growth_formula})`,
          )}
        </span>
      </p>
      {f.trend.length > 0 && (
        <table className="table small" data-testid="val-trend">
          <thead>
            <tr>
              <th>{tr("财年", "Fiscal year")}</th>
              {TREND().map(([, label]) => (
                <th key={label}>{label}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {f.trend.map((t) => (
              <tr key={String(t.period_end)}>
                <td>{t.period_end}</td>
                {TREND().map(([k]) => (
                  <td key={k}>{ratio(t[k])}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {f.flags.length > 0 && (
        <p className="small muted">
          {tr("标记：", "Flags: ")}
          {f.flags.join(", ")}
        </p>
      )}
    </div>
  );
}

const METHOD = (): Record<string, string> =>
  pick<Record<string, string>>(
    {
      analyst_target: "分析师目标价（中位数）",
      forward_pe_sector: "明年预期每股收益 × 行业 ETF 市盈率",
      forward_pe_market: "明年预期每股收益 × 标普 500 市盈率",
      consensus_dcf: "一致预期驱动的 10 年 DCF",
      history_dcf: "历史规则 DCF（保守）",
    },
    {
      analyst_target: "Analyst price target (median)",
      forward_pe_sector: "Forward EPS × sector ETF P/E",
      forward_pe_market: "Forward EPS × S&P 500 P/E",
      consensus_dcf: "10-year DCF driven by consensus estimates",
      history_dcf: "History-rule DCF (conservative)",
    },
  );
const CONF = (): Record<string, string> =>
  pick<Record<string, string>>(
    { HIGH: "高", MEDIUM: "中", LOW: "低" },
    { HIGH: "High", MEDIUM: "Medium", LOW: "Low" },
  );
const CHECK = (): Record<string, string> =>
  pick<Record<string, string>>(
    { OK: "一致", DISAGREE: "不一致（不使用）", NOT_CHECKED: "未能核对" },
    {
      OK: "Agrees",
      DISAGREE: "Disagrees (not used)",
      NOT_CHECKED: "Could not check",
    },
  );

export function CrossCheckTable({ c }: { c: ValCrossCheck }) {
  return (
    <div data-testid="val-crosscheck">
      <h3 className="small">
        {tr(
          `数据核对（${c.rule_version}，差异超过 ${(c.threshold * 100).toFixed(0)}% 即不出估值）`,
          `Data cross-check (${c.rule_version}; no valuation if sources differ by more than ${(c.threshold * 100).toFixed(0)}%)`,
        )}
      </h3>
      <table className="table small">
        <thead>
          <tr>
            <th>{tr("项目", "Item")}</th>
            <th>{tr("主来源", "Main source")}</th>
            <th>{tr("核对来源", "Check source")}</th>
            <th>{tr("差异", "Difference")}</th>
            <th>{tr("结果", "Result")}</th>
          </tr>
        </thead>
        <tbody>
          {c.items.map((i) => (
            <tr key={i.item}>
              <td>{i.item}</td>
              <td>
                {i.primary?.toLocaleString() ?? "—"}
                {tr(`（${i.primary_source}）`, ` (${i.primary_source})`)}
              </td>
              <td>
                {i.other?.toLocaleString() ?? "—"}
                {tr(
                  `（${i.other_source ?? "无"}）`,
                  ` (${i.other_source ?? "none"})`,
                )}
              </td>
              <td>{pct(i.difference)}</td>
              <td className={i.status === "DISAGREE" ? "state-error" : ""}>
                {CHECK()[i.status] ?? i.status}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function StreetPanel({ s }: { s: StreetValuation }) {
  const ind = s.indicators as Record<string, number | null | undefined>;
  const recs = (s.indicators.recommendations ?? {}) as Record<string, number>;
  return (
    <div data-testid="val-street">
      <h3 className="small">
        {tr(
          `华尔街常用方法对照（${s.rule_version}，取中位数；未经回测验证）`,
          `Common Wall Street methods (${s.rule_version}, median taken; not backtested)`,
        )}
      </h3>
      <p>
        {tr("综合：", "Overall: ")}
        <b data-testid="val-street-verdict">
          {VERDICT()[s.verdict] ?? s.verdict}
        </b>
        {" · "}
        {tr("中位数", "Median")} <b>{money(s.central)}</b>
        {tr(
          `（区间 ${money(s.low)} – ${money(s.high)}）· 现价 ${money(s.price)}`,
          ` (range ${money(s.low)} – ${money(s.high)}) · Current price ${money(s.price)}`,
        )}
        <span className="muted small">
          {tr(
            `（现价低于中位数 ${(s.band * 100).toFixed(0)}% 以上为低估，高于 ${(s.band * 100).toFixed(0)}% 以上为高估）`,
            ` (undervalued if the price is more than ${(s.band * 100).toFixed(0)}% below the median, overvalued if more than ${(s.band * 100).toFixed(0)}% above)`,
          )}
        </span>
      </p>
      <table className="table small">
        <thead>
          <tr>
            <th>{tr("方法", "Method")}</th>
            <th>{tr("每股", "Per share")}</th>
            <th>{tr("可信度", "Confidence")}</th>
            <th>{tr("公式 / 缺失原因", "Formula / why missing")}</th>
          </tr>
        </thead>
        <tbody>
          {s.methods.map((m) => (
            <tr key={m.name}>
              <td>{METHOD()[m.name] ?? m.name}</td>
              <td>
                {money(m.value)}
                {m.low !== null && m.high !== null && (
                  <span className="muted small">
                    {" "}
                    {tr(
                      `（${money(m.low)} – ${money(m.high)}）`,
                      `(${money(m.low)} – ${money(m.high)})`,
                    )}
                  </span>
                )}
              </td>
              <td>{CONF()[m.confidence] ?? m.confidence}</td>
              <td className="small muted">{m.reason ?? m.formula}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="small muted">
        {tr(
          `远期市盈率 ${num2(ind.forward_pe)} · 当前市盈率 ${num2(ind.trailing_pe)} · EV/EBITDA ${num2(ind.ev_to_ebitda)} · PEG ${num2(ind.peg)} · 一致预期营收增长 今年 ${pct(ind.revenue_growth_current)} / 明年 ${pct(ind.revenue_growth_next)} · 评级 强买 ${recs.strongBuy ?? "—"} / 买 ${recs.buy ?? "—"} / 持有 ${recs.hold ?? "—"} / 卖 ${recs.sell ?? "—"} / 强卖 ${recs.strongSell ?? "—"}`,
          `Forward P/E ${num2(ind.forward_pe)} · Trailing P/E ${num2(ind.trailing_pe)} · EV/EBITDA ${num2(ind.ev_to_ebitda)} · PEG ${num2(ind.peg)} · Consensus revenue growth this year ${pct(ind.revenue_growth_current)} / next year ${pct(ind.revenue_growth_next)} · Ratings strong buy ${recs.strongBuy ?? "—"} / buy ${recs.buy ?? "—"} / hold ${recs.hold ?? "—"} / sell ${recs.sell ?? "—"} / strong sell ${recs.strongSell ?? "—"}`,
        )}
      </p>
      <p className="small muted">
        {tr(
          "周期股（如存储芯片）在盈利高点时，按行业平均市盈率会严重高估，请以中位数和分析师区间为主。",
          "For cyclical stocks (e.g. memory chips) at peak earnings, the sector-average P/E badly overstates value; rely mainly on the median and the analyst range.",
        )}
      </p>
      {s.flags.length > 0 && (
        <p className="small muted">
          {tr("标记：", "Flags: ")}
          {s.flags.join(", ")}
        </p>
      )}
    </div>
  );
}

const num2 = (v: number | null | undefined): string =>
  v === null || v === undefined ? "—" : v.toFixed(2);

export function ValuationBody({ d }: { d: StockValuation }) {
  const i = d.inputs;
  const r = d.report;
  const m = i.market;
  return (
    <>
      <p className="small muted">
        {i.company.name ?? i.company.symbol}
        {i.company.industry && ` · ${i.company.industry}`}
        {tr(
          ` · 规则 ${i.rule_version}（${i.calibration}，未经回测验证）· 来源 ${i.sources.join("、") || "—"}`,
          ` · Rule ${i.rule_version} (${i.calibration}, not backtested) · Sources ${i.sources.join(", ") || "—"}`,
        )}
      </p>
      {i.crosscheck && <CrossCheckTable c={i.crosscheck} />}
      {d.street && <StreetPanel s={d.street} />}
      {r ? (
        <div data-testid="val-report">
          <h3 className="small">
            {tr(
              "历史规则 DCF（dcf-input，三情景）",
              "History-rule DCF (dcf-input, three scenarios)",
            )}
          </h3>
          <p>
            {tr("结论：", "Conclusion: ")}
            <b data-testid="val-verdict">
              {VERDICT()[r.valuation_status] ?? r.valuation_status}
            </b>
            {r.current_price !== null &&
              tr(
                ` · 现价 ${money(r.current_price)}`,
                ` · Current price ${money(r.current_price)}`,
              )}
            {r.margin_of_safety !== null &&
              tr(
                ` · 安全边际 ${pct(r.margin_of_safety)}`,
                ` · Margin of safety ${pct(r.margin_of_safety)}`,
              )}
            {r.valuation_score !== null &&
              tr(
                ` · 便宜程度 ${r.valuation_score.toFixed(0)}/100`,
                ` · Cheapness ${r.valuation_score.toFixed(0)}/100`,
              )}
          </p>
          <table className="table small">
            <thead>
              <tr>
                <th>{tr("情景", "Scenario")}</th>
                <th>{tr("每股价值", "Value per share")}</th>
                <th>{tr("说明", "Notes")}</th>
              </tr>
            </thead>
            <tbody>
              {r.scenarios.map((s) => (
                <tr key={s.name}>
                  <td>{SCENARIO()[s.name] ?? s.name}</td>
                  <td>{money(s.fair_value)}</td>
                  <td className="small muted">
                    {s.status === "OK"
                      ? ""
                      : (r.scenario_reasons[s.name] ?? []).join("；")}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="state-error" data-testid="val-none">
          {tr(
            "这只股票没有可用的财报估值：",
            "No filing-based valuation is available for this stock: ",
          )}
          {[...i.notes, ...i.reasons].join(tr("；", "; ")) ||
            tr("原因未知", "reason unknown")}
        </p>
      )}
      {!i.applicable && i.reasons.length > 0 && r && (
        <p className="small state-error">{i.reasons.join("；")}</p>
      )}
      {i.assumptions.length > 0 && (
        <>
          <h3 className="small">
            {tr(
              "假设（由财报按固定公式推导，不是预测）",
              "Assumptions (derived from filings by fixed formulas, not forecasts)",
            )}
          </h3>
          <table className="table small" data-testid="val-assumptions">
            <thead>
              <tr>
                <th>{tr("假设", "Assumption")}</th>
                <th>{tr("悲观", "Pessimistic")}</th>
                <th>{tr("中性", "Neutral")}</th>
                <th>{tr("乐观", "Optimistic")}</th>
                <th>{tr("公式", "Formula")}</th>
              </tr>
            </thead>
            <tbody>
              {i.assumptions.map((a) => (
                <AssumptionRow key={a.name} a={a} />
              ))}
            </tbody>
          </table>
        </>
      )}
      <p className="small muted">
        {tr(
          `市场输入：现价 ${money(m.price?.value)}（${m.price?.source ?? "—"}，${m.price?.date ?? "—"}）· 10 年期美债 ${pct(m.risk_free?.value)}（${m.risk_free?.source ?? "—"}，${m.risk_free?.date ?? "—"}）· beta ${money(m.beta?.value)}（${m.beta?.source ?? "—"}）`,
          `Market inputs: price ${money(m.price?.value)} (${m.price?.source ?? "—"}, ${m.price?.date ?? "—"}) · 10-year US Treasury ${pct(m.risk_free?.value)} (${m.risk_free?.source ?? "—"}, ${m.risk_free?.date ?? "—"}) · beta ${money(m.beta?.value)} (${m.beta?.source ?? "—"})`,
        )}
      </p>
      {i.fundamentals && <FundamentalsLadder f={i.fundamentals} />}
      {i.financials.length > 0 && (
        <>
          <h3 className="small">
            {tr(
              "财报（SEC 10-K，单位：十亿美元）",
              "Financial statements (SEC 10-K, in USD billions)",
            )}
          </h3>
          <table className="table small" data-testid="val-financials">
            <thead>
              <tr>
                <th>{tr("财年", "Fiscal year")}</th>
                {FIELDS().map(([, label]) => (
                  <th key={label}>{label}</th>
                ))}
                <th>{tr("申报日", "Filed on")}</th>
              </tr>
            </thead>
            <tbody>
              {i.financials.map((row) => (
                <tr key={row.period_end}>
                  <td>{row.period_end}</td>
                  {FIELDS().map(([k]) => (
                    <td key={k}>{big(row[k])}</td>
                  ))}
                  <td>{row.filed_at?.slice(0, 10) ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      {i.input_flags.length > 0 && (
        <p className="small muted">
          {tr("标记：", "Flags: ")}
          {i.input_flags.join(", ")}
        </p>
      )}
      {i.notes.length > 0 && r && (
        <p className="small muted">
          {tr("说明：", "Notes: ")}
          {i.notes.join(tr("；", "; "))}
        </p>
      )}
    </>
  );
}

/** DCF valuation of any US stock from SEC filings, with every assumption's formula. */
export function ValuationCard({
  symbol,
  className,
}: {
  symbol: string;
  className?: string;
}) {
  const [res, reload] = useResource(
    (signal) => valuationApi.stock(symbol, { signal }),
    [symbol],
  );
  const collecting =
    res.kind === "ok" &&
    res.envelope.data === null &&
    res.envelope.meta.flags.includes("VALUATION_COLLECTING");
  useEffect(() => {
    if (!collecting) return;
    const t = setTimeout(reload, 4000);
    return () => clearTimeout(t);
  }, [collecting, reload]);
  return (
    <Panel
      title={tr(
        "估值（SEC 财报 → DCF，研究参考，不是投资建议）",
        "Valuation (SEC filings → DCF, for research only, not investment advice)",
      )}
      className={`val-card ${className ?? ""}`.trim()}
    >
      {res.kind === "loading" && (
        <p className="muted">
          {tr(
            `正在从 SEC 拉取 ${symbol} 的财报…`,
            `Fetching ${symbol} filings from SEC…`,
          )}
        </p>
      )}
      {res.kind === "error" && (
        <p className="state-error">
          {tr(
            `估值请求失败（${res.error.message}），`,
            `Valuation request failed (${res.error.message}), `,
          )}
          <button type="button" className="link" onClick={reload}>
            {tr("重试", "retry")}
          </button>
        </p>
      )}
      {res.kind === "ok" &&
        (res.envelope.data !== null ? (
          <ValuationBody d={res.envelope.data} />
        ) : collecting ? (
          <p className="muted" data-testid="val-collecting">
            {tr(
              `正在采集 ${symbol} 的财报，几秒后自动刷新…`,
              `Collecting ${symbol} filings, refreshing automatically in a few seconds…`,
            )}
          </p>
        ) : (
          <p className="state-error" data-testid="val-not-configured">
            {tr(
              `服务器没有启用财报数据源：请在 PQP_DATA_SOURCES 里加入 sec_edgar 后重启服务（${res.envelope.meta.flags.join(", ")}）。`,
              `The server has no filings data source enabled: add sec_edgar to PQP_DATA_SOURCES and restart the service (${res.envelope.meta.flags.join(", ")}).`,
            )}
          </p>
        ))}
    </Panel>
  );
}
