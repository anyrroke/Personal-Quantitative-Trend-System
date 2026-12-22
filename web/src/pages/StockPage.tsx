import { useEffect, useState, type ReactNode } from "react";
import { api } from "../api/endpoints";
import {
  isCollecting,
  POLL_MS,
  sectionError,
  stockPageApi,
  type DeepOtmCall,
  type FirstNews,
  type NewsRow,
  type OptionsEdge,
  type SellPutRow,
  type SellPutVerdict,
  type ShortData,
  type StockPageOut,
} from "../api/stockPage";
import { KeyValues, Panel } from "../components/Common";
import { HintCard } from "../components/HintCard";
import { MarketDataPanel } from "../components/MarketDataPanel";
import { ValuationCard } from "../components/ValuationCard";
import { ResourceView } from "../components/States";
import { SymbolSearch } from "../components/SymbolSearch";
import { fmtNum } from "../format";
import { useResource } from "../state/useResource";
import { pick, tr } from "../i18n";

type N = number | null | undefined;
const MISSING = "—";

export const pct = (v: N, d = 1): string =>
  v === null || v === undefined || !Number.isFinite(v)
    ? MISSING
    : `${(v * 100).toFixed(d)}%`;
const money = (v: N): string =>
  v === null || v === undefined
    ? MISSING
    : `$${Math.round(v).toLocaleString("en-US")}`;
const int = (v: N): string =>
  v === null || v === undefined
    ? MISSING
    : Math.round(v).toLocaleString("en-US");

/** Sell Put verdict labels in the current language. */
export function verdictLabels(): Record<SellPutVerdict, string> {
  return pick(
    {
      WIN_RATE_HIGHER: "胜率增大",
      WIN_RATE_LOWER: "胜率缩小",
      NEUTRAL: "中性",
      NO_CALL: "不判断",
    },
    {
      WIN_RATE_HIGHER: "Better odds",
      WIN_RATE_LOWER: "Worse odds",
      NEUTRAL: "Neutral",
      NO_CALL: "No call",
    },
  );
}

const flagLabels = (): Record<string, string> =>
  pick<Record<string, string>>(
    {
      IV_RICH: "IV 偏高",
      IV_RICH_VS_RV: "IV ≥ 1.5×实际波动",
      EARNINGS_IN_WINDOW: "到期前有财报",
      DEEP_OTM_CALL_SPECULATION: "疑似投机买入",
      DEEP_OTM_CALL_OVERPRICED: "定价偏贵",
      SELECTED_BY_SIGMA_DISTANCE: "按 2σ 距离选入",
    },
    {
      IV_RICH: "IV high",
      IV_RICH_VS_RV: "IV ≥ 1.5× realized vol",
      EARNINGS_IN_WINDOW: "Earnings before expiry",
      DEEP_OTM_CALL_SPECULATION: "Possible speculative buying",
      DEEP_OTM_CALL_OVERPRICED: "Priced rich",
      SELECTED_BY_SIGMA_DISTANCE: "Picked by 2σ distance",
    },
  );
const flagText = (fs: string[]): string => {
  const L = flagLabels();
  return (
    fs
      .filter((f) => f in L)
      .map((f) => L[f])
      .join(tr("、", ", ")) || MISSING
  );
};

/** Ticker for the stock-page endpoint and the ref for the hint card, from the route param:
 * a seed id ("7"), "adhoc:TICKER" or a bare ticker. */
export function parseRef(param: string): {
  ticker: string | null;
  hintRef: string;
  seedId: string | null;
} {
  if (/^\d+$/.test(param))
    return { ticker: null, hintRef: param, seedId: param };
  // "2~NVDA": a watch-list id with its ticker, so the page works even when the id lookup is empty
  const seeded = /^(\d+)~([A-Za-z^][A-Za-z0-9.\-]{0,11})$/.exec(param);
  if (seeded)
    return {
      ticker: seeded[2]!.toUpperCase(),
      hintRef: seeded[1]!,
      seedId: seeded[1]!,
    };
  const t = param.replace(/^adhoc:/i, "").toUpperCase();
  return { ticker: t, hintRef: `adhoc:${t}`, seedId: null };
}

