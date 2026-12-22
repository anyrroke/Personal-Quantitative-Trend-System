// Market-wide options intelligence (2026-12-19). Every number comes from the server's
// deterministic engine; scores are rule-based and UNCALIBRATED; dealer gamma is a POSITIONING
// PROXY; Greeks from a vendor IV are MODEL_COMPUTED. Missing data is shown as such.
import { useState } from "react";
import { api } from "../api/endpoints";
import type {
  OiCalibration,
  OiGroup,
  OiOverview,
  OiUnderlying,
} from "../api/types";
import { Panel } from "../components/Common";
import { DeepOtmScanner } from "../components/DeepOtmScanner";
import { ResourceView } from "../components/States";
import { TextStatus } from "../components/StatusBadge";
import { fmtDate, fmtNum, fmtText } from "../format";
import { pick, tr } from "../i18n";
import { useAutoRefresh, useResource } from "../state/useResource";

const COMPONENTS = [
  "directional_optimism",
  "volatility_pricing",
  "call_crowding",
  "downside_protection_demand",
  "gamma_fragility",
  "event_premium",
  "tail_risk",
];

/** Short column labels for the score components, in the current language. */
function shortLabels(): Record<string, string> {
  return pick<Record<string, string>>(
    {
      directional_optimism: "看涨情绪",
      volatility_pricing: "波动率定价",
      call_crowding: "看涨拥挤",
      downside_protection_demand: "避险需求",
      gamma_fragility: "Gamma 脆弱性",
      event_premium: "事件溢价",
      tail_risk: "尾部风险",
    },
    {
      directional_optimism: "Optimism",
      volatility_pricing: "Vol pricing",
      call_crowding: "Call crowding",
      downside_protection_demand: "Protection",
      gamma_fragility: "Gamma fragility",
      event_premium: "Event premium",
      tail_risk: "Tail risk",
    },
  );
}

/** The eight market questions, in the current language (keys are server answer keys). */
function questions(): Record<string, string> {
  return pick<Record<string, string>>(
    {
      q1_market_overly_optimistic: "1. 美股是否过度乐观？",
      q2_call_crowded_underlyings: "2. 看涨期权拥挤的标的",
      q3_sector_flow_divergence: "3. 板块与标普 500 的背离",
      q4_downside_tail_underpriced: "4. 下跌尾部风险是否被低估？",
      q5_iv_well_above_rv: "5. 隐含波动率（IV）明显高于实际波动率",
      q6_index_rally_supported_by_single_stocks:
        "6. 指数的乐观是否有个股支撑？",
      q7_nonlinear_feedback_risk: "7. 非线性（Gamma）反馈风险",
      q8_forward_distribution: "8. 未来收益分布（按当前状态条件统计）",
    },
    {
      q1_market_overly_optimistic: "1. US market over-optimistic?",
      q2_call_crowded_underlyings: "2. Call-crowded underlyings",
      q3_sector_flow_divergence: "3. Sector divergence vs S&P 500",
      q4_downside_tail_underpriced: "4. Downside tail under-priced?",
      q5_iv_well_above_rv: "5. IV well above realised",
      q6_index_rally_supported_by_single_stocks:
        "6. Index optimism supported by stocks?",
      q7_nonlinear_feedback_risk: "7. Non-linear (gamma) feedback risk",
      q8_forward_distribution:
        "8. Forward return distribution (state-conditioned)",
    },
  );
}
const ALERT_ANSWERS = new Set(["YES", "ELEVATED", "NARROW"]);

function score(v: unknown): string {
  return typeof v === "number" ? fmtNum(v, 2) : "—";
}

function brief(v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (Array.isArray(v))
    return v.length === 0
      ? tr("无", "none")
      : v
          .map((x) => (typeof x === "object" ? JSON.stringify(x) : String(x)))
          .join(", ");
  if (typeof v === "object")
    return Object.entries(v as Record<string, unknown>)
      .map(
        ([k, x]) =>
          `${k}: ${
            typeof x === "object" && x !== null && "median" in (x as object)
              ? `${tr("中位数", "median")} ${fmtNum((x as { median: number }).median * 100, 2)}% (n=${(x as { n: number }).n})`
              : String(x)
          }`,
      )
      .join("; ");
  return String(v);
}

