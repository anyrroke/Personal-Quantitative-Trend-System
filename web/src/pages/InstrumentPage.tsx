import {
  codesApi,
  isOptionRow,
  type HistoryStats,
  type InstrumentQuote,
  type VendorQuote,
} from "../api/instrumentCodes";
import { KeyValues, Panel } from "../components/Common";
import { MarketDataPanel } from "../components/MarketDataPanel";
import { ResourceView } from "../components/States";
import { SymbolSearch } from "../components/SymbolSearch";
import { fmtNum } from "../format";
import { href } from "../state/router";
import { useResource } from "../state/useResource";
import { pick, tr } from "../i18n";
import { pct, verdictLabels } from "./StockPage";

const MISSING = "—";
const money = (v: number | null | undefined): string =>
  v === null || v === undefined
    ? MISSING
    : `$${Math.round(v).toLocaleString("en-US")}`;
const int = (v: number | null | undefined): string =>
  v === null || v === undefined
    ? MISSING
    : Math.round(v).toLocaleString("en-US");

const flagLabels = (): Record<string, string> =>
  pick<Record<string, string>>(
    {
      IV_RICH: "IV 偏高（高于同到期日曲线）",
      IV_RICH_VS_RV: "IV ≥ 1.5×实际波动",
      IN_THE_MONEY: "价内",
      EARNINGS_IN_WINDOW: "到期前有财报",
      DEEP_OTM_CALL_SPECULATION: "疑似投机买入",
      DEEP_OTM_CALL_OVERPRICED: "定价偏贵",
      FLOW_DIRECTION_UNCERTAIN: "分不清买卖方向",
    },
    {
      IV_RICH: "IV high (above the same-expiry curve)",
      IV_RICH_VS_RV: "IV ≥ 1.5× realized vol",
      IN_THE_MONEY: "In the money",
      EARNINGS_IN_WINDOW: "Earnings before expiry",
      DEEP_OTM_CALL_SPECULATION: "Possible speculative buying",
      DEEP_OTM_CALL_OVERPRICED: "Priced rich",
      FLOW_DIRECTION_UNCERTAIN: "Buy/sell direction unclear",
    },
  );
const flagText = (fs: string[] | undefined): string => {
  const L = flagLabels();
  return (fs ?? []).map((f) => L[f] ?? f).join(tr("、", ", ")) || MISSING;
};

/** Tiny inline line chart of the last 60 closes (no chart library). */
export function Sparkline({ points }: { points: [string, number][] }) {
  if (points.length < 2) return null;
  const vals = points.map((p) => p[1]);
  const lo = Math.min(...vals);
  const hi = Math.max(...vals);
  const w = 240;
  const h = 48;
  const d = vals
    .map(
      (v, i) =>
        `${i === 0 ? "M" : "L"}${((i / (vals.length - 1)) * w).toFixed(1)},${(h - ((v - lo) / (hi - lo || 1)) * h).toFixed(1)}`,
    )
    .join(" ");
  const up = vals[vals.length - 1]! >= vals[0]!;
  return (
    <svg
      width={w}
      height={h}
      viewBox={`0 0 ${w} ${h}`}
      role="img"
      aria-label={tr(
        `近 ${vals.length} 个交易日收盘价`,
        `Closing prices, last ${vals.length} trading days`,
      )}
    >
      <path
        d={d}
        fill="none"
        stroke={up ? "var(--good)" : "var(--bad)"}
        strokeWidth={1.5}
      />
    </svg>
  );
}