/** #/stock/<ref>: search any US stock -> everything on one page -> research hint. */
export function StockPage({ instrumentRef }: { instrumentRef: string | null }) {
  if (!instrumentRef) {
    return (
      <div className="page">
        <h1>{tr("个股一页通", "Stock overview")}</h1>
        <p className="muted">
          {tr(
            "搜索任意美股：买卖研究提示、期权 IV 是否偏高、Sell Put 胜率、深度虚值 Call、卖空量和第一手消息都在一页。",
            "Search any US stock: the buy/sell research hint, whether option IV is high, Sell Put odds, deep out-of-the-money calls, short volume and first-hand news, all on one page.",
          )}
        </p>
        <SymbolSearch target="stock" />
      </div>
    );
  }
  return <StockPageFor param={instrumentRef} />;
}

function StockPageFor({ param }: { param: string }) {
  const ref = parseRef(param);
  const [inst] = useResource(
    (signal) => api.instrument(ref.seedId ?? "", {}, { signal }),
    [ref.seedId],
    ref.seedId !== null,
  );
  const ticker =
    ref.ticker ??
    (inst.kind === "ok" ? (inst.envelope.data?.symbol ?? null) : null);
  const researchOff =
    inst.kind === "ok" &&
    inst.envelope.data === null &&
    inst.envelope.meta.flags.includes("NO_DATA_SOURCE_CONFIGURED");
  return (
    <div className="page stock-page">
      <div className="stock-page-head">
        <h1>{ticker ?? param}</h1>
        <SymbolSearch target="stock" />
      </div>
      <div className="grid">
        {ticker?.startsWith("^") ? (
          <p className="small muted span-2">
            {tr(
              "指数没有个股买卖提示；下面是指数期权的分析。",
              "Indices have no buy/sell hint; below is the index options analysis.",
            )}
          </p>
        ) : (
          <HintCard instrumentRef={ref.hintRef} className="span-2" />
        )}
        {researchOff && (
          <p className="small state-error span-2" data-testid="research-off">
            {tr(
              "服务器没有配置研究数据源（PQP_DATA_SOURCES 为空），所以研究提示显示“未配置”。下面的行情和期权、卖空、消息仍会尽量显示。",
              "The server has no research data source configured (PQP_DATA_SOURCES is empty), so the research hint shows “not configured”. Market data, options, short data and news below are still shown where possible.",
            )}
          </p>
        )}
        {ticker && <MarketDataPanel symbol={ticker} className="span-2" />}
        {ticker && !ticker.startsWith("^") && (
          <ValuationCard symbol={ticker} className="span-2" />
        )}
        {ticker ? (
          <EdgeSections ticker={ticker} />
        ) : inst.kind === "error" || researchOff ? (
          <p className="state-error">
            {tr(
              "无法确定股票代码：请从搜索框重新选择这只股票。",
              "Could not determine the ticker: please pick this stock again from the search box.",
            )}
          </p>
        ) : null}
      </div>
    </div>
  );
}