function metric(u: OiUnderlying, name: string, digits = 3): string {
  const m = u.metrics[name];
  return m && m.value !== null ? fmtNum(m.value, digits) : "—";
}

function GroupRow({ g }: { g: OiGroup }) {
  return (
    <tr data-testid={`group-${g.group}`}>
      <td>{g.group}</td>
      <td>{g.kind}</td>
      <td>
        <TextStatus value={g.status} />
      </td>
      {COMPONENTS.map((c) => {
        const x = g.components[c] as Record<string, unknown> | undefined;
        const v =
          g.kind === "INDEX_CLUSTER"
            ? x?.value
            : (x?.equal as { value?: number } | undefined)?.value;
        return (
          <td key={c} className="num">
            {score(v)}
          </td>
        );
      })}
      <td>
        {g.kind === "INDEX_CLUSTER"
          ? fmtText(
              (
                g.components.tail_risk as
                  { representative?: string } | undefined
              )?.representative ?? null,
            )
          : tr(`${g.members.length} 只股票`, `${g.members.length} stocks`)}
        {g.notes.length > 0 && (
          <div className="muted">{g.notes.join("; ")}</div>
        )}
      </td>
    </tr>
  );
}

function UnderlyingDetail({ symbol }: { symbol: string }) {
  const [res, reload] = useResource(
    (signal) => api.optionsIntelSymbol(symbol, { signal }),
    [symbol],
  );
  return (
    <ResourceView
      resource={res}
      what={tr(`${symbol} 期权`, `${symbol} options`)}
      onRetry={reload}
    >
      {(u) =>
        !u ? null : (
          <Panel
            title={tr(
              `${u.underlying} - ${u.provider}，${u.status}（截至 ${fmtDate(u.as_of)}）`,
              `${u.underlying} - ${u.provider}, ${u.status} (as of ${fmtDate(u.as_of)})`,
            )}
          >
            <p className="muted">
              {tr(
                `现价 ${fmtNum(u.underlying_price)}，来自 ${u.underlying_price_source}；IV 历史：${u.iv_history_basis ?? "-"}；`,
                `Spot ${fmtNum(u.underlying_price)} from ${u.underlying_price_source}; IV history: ${u.iv_history_basis ?? "-"}; `,
              )}
              {tr("板块", "sector")} {fmtText(u.classification?.sector ?? null)}{" "}
              / {fmtText(u.classification?.industry ?? null)} (
              {fmtText(u.classification?.source ?? null)})
            </p>
            <div className="table-wrap">
              <table aria-label={tr("期权指标", "Options metrics")}>
                <thead>
                  <tr>
                    <th>{tr("指标", "Metric")}</th>
                    <th className="num">{tr("数值", "Value")}</th>
                    <th>{tr("公式", "Formula")}</th>
                    <th className="num">{tr("置信度", "Conf.")}</th>
                    <th>{tr("标记", "Flags")}</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.values(u.metrics).map((m) => (
                    <tr key={m.name}>
                      <td>{m.name}</td>
                      <td className="num">
                        {m.value === null ? "—" : fmtNum(m.value, 4)}
                      </td>
                      <td className="muted">{m.formula}</td>
                      <td className="num">{fmtNum(m.confidence, 2)}</td>
                      <td>{m.flags.join(", ")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="muted">
              {tr("标记：", "Flags: ")}
              {u.flags.join(", ") || tr("无", "none")}
            </p>
          </Panel>
        )
      }
    </ResourceView>
  );
}

function MarketOptionsIntel() {
  const [res, reload] = useResource(
    (signal) => api.optionsIntel({ signal }),
    [],
  );
  const [cal] = useResource((signal) => api.optionsCalibration({ signal }), []);
  const [rows, reloadRows] = useResource(async (signal) => {
    const ov = await api.optionsIntel({ signal });
    const syms = Object.keys(ov.data?.coverage ?? {});
    const out = await Promise.all(
      syms.map((s) =>
        api.optionsIntelSymbol(s, { signal }).then((e) => e.data),
      ),
    );
    return { ...ov, data: out.filter((x): x is OiUnderlying => x !== null) };
  }, []);
  useAutoRefresh(reload, 60_000);
  useAutoRefresh(reloadRows, 60_000);
  const [symbol, setSymbol] = useState<string | null>(null);
  const SHORT = shortLabels();
  const QUESTIONS = questions();
  return (
    <div>
      <p className="notice notice-warn" data-testid="oi-disclaimer">
        {tr(
          "以下分数基于真实期权链、按规则计算，未经校准（UNCALIBRATED）；做市商 Gamma 只是持仓推算（POSITIONING_PROXY）；由数据商 IV 算出的希腊值属于模型计算（MODEL_COMPUTED）。不构成交易信号。",
          "Rule-based, UNCALIBRATED scores from real option chains; dealer gamma is a POSITIONING_PROXY; Greeks from a vendor IV are MODEL_COMPUTED. Not a trading signal.",
        )}
      </p>
      <ResourceView
        resource={res}
        what={tr("期权概览", "options overview")}
        onRetry={reload}
      >
        {(ov: OiOverview | null) =>
          !ov ? null : (
            <>
              <Panel
                title={tr(
                  `市场期权概览（截至 ${ov.as_of ? fmtDate(ov.as_of) : "尚未运行"}；规则 ${ov.rule_version}）`,
                  `Market Options Overview (as of ${ov.as_of ? fmtDate(ov.as_of) : "not run yet"}; rule ${ov.rule_version})`,
                )}
              >
                <div className="table-wrap">
                  <table aria-label={tr("市场问题", "Market questions")}>
                    <thead>
                      <tr>
                        <th>{tr("问题", "Question")}</th>
                        <th>{tr("答案", "Answer")}</th>
                        <th>{tr("规则 / 依据", "Rule / basis")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {Object.entries(QUESTIONS).map(([k, q]) => {
                        const a = ov.answers[k] ?? {};
                        return (
                          <tr key={k} data-testid={`answer-${k}`}>
                            <td>{q}</td>
                            <td>{brief(a.answer)}</td>
                            <td className="muted">
                              {fmtText(
                                (a.rule ??
                                  a.conditioning ??
                                  a.reason ??
                                  null) as string | null,
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </Panel>
              <Panel title={tr("风险提醒", "Risk Alerts")}>
                <ul data-testid="oi-alerts">
                  {Object.entries(ov.answers)
                    .filter(
                      ([, a]) =>
                        ALERT_ANSWERS.has(String(a.answer)) ||
                        (Array.isArray(a.answer) && a.answer.length > 0),
                    )
                    .map(([k, a]) => (
                      <li key={k}>
                        {QUESTIONS[k] ?? k}: {brief(a.answer)}
                      </li>
                    ))}
                </ul>
              </Panel>
              <Panel
                title={tr(
                  "指数对比（指数及其跟踪 ETF 只算一次）",
                  "Index Comparison (index + tracking ETF counted once)",
                )}
              >
                <div className="table-wrap">
                  <table aria-label={tr("指数对比", "Index comparison")}>
                    <thead>
                      <tr>
                        <th>{tr("分组", "Group")}</th>
                        <th>{tr("类型", "Kind")}</th>
                        <th>{tr("状态", "Status")}</th>
                        {COMPONENTS.map((c) => (
                          <th key={c} className="num">
                            {SHORT[c]}
                          </th>
                        ))}
                        <th>{tr("代表标的", "Representative")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {Object.values(ov.groups)
                        .filter((g) => g.kind === "INDEX_CLUSTER")
                        .map((g) => (
                          <GroupRow key={g.group} g={g} />
                        ))}
                    </tbody>
                  </table>
                </div>
              </Panel>
              <Panel
                title={tr(
                  "板块对比（仅个股；显示等权结果，流动性 / 市值加权见 API）",
                  "Sector Comparison (single stocks only; equal-weight shown, liquidity / market-cap in the API)",
                )}
              >
                <div className="table-wrap">
                  <table aria-label={tr("板块对比", "Sector comparison")}>
                    <thead>
                      <tr>
                        <th>{tr("分组", "Group")}</th>
                        <th>{tr("类型", "Kind")}</th>
                        <th>{tr("状态", "Status")}</th>
                        {COMPONENTS.map((c) => (
                          <th key={c} className="num">
                            {SHORT[c]}
                          </th>
                        ))}
                        <th>{tr("成分", "Members")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {Object.values(ov.groups)
                        .filter((g) => g.kind === "STOCKS")
                        .map((g) => (
                          <GroupRow key={g.group} g={g} />
                        ))}
                    </tbody>
                  </table>
                </div>
              </Panel>
              <Panel
                title={tr(
                  `数据源健康度（无风险利率 ${fmtNum(ov.risk_free_rate.value * 100, 2)}% - ${ov.risk_free_rate.basis}；${ov.persistence}）`,
                  `Data Provider Health (risk-free ${fmtNum(ov.risk_free_rate.value * 100, 2)}% - ${ov.risk_free_rate.basis}; ${ov.persistence})`,
                )}
              >
                <ul>
                  {Object.entries(ov.providers).map(([k, v]) => (
                    <li key={k} data-testid={`oi-provider-${k}`}>
                      {k}: <TextStatus value={v.status ?? null} />{" "}
                      {fmtText(v.detail ?? null)}
                    </li>
                  ))}
                </ul>
                {Object.keys(ov.errors).length > 0 && (
                  <details>
                    <summary>
                      {tr(
                        `${Object.keys(ov.errors).length} 个数据源出错`,
                        `${Object.keys(ov.errors).length} source errors`,
                      )}
                    </summary>
                    <ul>
                      {Object.entries(ov.errors).map(([k, v]) => (
                        <li key={k}>
                          {k}: {v}
                        </li>
                      ))}
                    </ul>
                  </details>
                )}
              </Panel>
            </>
          )
        }
      </ResourceView>
      <ResourceView
        resource={rows}
        what={tr("标的", "underlyings")}
        onRetry={reloadRows}
      >
        {(us: OiUnderlying[]) => (
          <>
            <Panel title={tr("个股期权情绪", "Individual Options Sentiment")}>
              <div className="table-wrap">
                <table
                  aria-label={tr(
                    "个股期权情绪",
                    "Individual options sentiment",
                  )}
                >
                  <thead>
                    <tr>
                      <th>{tr("标的", "Underlying")}</th>
                      <th>{tr("类型", "Type")}</th>
                      <th>{tr("状态", "Status")}</th>
                      <th>{tr("数据源", "Provider")}</th>
                      {COMPONENTS.map((c) => (
                        <th key={c} className="num">
                          {SHORT[c]}
                        </th>
                      ))}
                      <th>{tr("标记", "Flags")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {us.map((u) => (
                      <tr key={u.underlying} data-testid="oi-row">
                        <td>
                          <button
                            type="button"
                            className="link"
                            onClick={() => setSymbol(u.underlying)}
                          >
                            {u.underlying}
                          </button>
                        </td>
                        <td>{u.asset_type}</td>
                        <td>
                          <TextStatus value={u.status} />
                        </td>
                        <td>{u.provider}</td>
                        {COMPONENTS.map((c) => (
                          <td key={c} className="num">
                            {score(u.components[c]?.score)}
                          </td>
                        ))}
                        <td className="muted">{u.flags.join(", ")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Panel>
            {symbol && <UnderlyingDetail symbol={symbol} />}
            <Panel title={tr("隐含波动率 / 实际波动率监控", "IV / RV Monitor")}>
              <div className="table-wrap">
                <table
                  aria-label={tr("隐含波动率与实际波动率监控", "IV RV monitor")}
                >
                  <thead>
                    <tr>
                      <th>{tr("标的", "Underlying")}</th>
                      <th className="num">{tr("平值 IV", "ATM IV")}</th>
                      <th className="num">IV30</th>
                      <th className="num">RV20</th>
                      <th className="num">IV/RV</th>
                      <th className="num">{tr("IV 排名", "IV rank")}</th>
                      <th className="num">{tr("期限斜率", "Term slope")}</th>
                      <th className="num">RR25</th>
                      <th className="num">{tr("看跌偏斜", "Put skew")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {us
                      .filter((u) => u.status !== "NOT_AVAILABLE")
                      .map((u) => (
                        <tr key={u.underlying}>
                          <td>{u.underlying}</td>
                          <td className="num">{metric(u, "atm_iv")}</td>
                          <td className="num">{metric(u, "iv30")}</td>
                          <td className="num">
                            {metric(u, "historical_volatility_20d")}
                          </td>
                          <td className="num">{metric(u, "iv_rv_ratio", 2)}</td>
                          <td
                            className="num"
                            title={u.metrics.iv_rank?.flags.join(", ")}
                          >
                            {metric(u, "iv_rank", 2)}
                          </td>
                          <td className="num">
                            {metric(u, "term_structure_slope")}
                          </td>
                          <td className="num">
                            {metric(u, "risk_reversal_25d")}
                          </td>
                          <td className="num">{metric(u, "put_skew_25d")}</td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>
            </Panel>
            <Panel
              title={tr(
                "Gamma 与尾部风险监控（POSITIONING_PROXY，持仓推算）",
                "Gamma & Tail Risk Monitor (POSITIONING_PROXY)",
              )}
            >
              <div className="table-wrap">
                <table aria-label={tr("Gamma 与尾部风险", "Gamma and tail")}>
                  <thead>
                    <tr>
                      <th>{tr("标的", "Underlying")}</th>
                      <th className="num">{tr("现价", "Spot")}</th>
                      <th className="num">
                        {tr("GEX（每 1%）", "GEX (per 1%)")}
                      </th>
                      <th className="num">
                        {tr("Gamma 翻转点", "Gamma flip")}
                      </th>
                      <th className="num">{tr("看涨墙", "Call wall")}</th>
                      <th className="num">{tr("看跌墙", "Put wall")}</th>
                      <th className="num">
                        {tr("隐含波动幅度", "Implied move")}
                      </th>
                      <th className="num">{tr("尾部风险", "Tail risk")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {us
                      .filter((u) => u.status !== "NOT_AVAILABLE")
                      .map((u) => (
                        <tr key={u.underlying}>
                          <td>{u.underlying}</td>
                          <td className="num">{fmtNum(u.underlying_price)}</td>
                          <td className="num">
                            {metric(u, "gamma_exposure", 0)}
                          </td>
                          <td className="num">{metric(u, "gamma_flip", 2)}</td>
                          <td className="num">{metric(u, "call_wall", 2)}</td>
                          <td className="num">{metric(u, "put_wall", 2)}</td>
                          <td className="num">{metric(u, "implied_move")}</td>
                          <td className="num">
                            {score(u.components.tail_risk?.score)}
                          </td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>
            </Panel>
            <Panel title={tr("期权资金流监控", "Options Flow Monitor")}>
              <p className="notice notice-warn" data-testid="flow-uncertain">
                {tr(
                  "当前数据源不提供逐笔成交数据（带主动买卖方向的成交明细），因此资金流方向无法确定（FLOW_DIRECTION_UNCERTAIN）。下方的异常活动只是成交量与未平仓量的对比。",
                  "Trade-level data (time & sales with aggressor side) is not available from the running sources: flow direction is FLOW_DIRECTION_UNCERTAIN. Unusual activity below is volume vs open interest only.",
                )}
              </p>
              <ul>
                {us.flatMap((u) =>
                  u.unusual_activity.slice(0, 3).map((r, i) => (
                    <li key={`${u.underlying}-${i}`}>
                      {u.underlying} {String(r.type)} {String(r.strike)}{" "}
                      {String(r.expiry)}:{" "}
                      {tr(
                        `成交量 ${String(r.volume)}，未平仓量 ${String(r.open_interest)}`,
                        `volume ${String(r.volume)}, OI ${String(r.open_interest)}`,
                      )}
                    </li>
                  )),
                )}
              </ul>
            </Panel>
          </>
        )}
      </ResourceView>
      <ResourceView resource={cal} what={tr("校准", "calibration")}>
        {(c: OiCalibration | null) =>
          !c ? null : (
            <Panel
              title={tr(
                `历史情绪与校准（${fmtText(c.source ?? null)}；${c.status}；${c.first ?? ""} - ${c.last ?? ""}）`,
                `Historical Sentiment & Calibration (${fmtText(c.source ?? null)}; ${c.status}; ${c.first ?? ""} - ${c.last ?? ""})`,
              )}
            >
              <div className="table-wrap">
                <table aria-label={tr("校准", "Calibration")}>
                  <thead>
                    <tr>
                      <th>{tr("特征", "Feature")}</th>
                      <th>{tr("事件", "Event")}</th>
                      <th className="num">n</th>
                      <th className="num">Brier</th>
                      <th className="num">
                        {tr("基准（气候态）", "Climatology")}
                      </th>
                      <th className="num">{tr("技能分", "Skill")}</th>
                      <th className="num">{tr("校准误差", "Calib. error")}</th>
                      <th className="num">{tr("当前概率", "P (now)")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(c.walk_forward ?? []).map((t, i) => (
                      <tr key={i} data-testid="cal-row">
                        <td>{t.feature}</td>
                        <td>{t.event}</td>
                        <td className="num">{t.sample_size}</td>
                        <td className="num">{fmtNum(t.brier, 4)}</td>
                        <td className="num">
                          {fmtNum(t.climatology_brier, 4)}
                        </td>
                        <td className="num">{fmtNum(t.brier_skill, 3)}</td>
                        <td className="num">
                          {fmtNum(t.calibration_error, 3)}
                        </td>
                        <td className="num">
                          {t.current_probability === null
                            ? "—"
                            : `${fmtNum(t.current_probability * 100, 1)}%`}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="muted">
                {tr(
                  `滚动向前、按时点、不重叠的评估；技能分 <= 0 表示不比基础概率更好。美股各分项的历史记录（本服务进程）：${(c.history ?? []).length} 次运行。`,
                  `Walk-forward, point-in-time, non-overlapping evaluation; skill <= 0 means no better than the base rate. History of the US-equity components (this server process): ${(c.history ?? []).length} runs.`,
                )}
              </p>
            </Panel>
          )
        }
      </ResourceView>
    </div>
  );
}

/** Options Intelligence: the market-wide view and the Deep OTM scanner (otm-scan-v1). */
export function OptionsIntelPage({
  initialTab = "market",
}: {
  initialTab?: "market" | "otm";
}) {
  const [tab, setTab] = useState<"market" | "otm">(initialTab);
  return (
    <div className="page">
      <h1>{tr("期权情报", "Options Intelligence")}</h1>
      <div
        className="model-tabs"
        role="tablist"
        aria-label={tr("期权情报视图", "Options views")}
      >
        <button
          type="button"
          role="tab"
          aria-selected={tab === "market"}
          className={tab === "market" ? "tab active" : "tab"}
          onClick={() => setTab("market")}
          data-testid="tab-market"
        >
          {tr("市场期权情报", "Market options intelligence")}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "otm"}
          className={tab === "otm" ? "tab active" : "tab"}
          onClick={() => setTab("otm")}
          data-testid="tab-otm"
        >
          {tr("深度虚值扫描器", "Deep OTM Scanner")}
        </button>
      </div>
      {tab === "market" ? <MarketOptionsIntel /> : <DeepOtmScanner />}
    </div>
  );
}