function QuoteBlock({
  q,
  h,
}: {
  q: VendorQuote | undefined;
  h: Partial<HistoryStats> | undefined;
}) {
  return (
    <>
      <KeyValues
        items={[
          [
            tr("最新价", "Last price"),
            `${fmtNum(q?.lastPrice)} ${q?.currency ?? ""}`,
          ],
          [tr("前收盘", "Previous close"), fmtNum(q?.previousClose)],
          [
            tr("今日区间", "Today's range"),
            q?.dayLow != null
              ? `${fmtNum(q.dayLow)} – ${fmtNum(q.dayHigh)}`
              : MISSING,
          ],
          [
            tr("1 日 / 1 月 / 3 月 / 1 年", "1D / 1M / 3M / 1Y"),
            `${pct(h?.change_1d)} / ${pct(h?.change_1m)} / ${pct(h?.change_3m)} / ${pct(h?.change_1y)}`,
          ],
          [
            tr("52 周高 / 低", "52-week high / low"),
            `${fmtNum(h?.high_52w)} / ${fmtNum(h?.low_52w)}`,
          ],
          [
            tr("实际波动 RV20 / RV60", "Realized vol RV20 / RV60"),
            `${pct(h?.rv20)} / ${pct(h?.rv60)}`,
          ],
        ]}
      />
      {h?.closes_60 && <Sparkline points={h.closes_60} />}
    </>
  );
}

/** #/instrument/<ref>: index, future, crypto pair or a single option contract. */
export function InstrumentPage({
  instrumentRef,
}: {
  instrumentRef: string | null;
}) {
  const ref = instrumentRef ?? "";
  const [res, reload] = useResource(
    (signal) => codesApi.quote(ref, { signal }),
    [ref],
    ref !== "",
  );
  if (!instrumentRef) {
    return (
      <div className="page">
        <h1>{tr("按代码查询", "Look up by code")}</h1>
        <p className="muted">
          {tr(
            "输入期权合约（NVDA261231C00150000 或 NVDA 2026-12-31 150 C）、期货（ES=F、ES、ESH27）、指数（^VIX、SPX）、加密货币（BTC-USD）或任意股票/ETF 代码。",
            "Enter an option contract (NVDA261231C00150000 or NVDA 2026-12-31 150 C), a future (ES=F, ES, ESH27), an index (^VIX, SPX), a crypto pair (BTC-USD) or any stock/ETF ticker.",
          )}
        </p>
        <SymbolSearch target="stock" />
      </div>
    );
  }
  return (
    <div className="page stock-page">
      <div className="stock-page-head">
        <h1>{ref.replace(/^[a-z]+:/, "")}</h1>
        <SymbolSearch target="stock" />
      </div>
      {/^index:/i.test(ref) && (
        <MarketDataPanel symbol={ref.replace(/^index:/i, "")} />
      )}
      <ResourceView
        resource={res}
        what={tr("行情", "instrument")}
        onRetry={reload}
      >
        {(d) => <InstrumentBody d={d} />}
      </ResourceView>
    </div>
  );
}