function EdgeSections({ ticker }: { ticker: string }) {
  // refresh=true only for the click on "刷新"; polls while COLLECTING never force a refetch
  const [refresh, setRefresh] = useState(0);
  const [polls, setPolls] = useState(0);
  const [res, reload] = useResource(
    (signal) =>
      stockPageApi.page(ticker, refresh > 0 && polls === 0, { signal }),
    [ticker, refresh, polls],
  );
  const collecting = res.kind === "ok" && isCollecting(res.envelope.data);
  useEffect(() => {
    if (!collecting) return undefined;
    const id = window.setTimeout(() => setPolls((n) => n + 1), POLL_MS);
    return () => window.clearTimeout(id);
  }, [collecting, polls]);
  useEffect(() => setPolls(0), [ticker, refresh]);
  return (
    <div className="span-2">
      <ResourceView
        resource={res}
        what={tr("个股页面", "stock page")}
        onRetry={reload}
      >
        {(d) =>
          isCollecting(d) ? (
            <p className="muted" role="status">
              {tr(
                `正在采集 ${d.symbol} 的期权链、FINRA 卖空数据和第一手消息（首次约 10–60 秒），每 3 秒自动刷新…`,
                `Collecting the option chain, FINRA short data and first-hand news for ${d.symbol} (first time takes about 10–60 seconds); refreshing every 3 seconds…`,
              )}
            </p>
          ) : (
            <StockPageBody d={d} onRefresh={() => setRefresh((n) => n + 1)} />
          )
        }
      </ResourceView>
    </div>
  );
}

export function StockPageBody({
  d,
  onRefresh,
}: {
  d: StockPageOut;
  onRefresh?: () => void;
}) {
  const oe = sectionError(d.options_edge)
    ? null
    : (d.options_edge as OptionsEdge);
  const sh = sectionError(d.short) ? null : (d.short as ShortData);
  const nw = sectionError(d.news) ? null : (d.news as FirstNews);
  return (
    <div className="grid">
      <p className="small muted span-2" role="note">
        {tr(
          `研究参考，不是投资建议（UNVERIFIED_SIGNAL）。期权链来自 Yahoo，约延迟 15 分钟；生成于 ${d.generated_at}`,
          `For research only, not investment advice (UNVERIFIED_SIGNAL). Option chain from Yahoo, delayed about 15 minutes; generated at ${d.generated_at}`,
        )}
        {d.cached
          ? tr(
              `（缓存，${Math.round(d.age_seconds)} 秒前）`,
              ` (cached, ${Math.round(d.age_seconds)} s ago)`,
            )
          : ""}{" "}
        {onRefresh && (
          <button type="button" className="secondary" onClick={onRefresh}>
            {tr("刷新", "Refresh")}
          </button>
        )}
      </p>
      {oe?.data_flags.includes("QUOTES_MISSING_MOST_CHAIN") && (
        <p className="state-error span-2" role="alert">
          {tr(
            `期权链大部分合约现在没有买卖报价（收盘后、周末，或指数期权在 Yahoo 上常见），这些合约的 IV 已舍弃（${pct(oe.inputs.quote_check?.share_dropped, 0)}）。IV、Sell Put 胜率和深度虚值结论请在交易时段再看。`,
            `Most contracts in the option chain have no bid/ask right now (common after the close, on weekends, or for index options on Yahoo), so their IV was dropped (${pct(oe.inputs.quote_check?.share_dropped, 0)}). Check the IV, Sell Put odds and deep OTM results again during market hours.`,
          )}
        </p>
      )}
      <Section
        title={tr("波动率概况", "Volatility overview")}
        error={sectionError(d.options_edge)}
      >
        {oe && <VolSummary e={oe} />}
      </Section>
      <Section
        title={tr("IV 远高于平均的合约", "Contracts with IV far above average")}
        error={sectionError(d.options_edge)}
      >
        {oe && <RichIv e={oe} />}
      </Section>
      <Section
        title={tr("Sell Put 胜率", "Sell Put odds")}
        error={sectionError(d.options_edge)}
        wide
      >
        {oe && <SellPut e={oe} />}
      </Section>
      <Section
        title={tr("深度虚值 Call", "Deep OTM calls")}
        error={sectionError(d.options_edge)}
        wide
      >
        {oe && <DeepOtm e={oe} />}
      </Section>
      <Section
        title={tr(
          "多空：卖空量与空头持仓（FINRA）",
          "Short volume and short interest (FINRA)",
        )}
        error={sectionError(d.short)}
      >
        {sh && <Short s={sh} />}
      </Section>
      <Section
        title={tr(
          "第一手消息（SEC / PR Newswire）",
          "First-hand news (SEC / PR Newswire)",
        )}
        error={sectionError(d.news)}
      >
        {nw && <News n={nw} />}
      </Section>
    </div>
  );
}

function Section({
  title,
  error,
  wide,
  children,
}: {
  title: string;
  error: string | null;
  wide?: boolean;
  children: ReactNode;
}) {
  return (
    <Panel title={title} className={wide ? "span-2" : ""}>
      {error ? (
        <p className="state-error small">
          {tr(
            `这一块没取到数据：${error}`,
            `No data for this section: ${error}`,
          )}
        </p>
      ) : (
        children
      )}
    </Panel>
  );
}

function VolSummary({ e }: { e: OptionsEdge }) {
  const s = e.summary;
  const i = e.inputs;
  const rankNote =
    s.iv_history_status === "OK"
      ? ""
      : tr(
          `（存档 ${s.iv_history_sessions} 天，满 20 天才有百分位）`,
          ` (${s.iv_history_sessions} days stored; percentile needs 20)`,
        );
  return (
    <KeyValues
      items={[
        [
          tr("现价", "Price"),
          tr(
            `${fmtNum(s.spot)}（${i.spot_source}）`,
            `${fmtNum(s.spot)} (${i.spot_source})`,
          ),
        ],
        [
          "IV30 / RV20 / RV60",
          `${pct(s.iv30)} / ${pct(s.rv20)} / ${pct(s.rv60)}`,
        ],
        ["IV30 ÷ RV20", fmtNum(s.iv30_over_rv20)],
        [
          "25Δ Put / Call IV",
          tr(
            `${pct(s.put25_iv)} / ${pct(s.call25_iv)}（${s.expiry_30d ?? MISSING}）`,
            `${pct(s.put25_iv)} / ${pct(s.call25_iv)} (${s.expiry_30d ?? MISSING})`,
          ),
        ],
        [
          tr("IV30 百分位", "IV30 percentile"),
          `${pct(s.iv30_percentile, 0)}${rankNote}`,
        ],
        [
          tr("下次财报", "Next earnings"),
          tr(
            `${i.earnings_next ?? MISSING}（典型波动 ${pct(i.earnings_typical_move)}，${i.earnings_source}）`,
            `${i.earnings_next ?? MISSING} (typical move ${pct(i.earnings_typical_move)}, ${i.earnings_source})`,
          ),
        ],
        [
          tr("无风险利率", "Risk-free rate"),
          tr(
            `${pct(i.risk_free_rate, 2)}（${i.rate_basis}）`,
            `${pct(i.risk_free_rate, 2)} (${i.rate_basis})`,
          ),
        ],
        [
          tr("期权链", "Option chain"),
          tr(
            `${i.expiries.length} 个到期日，${i.contracts} 个合约`,
            `${i.expiries.length} expiries, ${i.contracts} contracts`,
          ),
        ],
      ]}
    />
  );
}