export function InstrumentBody({ d }: { d: InstrumentQuote }) {
  if (d.error) return <p className="state-error">{d.error}</p>;
  const option = isOptionRow(d.contract) ? d.contract : null;
  const future =
    !option && d.contract
      ? (d.contract as {
          contract: string | null;
          expires: string | null;
          note: string;
        })
      : null;
  return (
    <div className="grid">
      <p className="small muted span-2" role="note">
        {d.name ?? d.ticker ?? d.code} · {d.kind_label}
        {d.verified === false
          ? tr("（行情源未确认）", " (not confirmed by the data source)")
          : ""}{" "}
        ·{" "}
        {tr(
          "研究参考，不是投资建议；行情来自 Yahoo（非官方，约延迟 15 分钟）。",
          "For research only, not investment advice; prices from Yahoo (unofficial, delayed about 15 minutes).",
        )}
      </p>
      {d.flags?.includes("QUOTES_MISSING_MOST_CHAIN") && (
        <p className="state-error span-2" role="alert">
          {tr(
            "这个到期日的大部分合约现在没有买卖报价，没有报价的 IV 已舍弃；请在交易时段再看。",
            "Most contracts of this expiry have no bid/ask right now, and IV without a quote was dropped; check again during market hours.",
          )}
        </p>
      )}
      {option ? (
        <>
          <Panel title={tr("合约", "Contract")}>
            <KeyValues
              items={[
                [
                  tr("标的", "Underlying"),
                  d.underlying ? (
                    <a href={href("stock", `adhoc:${d.underlying}`)}>
                      {d.underlying}
                      {tr("（打开个股一页通）", " (open stock overview)")}
                    </a>
                  ) : (
                    MISSING
                  ),
                ],
                [
                  tr("类型 / 行权价 / 到期", "Type / strike / expiry"),
                  tr(
                    `${option.type === "CALL" ? "认购" : "认沽"} / ${fmtNum(option.strike)} / ${option.expiry}（${Math.round(option.days)} 天）`,
                    `${option.type === "CALL" ? "Call" : "Put"} / ${fmtNum(option.strike)} / ${option.expiry} (${Math.round(option.days)} days)`,
                  ),
                ],
                [
                  tr("买价 / 卖价 / 成交", "Bid / ask / last"),
                  `${fmtNum(option.bid)} / ${fmtNum(option.ask)} / ${fmtNum(option.last)}`,
                ],
                [
                  tr("成交量 / 持仓量", "Volume / open interest"),
                  `${int(option.volume)} / ${int(option.open_interest)}`,
                ],
                [
                  tr("隐含波动率 IV", "Implied volatility (IV)"),
                  pct(option.iv),
                ],
                [
                  tr("行权价相对现价", "Strike vs. price"),
                  pct(option.moneyness),
                ],
                [
                  tr("流动性", "Liquidity"),
                  option.liquidity_issues.length
                    ? option.liquidity_issues.join(tr("、", ", "))
                    : tr("达标", "OK"),
                ],
              ]}
            />
          </Panel>
          <Panel
            title={tr(
              "Greeks（Black-Scholes，按 Yahoo IV）",
              "Greeks (Black-Scholes, from Yahoo IV)",
            )}
          >
            {option.greeks ? (
              <KeyValues
                items={[
                  ["Delta", fmtNum(option.greeks.delta, 3)],
                  ["Gamma", fmtNum(option.greeks.gamma, 4)],
                  [
                    tr("Theta（每天）", "Theta (per day)"),
                    fmtNum(option.greeks.theta, 3),
                  ],
                  [
                    tr("Vega（每 1 波动点）", "Vega (per 1 vol point)"),
                    fmtNum(option.greeks.vega, 3),
                  ],
                ]}
              />
            ) : (
              <p className="muted">
                {tr(
                  "缺少 IV 或现价，无法计算。",
                  "Missing IV or price; cannot calculate.",
                )}
              </p>
            )}
          </Panel>
          <Panel title={tr("IV 是否偏高", "Is IV high?")}>
            {d.iv_check ? (
              <KeyValues
                items={[
                  [
                    tr("同到期日曲线值", "Same-expiry curve IV"),
                    pct(d.iv_check.fair_iv),
                  ],
                  [
                    tr("高出（波动点）", "Above curve (vol points)"),
                    d.iv_check.residual != null
                      ? fmtNum(d.iv_check.residual * 100, 1)
                      : MISSING,
                  ],
                  [tr("z 分数", "z-score"), fmtNum(d.iv_check.smile_z, 1)],
                  [
                    tr("IV ÷ 标的 RV20", "IV ÷ underlying RV20"),
                    fmtNum(d.iv_check.iv_over_rv20),
                  ],
                  [tr("标记", "Flags"), flagText(d.iv_check.flags)],
                ]}
              />
            ) : (
              <p className="muted">
                {tr(
                  "这个到期日的有效报价不足 5 个，算不出曲线。",
                  "This expiry has fewer than 5 valid quotes, so no curve can be fitted.",
                )}
              </p>
            )}
          </Panel>
          {d.sell_put && (
            <Panel title={tr("Sell Put 胜率", "Sell Put odds")}>
              <KeyValues
                items={[
                  [
                    tr("结论", "Verdict"),
                    <strong
                      key="v"
                      className={
                        d.sell_put.verdict === "WIN_RATE_HIGHER"
                          ? "pos"
                          : d.sell_put.verdict === "WIN_RATE_LOWER"
                            ? "neg"
                            : ""
                      }
                    >
                      {verdictLabels()[d.sell_put.verdict]}
                    </strong>,
                  ],
                  [
                    tr("盈亏平衡价", "Break-even"),
                    fmtNum(d.sell_put.break_even),
                  ],
                  [
                    "P_IV / P_RV",
                    `${pct(d.sell_put.p_iv)} / ${pct(d.sell_put.p_rv)}`,
                  ],
                  [tr("差值", "Gap"), pct(d.sell_put.edge)],
                  [
                    tr("期望 / 张", "EV / contract"),
                    money(d.sell_put.ev_per_contract),
                  ],
                  [
                    tr("年化收益", "Annualized yield"),
                    pct(d.sell_put.annualized_yield, 0),
                  ],
                  [tr("下次财报", "Next earnings"), d.earnings_next ?? MISSING],
                  [
                    tr("说明", "Notes"),
                    d.sell_put.reasons.join(tr("、", ", ")) || MISSING,
                  ],
                ]}
              />
            </Panel>
          )}
          {option.type === "CALL" && (
            <Panel title={tr("深度虚值判断", "Deep OTM check")}>
              {d.deep_otm ? (
                <KeyValues
                  items={[
                    [tr("虚值", "OTM"), pct(d.deep_otm.otm_pct)],
                    [
                      tr("量 / 仓", "Vol / OI"),
                      fmtNum(d.deep_otm.volume_oi, 1),
                    ],
                    [
                      tr("成交金额", "Traded value"),
                      money(d.deep_otm.premium_traded),
                    ],
                    [tr("标记", "Flags"), flagText(d.deep_otm.flags)],
                  ]}
                />
              ) : (
                <p className="muted">
                  {tr(
                    "不是深度虚值 Call（delta > 0.10，且行权价在现价 2σ 以内）。",
                    "Not a deep OTM call (delta > 0.10 and strike within 2σ of the price).",
                  )}
                </p>
              )}
            </Panel>
          )}
          <Panel
            title={tr(
              `标的 ${d.underlying ?? ""}`,
              `Underlying ${d.underlying ?? ""}`,
            )}
          >
            <QuoteBlock q={d.underlying_quote} h={d.underlying_history} />
          </Panel>
        </>
      ) : (
        <>
          <Panel title={tr("行情", "Quote")}>
            <QuoteBlock q={d.quote} h={d.history} />
          </Panel>
          {future && (
            <Panel title={tr("期货合约", "Futures contract")}>
              <KeyValues
                items={[
                  [
                    tr("当前对应合约", "Current contract"),
                    future.contract ?? MISSING,
                  ],
                  [tr("到期", "Expires"), future.expires ?? MISSING],
                  [
                    tr("说明", "Notes"),
                    tr(
                      "=F 是 Yahoo 的连续主力合约，到期会自动换到下一个合约",
                      "=F is Yahoo's continuous front-month contract; it rolls to the next contract at expiry",
                    ),
                  ],
                ]}
              />
            </Panel>
          )}
          {d.kind === "INDEX" && (d.ticker ?? d.code)?.startsWith("^") && (
            <Panel title={tr("指数期权", "Index options")}>
              <p>
                <a href={href("stock", d.ticker ?? d.code ?? "")}>
                  {tr(
                    `打开 ${d.ticker ?? d.code} 的期权一页通`,
                    `Open the options overview for ${d.ticker ?? d.code}`,
                  )}
                </a>
                {tr(
                  "（IV 偏高、Sell Put 胜率、深度虚值 Call）。",
                  " (high IV, Sell Put odds, deep OTM calls).",
                )}
              </p>
            </Panel>
          )}
        </>
      )}
      {d.errors && Object.keys(d.errors).length > 0 && (
        <p className="small state-error span-2">
          {Object.entries(d.errors)
            .map(([k, v]) => `${k}: ${v}`)
            .join("; ")}
        </p>
      )}
    </div>
  );
}