function RichIv({ e }: { e: OptionsEdge }) {
  const r = e.iv_rich;
  return (
    <>
      <p className="small">
        {tr(
          `检查 ${r.contracts_checked} 个合约：${r.rich.length} 个明显高于同到期日 IV 曲线（z ≥ 2 且高出 ≥ 5 个波动点）；${r.rich_vs_rv} 个 IV ≥ 1.5 倍近 20 日实际波动。价内和流动性差的合约不标记。`,
          `Checked ${r.contracts_checked} contracts: ${r.rich.length} are clearly above the IV curve of the same expiry (z ≥ 2 and ≥ 5 vol points higher); ${r.rich_vs_rv} have IV ≥ 1.5× the last 20 days' realized volatility. In-the-money and illiquid contracts are not flagged.`,
        )}
      </p>
      {r.rich.length > 0 && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>{tr("合约", "Contract")}</th>
                <th>IV</th>
                <th>{tr("曲线值", "Curve IV")}</th>
                <th>z</th>
                <th>÷IV30</th>
                <th>{tr("标记", "Flags")}</th>
              </tr>
            </thead>
            <tbody>
              {r.rich.map((x) => (
                <tr key={x.contract}>
                  <td>{x.contract}</td>
                  <td>{pct(x.iv)}</td>
                  <td>{pct(x.fair_iv)}</td>
                  <td>{fmtNum(x.smile_z, 1)}</td>
                  <td>{fmtNum(x.iv_over_iv30)}</td>
                  <td>{flagText(x.flags)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

function SellPut({ e }: { e: OptionsEdge }) {
  const c = e.sell_put.verdict_counts;
  const rows: SellPutRow[] = e.sell_put.best;
  const V = verdictLabels();
  return (
    <>
      <p className="small">
        {tr(
          'P_IV = 按期权自身 IV 算的到期高于盈亏平衡价的概率；P_RV = 按预测实际波动算的同一概率。差值 ≥ +3% 且期望收益 > 0 为"胜率增大"，≤ −3% 为"胜率缩小"。 统计：',
          'P_IV = chance the price ends above break-even at expiry, using the option\'s own IV; P_RV = the same chance using forecast realized volatility. A gap ≥ +3% with positive expected value is "Better odds"; ≤ −3% is "Worse odds". Counts: ',
        )}
        {(Object.keys(V) as SellPutVerdict[])
          .map((k) => `${V[k]} ${c[k] ?? 0}`)
          .join(" · ")}
      </p>
      {rows.length === 0 ? (
        <p className="muted">
          {tr(
            "没有可判断的 Put（7–60 天、流动性达标）。",
            "No puts to judge (7–60 days, liquid enough).",
          )}
        </p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>{tr("合约", "Contract")}</th>
                <th>{tr("天", "Days")}</th>
                <th>{tr("行权价", "Strike")}</th>
                <th>{tr("权利金", "Premium")}</th>
                <th>P_IV</th>
                <th>P_RV</th>
                <th>{tr("差值", "Gap")}</th>
                <th>{tr("期望/张", "EV/contract")}</th>
                <th>{tr("年化", "Annualized")}</th>
                <th>{tr("结论", "Verdict")}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((x) => (
                <tr key={x.contract}>
                  <td>{x.contract}</td>
                  <td>{Math.round(x.days)}</td>
                  <td>{fmtNum(x.strike)}</td>
                  <td>{fmtNum(x.premium)}</td>
                  <td>{pct(x.p_iv)}</td>
                  <td>{pct(x.p_rv)}</td>
                  <td>{pct(x.edge)}</td>
                  <td>{money(x.ev_per_contract)}</td>
                  <td>{pct(x.annualized_yield, 0)}</td>
                  <td
                    className={
                      x.verdict === "WIN_RATE_HIGHER"
                        ? "pos"
                        : x.verdict === "WIN_RATE_LOWER"
                          ? "neg"
                          : ""
                    }
                  >
                    {V[x.verdict]}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

function DeepOtm({ e }: { e: OptionsEdge }) {
  const d = e.deep_otm_calls;
  const rows: DeepOtmCall[] =
    d.speculation.length > 0 ? d.speculation : d.top_premium;
  return (
    <>
      <p className="small">
        {tr(
          `delta ≤ 0.10 或行权价高于现价 2σ 的 Call，7 天以上到期：共 ${d.count} 个，疑似投机买入 ${d.speculation.length} 个，定价偏贵 ${d.overpriced.length} 个。 没有逐笔数据，分不清是买方还是卖方开仓。`,
          `Calls with delta ≤ 0.10 or a strike more than 2σ above the price, expiring in 7+ days: ${d.count} in total, ${d.speculation.length} possible speculative buying, ${d.overpriced.length} priced rich. Without trade-by-trade data we cannot tell whether buyers or sellers opened them. `,
        )}
        {d.speculation.length === 0
          ? tr("下表按成交金额排序。", "The table is sorted by traded value.")
          : ""}
      </p>
      <CallTable rows={rows} />
      {d.overpriced.length > 0 && (
        <>
          <p className="small">
            {tr(
              "定价偏贵（IV 比同到期日曲线高 z ≥ 2）：",
              "Priced rich (IV above the same-expiry curve, z ≥ 2):",
            )}
          </p>
          <CallTable rows={d.overpriced} />
        </>
      )}
    </>
  );
}

function CallTable({ rows }: { rows: DeepOtmCall[] }) {
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>{tr("合约", "Contract")}</th>
            <th>{tr("虚值", "OTM")}</th>
            <th>delta</th>
            <th>{tr("成交量", "Volume")}</th>
            <th>{tr("持仓", "Open interest")}</th>
            <th>{tr("量/仓", "Vol/OI")}</th>
            <th>{tr("成交金额", "Traded value")}</th>
            <th>{tr("标记", "Flags")}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((x) => (
            <tr key={x.contract}>
              <td>{x.contract}</td>
              <td>+{pct(x.otm_pct)}</td>
              <td>{fmtNum(x.delta, 3)}</td>
              <td>{int(x.volume)}</td>
              <td>{int(x.open_interest)}</td>
              <td>{fmtNum(x.volume_oi, 1)}</td>
              <td>{money(x.premium_traded)}</td>
              <td>{flagText(x.flags)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Short({ s }: { s: ShortData }) {
  const si = s.short_interest ?? [];
  const last = si[si.length - 1];
  return (
    <>
      <KeyValues
        items={[
          [
            tr("最近一日卖空占比", "Short share, last day"),
            pct(s.short_ratio_last),
          ],
          [tr("近 20 日平均", "20-day average"), pct(s.short_ratio_avg20)],
          [
            tr("最新空头持仓", "Latest short interest"),
            last
              ? tr(
                  `${int(last.short_interest)} 股（${last.settlement_date}，回补天数 ${fmtNum(last.days_to_cover, 1)}）`,
                  `${int(last.short_interest)} shares (${last.settlement_date}, days to cover ${fmtNum(last.days_to_cover, 1)})`,
                )
              : MISSING,
          ],
        ]}
      />
      <p className="small muted">
        {tr(
          "卖空占比只覆盖向 FINRA 报告的场外成交，含做市商对冲，不等于全市场的做空比例。",
          "The short share only covers off-exchange trades reported to FINRA, including market-maker hedging; it is not the short ratio of the whole market.",
        )}
      </p>
      {Object.keys(s.errors).length > 0 && (
        <p className="small state-error">
          {Object.entries(s.errors)
            .map(([k, v]) => `${k}: ${v}`)
            .join("; ")}
        </p>
      )}
    </>
  );
}

function NewsList({
  rows,
  label,
}: {
  rows: NewsRow[] | undefined;
  label: string;
}) {
  if (!rows || rows.length === 0)
    return (
      <p className="small muted">
        {tr(`${label}：暂无`, `${label}: none yet`)}
      </p>
    );
  return (
    <ul className="evidence">
      {rows.map((a, k) => (
        <li key={`${a.url ?? a.headline}-${k}`}>
          <span className="small muted">
            {a.published_at?.replace("T", " ").slice(0, 16) ?? MISSING} ·{" "}
            {label}
          </span>{" "}
          {a.url ? (
            <a href={a.url} target="_blank" rel="noopener noreferrer">
              {a.headline}
            </a>
          ) : (
            a.headline
          )}
        </li>
      ))}
    </ul>
  );
}

function News({ n }: { n: FirstNews }) {
  return (
    <>
      <NewsList rows={n.sec} label="SEC" />
      <NewsList rows={n.prnewswire} label="PR Newswire" />
      {Object.keys(n.errors).length > 0 && (
        <p className="small state-error">
          {Object.entries(n.errors)
            .map(([k, v]) => `${k}: ${v}`)
            .join("; ")}
        </p>
      )}
    </>
  );
}
