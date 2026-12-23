// Phase 11 Portfolio Risk (portfolio-risk-v1, 2026-12-23). Every number comes from the server's
// deterministic engine (pqp.portfolio_risk); this page only sends inputs and renders. Missing
// values show as "—". What-if and optimisation work on simulated copies: the platform never
// places orders and never changes a stored portfolio.
import { useMemo, useState, type FormEvent } from "react";
import {
  PR_COLLECTING,
  portfolioRiskApi,
  type AssetRisk,
  type BudgetCheck,
  type ComparisonRow,
  type Edit,
  type ExposureRow,
  type OptimizeResult,
  type OptionRow,
  type RiskReport,
  type Scenario,
  type ValuedPosition,
  type VarRow,
  type WhatIfResult,
} from "../api/portfolioRisk";
import { Panel } from "../components/Common";
import { FlagList } from "../components/FlagList";
import {
  Bar,
  Collecting,
  usePollRetry,
  heat,
  Line,
  money,
  pct,
  pnlHeat,
  ranked,
  Status,
  Table,
  Tabs,
} from "../components/RiskWidgets";
import { ResourceView } from "../components/States";
import { fmtNum, fmtText, MISSING, signClass } from "../format";
import { pick, tr } from "../i18n";
import { navigate } from "../state/router";
import { useMutation, useResource } from "../state/useResource";

const TABS = [
  ["overview", "组合总览", "Portfolio overview"],
  ["allocation", "资产配置", "Asset allocation"],
  ["exposure", "行业与主题暴露", "Sector & theme exposure"],
  ["correlation", "相关性热力图", "Correlation heatmap"],
  ["contribution", "风险贡献", "Risk contribution"],
  ["var", "历史 VaR / ES", "Historical VaR / ES"],
  ["stress", "压力测试矩阵", "Stress testing matrix"],
  ["factors", "因子暴露", "Factor exposure"],
  ["options", "期权风险", "Options risk"],
  ["optimize", "组合优化", "Portfolio optimisation"],
  ["whatif", "假设模拟", "What-if simulator"],
  ["budget", "风险预算预警", "Risk budget alerts"],
  ["quality", "数据质量", "Data quality"],
] as const;
type Tab = (typeof TABS)[number][0];

export const DIMENSIONS: [string, string, string][] = [
  ["sector", "行业", "Sector"],
  ["theme", "主题", "Theme"],
  ["industry", "细分行业", "Industry"],
  ["country", "国家", "Country"],
  ["asset_class", "资产类别", "Asset class"],
  ["style", "风格", "Style"],
  ["currency", "货币", "Currency"],
];

export function kindLabel(k: string): string {
  const t: Record<string, [string, string]> = {
    ACTUAL: ["实际持仓（手工录入）", "Actual (user-entered)"],
    MANUAL: ["手工组合", "Manual"],
    PAPER: ["模拟盘", "Paper"],
    MODEL: ["示例模型组合", "Model portfolio"],
    WHAT_IF: ["假设副本", "What-if copy"],
  };
  const p = t[k];
  return p ? pick(p[0], p[1]) : k;
}

function metricLabel(m: string): string {
  const t: Record<string, [string, string]> = {
    volatility: ["年化波动率", "Annual volatility"],
    beta: ["Beta", "Beta"],
    max_drawdown: ["最大回撤", "Max drawdown"],
    gross: ["总敞口", "Gross"],
    net: ["净敞口", "Net"],
    cash_weight: ["现金比例", "Cash weight"],
    budget_breaches: ["预算超限数", "Budget breaches"],
    asset_risk_contribution: ["单资产风险贡献", "Asset risk contribution"],
    sector_risk_contribution: ["行业风险贡献", "Sector risk contribution"],
    theme_exposure: ["主题暴露", "Theme exposure"],
    var_95_1d: ["1 日 95% VaR", "1-day 95% VaR"],
    min_cash: ["最低现金", "Minimum cash"],
    expected_return: ["预期收益（模型）", "Expected return (model)"],
    sharpe: ["夏普（模型）", "Sharpe (model)"],
    turnover: ["换手", "Turnover"],
    estimated_cost: ["估算成本", "Estimated cost"],
    effective_n: ["有效持仓数", "Effective N"],
    hhi: ["集中度 HHI", "HHI"],
    max_risk_contribution: ["最大风险贡献", "Max risk contribution"],
  };
  const p = t[m];
  return p ? pick(p[0], p[1]) : m.replace(/_/g, " ");
}

// ---- sections -------------------------------------------------------------------------------
function Overview({ r }: { r: RiskReport }) {
  const v = r.valuation;
  const var95 = r.risk.var.find(
    (x) => x.confidence === 0.95 && x.horizon_days === 1,
  );
  const dd = r.risk.drawdown;
  return (
    <>
      <div className="otm-summary" data-testid="pr-overview">
        <Kv k={tr("净值", "NAV")} v={`${money(v.nav)} ${v.base_currency}`} />
        <Kv k={tr("现金比例", "Cash")} v={pct(v.cash_weight)} />
        <Kv
          k={tr("总敞口 / 净敞口", "Gross / net")}
          v={`${pct(v.gross)} / ${pct(v.net)}`}
        />
        <Kv
          k={tr("年化波动率", "Annual vol")}
          v={pct(r.risk.volatility.value)}
        />
        <Kv
          k={tr("Beta（对基准）", "Beta (vs benchmark)")}
          v={fmtNum(r.risk.beta.value)}
        />
        <Kv
          k={tr("1 日 95% VaR（历史）", "1d 95% VaR (hist.)")}
          v={pct(var95?.historical.value)}
        />
        <Kv
          k={tr("1 日 95% ES（历史）", "1d 95% ES (hist.)")}
          v={pct(var95?.historical_es.value)}
        />
        <Kv
          k={tr("最大回撤 / 当前回撤", "Max / current drawdown")}
          v={`${pct(dd?.max.value)} / ${pct(dd?.current.value)}`}
        />
        <Kv
          k={tr("预算超限", "Budget breaches")}
          v={String(r.budget.breaches)}
        />
      </div>
      {r.model_unpriced && Object.keys(r.model_unpriced).length > 0 && (
        <p className="notice notice-warn" data-testid="pr-unpriced">
          {tr(
            "以下模型权重没有行情，未计入持仓，按现金处理：",
            "These model weights have no prices; they are not invested and stay as cash: ",
          )}
          {Object.entries(r.model_unpriced)
            .map(([s, w]) => `${s} ${pct(w)}`)
            .join("、")}
        </p>
      )}
      {r.pending_symbols && r.pending_symbols.length > 0 && (
        <p className="muted">
          {tr("仍在拉取：", "Still loading: ")}
          {r.pending_symbols.join(", ")}
        </p>
      )}
      <Panel title={tr("持仓", "Positions")}>
        <Table<ValuedPosition>
          testId="pr-positions"
          rows={v.positions}
          rowKey={(p) => p.symbol}
          cols={[
            { key: "s", zh: "代码", en: "Symbol", render: (p) => p.symbol },
            { key: "t", zh: "类型", en: "Type", render: (p) => p.asset_type },
            {
              key: "q",
              zh: "数量",
              en: "Quantity",
              num: true,
              render: (p) => fmtNum(p.quantity, 0),
            },
            {
              key: "p",
              zh: "价格",
              en: "Price",
              num: true,
              render: (p) => fmtNum(p.price),
            },
            {
              key: "mv",
              zh: "市值",
              en: "Market value",
              num: true,
              render: (p) => money(p.market_value),
            },
            {
              key: "w",
              zh: "权重",
              en: "Weight",
              num: true,
              render: (p) => pct(p.weight),
            },
            {
              key: "u",
              zh: "未实现盈亏",
              en: "Unrealised P&L",
              num: true,
              render: (p) => (
                <span className={signClass(p.unrealized_pnl)}>
                  {money(p.unrealized_pnl)}
                </span>
              ),
            },
            {
              key: "st",
              zh: "状态",
              en: "Status",
              render: (p) => <Status s={p.status} />,
            },
          ]}
        />
        <p className="muted small">
          {tr("盈亏方法：", "P&L method: ")}
          {r.pnl.method}
          {r.pnl.unrealized_missing.length > 0 &&
            tr(
              `；${r.pnl.unrealized_missing.length} 个持仓没有成本价，未实现盈亏不计算`,
              `; ${r.pnl.unrealized_missing.length} positions have no cost basis, so no unrealised P&L`,
            )}
        </p>
      </Panel>
      {dd && dd.path.length > 1 && (
        <Panel title={tr("回撤路径", "Drawdown path")}>
          <Line
            label={tr("组合回撤", "Portfolio drawdown")}
            points={dd.path.map((p) => ({ x: p.date, y: p.drawdown }))}
          />
        </Panel>
      )}
    </>
  );
}

function Kv({ k, v }: { k: string; v: string }) {
  return (
    <div>
      <span className="muted">{k}</span>
      <strong>{v}</strong>
    </div>
  );
}

function Allocation({ r }: { r: RiskReport }) {
  const rows = [...r.valuation.positions].sort(
    (a, b) => Math.abs(b.weight ?? 0) - Math.abs(a.weight ?? 0),
  );
  const c = r.risk.concentration;
  return (
    <>
      <Panel title={tr("资产权重", "Asset weights")}>
        <ul className="pr-bars" data-testid="pr-allocation">
          {rows.map((p) => (
            <li key={p.symbol}>
              <span>{p.symbol}</span>
              <Bar value={p.weight} max={1} />
            </li>
          ))}
          <li>
            <span>{tr("现金", "Cash")}</span>
            <Bar value={r.valuation.cash_weight} max={1} tone="warn" />
          </li>
        </ul>
      </Panel>
      {c && (
        <Panel title={tr("集中度", "Concentration")}>
          <div className="otm-summary">
            <Kv k="HHI" v={fmtNum(c.hhi, 3)} />
            <Kv
              k={tr("有效持仓数", "Effective N")}
              v={fmtNum(c.effective_n, 1)}
            />
            <Kv k={tr("前五大权重", "Top-5 weight")} v={pct(c.top5)} />
            <Kv
              k={tr("风险集中度 HHI", "Risk HHI")}
              v={fmtNum(c.risk_hhi, 3)}
            />
            <Kv
              k={tr("最大风险来源", "Largest risk")}
              v={c.largest_risk?.symbol ?? MISSING}
            />
          </div>
        </Panel>
      )}
    </>
  );
}

export interface Drill {
  dimension: string;
  group: string;
  members: string[];
}

function Exposure({
  r,
  onDrill,
}: {
  r: RiskReport;
  onDrill: (d: Drill) => void;
}) {
  const [dim, setDim] = useState("sector");
  const rows = r.exposure.dimensions[dim] ?? [];
  return (
    <>
      <div className="otm-form-row">
        <label>
          {tr("维度", "Dimension")}
          <select
            data-testid="pr-dimension"
            value={dim}
            onChange={(e) => setDim(e.target.value)}
          >
            {DIMENSIONS.map(([k, zh, en]) => (
              <option key={k} value={k}>
                {pick(zh, en)}
              </option>
            ))}
          </select>
        </label>
        <span className="muted">
          {tr(
            "点击一行钻取到该组的资产风险贡献",
            "Click a row to drill into its assets' risk",
          )}
        </span>
      </div>
      <Table<ExposureRow>
        testId="pr-exposure"
        rows={rows}
        rowKey={(x) => x.group}
        onRow={(x) =>
          onDrill({ dimension: dim, group: x.group, members: x.members })
        }
        cols={[
          { key: "g", zh: "分组", en: "Group", render: (x) => x.group },
          {
            key: "w",
            zh: "资金权重",
            en: "Capital weight",
            render: (x) => <Bar value={x.capital_weight} />,
          },
          {
            key: "n",
            zh: "净敞口",
            en: "Net",
            num: true,
            render: (x) => pct(x.net),
          },
          {
            key: "rc",
            zh: "风险贡献",
            en: "Risk contribution",
            render: (x) => <Bar value={x.risk_contribution} tone="warn" />,
          },
          {
            key: "m",
            zh: "成员",
            en: "Members",
            render: (x) => x.members.join(", "),
          },
        ]}
      />
      {dim === "theme" && (
        <p className="muted small">{r.exposure.theme_note}</p>
      )}
      <div className="otm-summary">
        <Kv
          k={tr("市场 Beta 暴露", "Market beta exposure")}
          v={fmtNum(r.exposure.market_beta_exposure)}
        />
        <Kv
          k={tr("利率每上升 100bp", "Per +100bp rates")}
          v={pct(r.exposure.rate_sensitivity_per_100bp)}
        />
        <Kv k={tr("分类版本", "Taxonomy")} v={r.exposure.taxonomy_version} />
      </div>
      {r.exposure.unclassified.length > 0 && (
        <p className="notice notice-warn">
          {tr("未分类：", "Unclassified: ")}
          {r.exposure.unclassified.join(", ")}
        </p>
      )}
    </>
  );
}

function Correlation({ r }: { r: RiskReport }) {
  const c = r.risk.covariance;
  if (!c)
    return (
      <p className="muted">{tr("没有协方差矩阵", "No covariance matrix")}</p>
    );
  return (
    <>
      <div className="table-wrap">
        <table className="cta-corr" data-testid="pr-heatmap">
          <thead>
            <tr>
              <th />
              {c.symbols.map((s) => (
                <th key={s}>{s}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {c.symbols.map((s, i) => (
              <tr key={s}>
                <th>{s}</th>
                {c.symbols.map((t, j) => {
                  const v = c.correlation[i]?.[j];
                  return (
                    <td
                      key={t}
                      style={{ background: heat(v) }}
                      title={`${s}/${t}`}
                    >
                      {fmtNum(v, 2)}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="muted small">
        {tr("估计方法", "Estimator")}: {r.risk.covariance_method} ·{" "}
        {tr("收缩强度", "shrinkage")} {fmtNum(c.shrinkage, 3)} ·{" "}
        {tr("条件数", "condition number")} {fmtNum(c.condition_number, 1)} ·{" "}
        {c.psd ? tr("正半定", "PSD") : tr("非正半定", "not PSD")}
        {c.repaired && tr("（已修复）", " (repaired)")} · {r.risk.observations}{" "}
        {tr("个交易日", "days")}
      </p>
    </>
  );
}

function Contribution({
  r,
  drill,
  clear,
  pid,
}: {
  r: RiskReport;
  drill: Drill | null;
  clear: () => void;
  pid: string;
}) {
  const rows = Object.entries(r.risk.assets)
    .filter(([s]) => !drill || drill.members.includes(s))
    .sort(
      ([, a], [, b]) => (b.risk_contribution ?? 0) - (a.risk_contribution ?? 0),
    );
  return (
    <>
      {drill && (
        <p className="notice" data-testid="pr-drill">
          {tr("钻取：", "Drill-down: ")}
          {drill.group} → {drill.members.join(" / ")}{" "}
          <button type="button" className="link-btn" onClick={clear}>
            {tr("显示全部", "Show all")}
          </button>
        </p>
      )}
      <Table<[string, AssetRisk]>
        testId="pr-contribution"
        rows={rows}
        rowKey={([s]) => s}
        cols={[
          { key: "s", zh: "资产", en: "Asset", render: ([s]) => s },
          {
            key: "w",
            zh: "Delta 等效权重",
            en: "Delta-equiv. weight",
            num: true,
            render: ([, a]) => pct(a.delta_equivalent_weight),
          },
          {
            key: "v",
            zh: "波动率",
            en: "Volatility",
            num: true,
            render: ([, a]) => pct(a.volatility),
          },
          {
            key: "b",
            zh: "Beta",
            en: "Beta",
            num: true,
            render: ([, a]) => fmtNum(a.beta),
          },
          {
            key: "rc",
            zh: "风险贡献",
            en: "Risk contribution",
            render: ([, a]) => <Bar value={a.risk_contribution} tone="warn" />,
          },
          {
            key: "mv",
            zh: "边际 VaR",
            en: "Marginal VaR",
            num: true,
            render: ([, a]) => pct(a.marginal_var_95_1d, 3),
          },
          {
            key: "cv",
            zh: "成分 VaR",
            en: "Component VaR",
            num: true,
            render: ([, a]) => pct(a.component_var_95_1d, 3),
          },
          {
            key: "dd",
            zh: "最大回撤",
            en: "Max drawdown",
            num: true,
            render: ([, a]) => pct(a.max_drawdown),
          },
          {
            key: "go",
            zh: "策略层级",
            en: "Strategies",
            render: ([s]) => (
              <button
                type="button"
                className="link-btn"
                data-testid={`pr-to-coord-${s}`}
                onClick={(e) => {
                  e.stopPropagation();
                  navigate("coordination", `${pid}/${s}`);
                }}
              >
                {tr("CTA / 多周期 / 期权 →", "CTA / MTF / options →")}
              </button>
            ),
          },
        ]}
      />
      <p className="muted small">
        {tr(
          "风险贡献 = 权重 × 边际风险 ÷ 组合波动率，合计 100%；成分 VaR 为参数法 1 日 95%。",
          "Risk contribution = weight × marginal risk ÷ portfolio volatility (sums to 100%); component VaR is parametric 1-day 95%.",
        )}
      </p>
    </>
  );
}

function VarSection({ r }: { r: RiskReport }) {
  return (
    <>
      <Table<VarRow>
        testId="pr-var"
        rows={r.risk.var}
        rowKey={(v) => `${v.confidence}-${v.horizon_days}`}
        cols={[
          {
            key: "c",
            zh: "置信度",
            en: "Confidence",
            render: (v) => pct(v.confidence, 0),
          },
          {
            key: "h",
            zh: "期限（天）",
            en: "Horizon (days)",
            num: true,
            render: (v) => String(v.horizon_days),
          },
          {
            key: "hv",
            zh: "历史 VaR",
            en: "Historical VaR",
            num: true,
            render: (v) => pct(v.historical.value),
          },
          {
            key: "he",
            zh: "历史 ES",
            en: "Historical ES",
            num: true,
            render: (v) => pct(v.historical_es.value),
          },
          {
            key: "pv",
            zh: "参数 VaR",
            en: "Parametric VaR",
            num: true,
            render: (v) => pct(v.parametric.value),
          },
          {
            key: "pe",
            zh: "参数 ES",
            en: "Parametric ES",
            num: true,
            render: (v) => pct(v.parametric_es.value),
          },
          {
            key: "mv",
            zh: "蒙特卡洛 VaR",
            en: "Monte Carlo VaR",
            num: true,
            render: (v) => pct(v.monte_carlo?.value),
          },
        ]}
      />
      <h3>{tr("不同历史窗口", "By history window")}</h3>
      <Table
        testId="pr-windows"
        rows={r.windows}
        rowKey={(w) => String(w.window)}
        cols={[
          {
            key: "w",
            zh: "窗口（天）",
            en: "Window (days)",
            num: true,
            render: (w) => String(w.window),
          },
          {
            key: "s",
            zh: "状态",
            en: "Status",
            render: (w) => <Status s={w.status} />,
          },
          {
            key: "v",
            zh: "波动率",
            en: "Volatility",
            num: true,
            render: (w) => pct(w.volatility),
          },
          {
            key: "h95",
            zh: "历史 VaR 95%",
            en: "Hist. VaR 95%",
            num: true,
            render: (w) => pct(w.historical_var_95),
          },
          {
            key: "p95",
            zh: "参数 VaR 95%",
            en: "Param. VaR 95%",
            num: true,
            render: (w) => pct(w.parametric_var_95),
          },
          {
            key: "h99",
            zh: "历史 VaR 99%",
            en: "Hist. VaR 99%",
            num: true,
            render: (w) => pct(w.historical_var_99),
          },
          {
            key: "es",
            zh: "ES 95%",
            en: "ES 95%",
            num: true,
            render: (w) => pct(w.historical_es_95),
          },
          {
            key: "dd",
            zh: "最大回撤",
            en: "Max drawdown",
            num: true,
            render: (w) => pct(w.max_drawdown),
          },
        ]}
      />
      <p className="muted small">
        {r.risk.var[0]?.historical.formula} · {r.risk.return_basis}
      </p>
    </>
  );
}

function ScenarioDetail({ s }: { s: Scenario }) {
  return (
    <div data-testid="pr-scenario-detail">
      <h3>
        {s.label} · <span className={signClass(s.pnl)}>{pct(s.pnl)}</span>{" "}
        {s.pnl_value != null && `(${money(s.pnl_value)})`}
      </h3>
      {s.reason && <p className="muted">{s.reason}</p>}
      {s.residual_band_95 && (
        <p className="muted small">
          {tr("95% 残差区间", "95% residual band")}:{" "}
          {pct(s.residual_band_95[0])} ~ {pct(s.residual_band_95[1])}
        </p>
      )}
      <Table
        rows={s.assets ?? []}
        rowKey={(a) => a.symbol}
        cols={[
          { key: "s", zh: "资产", en: "Asset", render: (a) => a.symbol },
          {
            key: "r",
            zh: "冲击后收益",
            en: "Shocked return",
            num: true,
            render: (a) => pct(a.return),
          },
          {
            key: "p",
            zh: "对组合贡献",
            en: "P&L (of NAV)",
            num: true,
            render: (a) => (
              <span className={signClass(a.pnl)}>{pct(a.pnl, 3)}</span>
            ),
          },
          {
            key: "m",
            zh: "方法",
            en: "Method",
            render: (a) => a.method ?? (a.option ? "BS" : tr("线性", "linear")),
          },
        ]}
      />
      {s.sectors && (
        <p className="small">
          {ranked(s.sectors)
            .map(([g, v]) => `${g} ${pct(v)}`)
            .join(" · ")}
        </p>
      )}
    </div>
  );
}

function Stress({ r, pid }: { r: RiskReport; pid: string }) {
  const [picked, setPicked] = useState<Scenario | null>(null);
  const [sox, setSox] = useState("-0.15");
  const [ndx, setNdx] = useState("");
  const [vix, setVix] = useState("");
  const [custom, runCustom] = useMutation((body: Record<string, unknown>) =>
    portfolioRiskApi.stress(pid, body),
  );
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const shocks: Record<string, number> = {};
    for (const [k, v] of [
      ["SOX", sox],
      ["NDX", ndx],
      ["VIX", vix],
    ] as const)
      if (v.trim() !== "" && Number.isFinite(Number(v))) shocks[k] = Number(v);
    void runCustom({ label: tr("自定义", "custom"), method: "FACTOR", shocks });
  };
  const groups = useMemo(() => {
    const m = new Map<string, Scenario[]>();
    for (const s of r.stress.scenarios)
      m.set(s.group, [...(m.get(s.group) ?? []), s]);
    return [...m.entries()];
  }, [r]);
  return (
    <>
      <div className="pr-matrix" data-testid="pr-stress">
        {groups.map(([g, ss]) => (
          <div key={g} className="pr-matrix-row">
            <span className="muted">{g}</span>
            {ss.map((s) => (
              <button
                key={s.key}
                type="button"
                className="pr-cell"
                style={{ background: pnlHeat(s.pnl) }}
                title={s.reason ?? s.label}
                onClick={() => setPicked(s)}
              >
                <small>{s.label}</small>
                <b>{s.pnl == null ? MISSING : pct(s.pnl)}</b>
              </button>
            ))}
          </div>
        ))}
      </div>
      <p className="muted small">
        {r.stress.method_note} · {tr("可用因子", "factors")}:{" "}
        {r.stress.factors_available.join(", ") || MISSING}
        {r.stress.factors_missing.length > 0 &&
          ` · ${tr("缺失", "missing")}: ${r.stress.factors_missing.join(", ")}`}
      </p>
      {picked && <ScenarioDetail s={picked} />}
      <Panel
        title={tr(
          "自定义情景（小数，-0.15 = 跌 15%）",
          "Custom scenario (fraction, -0.15 = -15%)",
        )}
      >
        <form className="otm-form-row" onSubmit={submit}>
          <label>
            SOX
            <input
              data-testid="pr-shock-sox"
              value={sox}
              onChange={(e) => setSox(e.target.value)}
            />
          </label>
          <label>
            NDX
            <input value={ndx} onChange={(e) => setNdx(e.target.value)} />
          </label>
          <label>
            VIX
            <input value={vix} onChange={(e) => setVix(e.target.value)} />
          </label>
          <button type="submit" data-testid="pr-stress-run">
            {tr("运行", "Run")}
          </button>
        </form>
        {custom.kind !== "idle" && (
          <ResourceView
            resource={custom}
            what={tr("情景结果", "scenario result")}
          >
            {(d) =>
              d.scenario ? (
                <ScenarioDetail s={d.scenario} />
              ) : (
                <Collecting data={d} />
              )
            }
          </ResourceView>
        )}
      </Panel>
    </>
  );
}

function Factors({ r }: { r: RiskReport }) {
  const f = r.factors;
  return (
    <>
      <div className="otm-summary">
        <Kv k={tr("状态", "Status")} v={f.status} />
        <Kv
          k={tr("系统性波动", "Systematic vol")}
          v={pct(f.systematic_volatility)}
        />
        <Kv k={tr("残差波动", "Residual vol")} v={pct(f.residual_volatility)} />
        <Kv
          k={tr("残差方差占比", "Residual share")}
          v={pct(f.residual_share_of_variance)}
        />
      </div>
      <Table
        testId="pr-factors"
        rows={f.factors}
        rowKey={(x) => x.key}
        cols={[
          {
            key: "k",
            zh: "因子",
            en: "Factor",
            render: (x) => `${x.label} (${x.definition})`,
          },
          {
            key: "e",
            zh: "暴露（Beta）",
            en: "Exposure (beta)",
            num: true,
            render: (x) => fmtNum(f.exposure[x.key]),
          },
          {
            key: "rc",
            zh: "风险贡献",
            en: "Risk contribution",
            render: (x) => (
              <Bar value={f.risk_contribution[x.key]} tone="warn" />
            ),
          },
          {
            key: "ret",
            zh: "年化收益贡献",
            en: "Annual return contrib.",
            num: true,
            render: (x) => pct(f.return_contribution_annual[x.key]),
          },
          {
            key: "vif",
            zh: "VIF",
            en: "VIF",
            num: true,
            render: (x) => fmtNum(f.vif[x.key], 1),
          },
        ]}
      />
      {f.missing_factors.length > 0 && (
        <p className="muted">
          {tr(
            "缺少历史的因子（未使用）：",
            "Factors without history (not used): ",
          )}
          {f.missing_factors.join(", ")}
        </p>
      )}
      <p className="small">{f.interpretation}</p>
      <FlagList flags={f.flags} />
    </>
  );
}

function Options({ r }: { r: RiskReport }) {
  const o = r.options;
  if (!o || (!o.positions.length && !o.missing.length))
    return (
      <p className="muted">{tr("组合没有期权持仓", "No option positions")}</p>
    );
  const g = o.scenario_grid;
  return (
    <>
      <Table<OptionRow>
        testId="pr-options"
        rows={o.positions}
        rowKey={(x) => x.code}
        cols={[
          { key: "c", zh: "合约", en: "Contract", render: (x) => x.code },
          {
            key: "n",
            zh: "张数",
            en: "Contracts",
            num: true,
            render: (x) => fmtNum(x.contracts, 0),
          },
          {
            key: "iv",
            zh: "隐含波动",
            en: "IV",
            num: true,
            render: (x) => pct(x.iv, 1),
          },
          {
            key: "d",
            zh: "美元 Delta",
            en: "$ delta",
            num: true,
            render: (x) => money(x.dollar_delta),
          },
          {
            key: "g",
            zh: "Gamma（每 1%）",
            en: "Gamma (per 1%)",
            num: true,
            render: (x) => money(x.dollar_gamma_1pct),
          },
          {
            key: "v",
            zh: "Vega（每 1 点）",
            en: "Vega (per vol pt)",
            num: true,
            render: (x) => fmtNum(x.vega_per_vol_point),
          },
          {
            key: "t",
            zh: "Theta（每天）",
            en: "Theta (per day)",
            num: true,
            render: (x) => fmtNum(x.theta_per_day),
          },
          {
            key: "src",
            zh: "希腊值来源",
            en: "Greeks source",
            render: (x) => x.greeks_source,
          },
          {
            key: "q",
            zh: "报价",
            en: "Quote",
            render: (x) =>
              `${x.source}${x.quote_time ? ` @ ${x.quote_time}` : ""}`,
          },
        ]}
      />
      {o.missing.length > 0 && (
        <p className="notice notice-warn">
          {tr("缺少报价或隐含波动、未计入：", "No quote / IV, not included: ")}
          {o.missing.join(", ")}
        </p>
      )}
      {g && g.pnl.length > 0 && (
        <>
          <h3>
            {tr(
              "标的价格 × 隐含波动情景（占净值）",
              "Spot × IV scenarios (of NAV)",
            )}
          </h3>
          <div className="table-wrap">
            <table className="cta-corr" data-testid="pr-option-grid">
              <thead>
                <tr>
                  <th>{tr("标的 \\ IV", "Spot \\ IV")}</th>
                  {g.iv.map((v) => (
                    <th key={v}>{pct(v, 0)}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {g.spot.map((s, i) => (
                  <tr key={s}>
                    <th>{pct(s, 0)}</th>
                    {g.iv.map((v, j) => {
                      const x = g.pnl[i]?.[j];
                      return (
                        <td key={v} style={{ background: pnlHeat(x, 0.05) }}>
                          {pct(x)}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="muted small">{g.includes}</p>
        </>
      )}
      <p className="muted small">{o.note}</p>
    </>
  );
}

const METHODS: [string, string, string][] = [
  ["MIN_VARIANCE", "最小方差", "Minimum variance"],
  ["RISK_PARITY", "风险平价", "Risk parity"],
  ["MAX_DIVERSIFICATION", "最大分散", "Maximum diversification"],
  ["MEAN_VARIANCE", "均值-方差", "Mean-variance"],
  ["TARGET_VOLATILITY", "目标波动率", "Target volatility"],
  ["MIN_CVAR", "最小 CVaR", "Minimum CVaR"],
];

function Optimize({ pid }: { pid: string }) {
  const [method, setMethod] = useState("MIN_VARIANCE");
  const [maxW, setMaxW] = useState("0.25");
  const [tv, setTv] = useState("0.15");
  const [add, setAdd] = useState("");
  const [res, run] = useMutation((body: Record<string, unknown>) =>
    portfolioRiskApi.optimize(pid, body),
  );
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const body: Record<string, unknown> = { method, max_weight: Number(maxW) };
    if (method === "TARGET_VOLATILITY") body["target_volatility"] = Number(tv);
    const syms = add
      .split(/[\s,]+/)
      .map((s) => s.trim().toUpperCase())
      .filter(Boolean);
    if (syms.length) body["add_symbols"] = syms;
    void run(body);
  };
  return (
    <>
      <form className="otm-form-row" onSubmit={submit}>
        <label>
          {tr("方法", "Method")}
          <select
            data-testid="pr-opt-method"
            value={method}
            onChange={(e) => setMethod(e.target.value)}
          >
            {METHODS.map(([k, zh, en]) => (
              <option key={k} value={k}>
                {pick(zh, en)}
              </option>
            ))}
          </select>
        </label>
        <label>
          {tr("单资产上限", "Max weight")}
          <input value={maxW} onChange={(e) => setMaxW(e.target.value)} />
        </label>
        {method === "TARGET_VOLATILITY" && (
          <label>
            {tr("目标波动率", "Target vol")}
            <input value={tv} onChange={(e) => setTv(e.target.value)} />
          </label>
        )}
        <label>
          {tr("加入候选（逗号分隔）", "Add candidates")}
          <input
            value={add}
            placeholder="AMD,SPY"
            onChange={(e) => setAdd(e.target.value)}
          />
        </label>
        <button type="submit" data-testid="pr-opt-run">
          {tr("计算（仅模拟）", "Optimise (simulation)")}
        </button>
      </form>
      {res.kind !== "idle" && (
        <ResourceView
          resource={res}
          what={tr("优化结果", "optimisation result")}
        >
          {(d) => (d.result ? <OptimizeView d={d} /> : <Collecting data={d} />)}
        </ResourceView>
      )}
    </>
  );
}

function OptimizeView({ d }: { d: OptimizeResult }) {
  const r = d.result;
  const keys = [
    "expected_return",
    "volatility",
    "sharpe",
    "var_95_1d",
    "max_risk_contribution",
    "effective_n",
    "turnover",
    "estimated_cost",
    "cash",
  ];
  const num = (o: Record<string, unknown>, k: string) =>
    typeof o[k] === "number" ? (o[k] as number) : null;
  return (
    <div data-testid="pr-opt-result">
      <p>
        <Status s={r.status} /> {r.violations.join("; ")}
      </p>
      <Table
        rows={ranked({ ...r.weights })}
        rowKey={([s]) => s}
        cols={[
          { key: "s", zh: "资产", en: "Asset", render: ([s]) => s },
          {
            key: "w",
            zh: "目标权重",
            en: "Target weight",
            render: ([, w]) => <Bar value={w} />,
          },
          {
            key: "c",
            zh: "变化",
            en: "Change",
            num: true,
            render: ([s]) => (
              <span className={signClass(r.changes[s])}>
                {pct(r.changes[s])}
              </span>
            ),
          },
        ]}
      />
      <Table
        rows={keys}
        rowKey={(k) => k}
        cols={[
          { key: "k", zh: "指标", en: "Metric", render: (k) => metricLabel(k) },
          {
            key: "b",
            zh: "优化前",
            en: "Before",
            num: true,
            render: (k) =>
              k === "effective_n" || k === "sharpe"
                ? fmtNum(num(r.before, k))
                : pct(num(r.before, k)),
          },
          {
            key: "a",
            zh: "优化后",
            en: "After",
            num: true,
            render: (k) =>
              k === "effective_n" || k === "sharpe"
                ? fmtNum(num(r.after, k))
                : pct(num(r.after, k)),
          },
        ]}
      />
      {d.sensitivity && (
        <p className="small">
          {tr("稳定性", "Stability")}:{" "}
          <Status s={String(d.sensitivity["stability"] ?? "")} /> ·{" "}
          {tr("平均权重变化", "mean weight change")}{" "}
          {pct(d.sensitivity["mean_abs_weight_change"] as number)} ·{" "}
          {String(d.sensitivity["method"] ?? "")}
        </p>
      )}
      <p className="muted small">
        {d.expected_returns.source}: {d.expected_returns.note} · {d.note}
      </p>
    </div>
  );
}

const OPS: [string, string, string][] = [
  ["add_weight", "增加权重", "Add weight"],
  ["set_weight", "设定权重", "Set weight"],
  ["set_quantity", "设定股数", "Set shares"],
  ["add_quantity", "增加股数", "Add shares"],
  ["set_cash_weight", "设定现金比例", "Set cash weight"],
];

export function Comparison({ d }: { d: WhatIfResult }) {
  return (
    <div data-testid="pr-whatif-result">
      <p className="small">
        {tr(`已应用 ${d.applied} 项`, `${d.applied} edit(s) applied`)} ·{" "}
        {d.original_untouched
          ? tr("原组合未改动", "original portfolio untouched")
          : MISSING}
      </p>
      {d.edits
        .filter((e) => e.status !== "APPLIED")
        .map((e, i) => (
          <p key={i} className="notice notice-warn">
            <Status s={e.status} /> {fmtText(e.edit)} {e.reason}
          </p>
        ))}
      <Table<ComparisonRow>
        testId="pr-comparison"
        rows={d.comparison.rows}
        rowKey={(x) => x.metric}
        cols={[
          {
            key: "m",
            zh: "指标",
            en: "Metric",
            render: (x) => metricLabel(x.metric),
          },
          {
            key: "b",
            zh: "之前",
            en: "Before",
            num: true,
            render: (x) =>
              x.metric === "budget_breaches" || x.metric === "beta"
                ? fmtNum(x.before)
                : pct(x.before),
          },
          {
            key: "a",
            zh: "之后",
            en: "After",
            num: true,
            render: (x) =>
              x.metric === "budget_breaches" || x.metric === "beta"
                ? fmtNum(x.after)
                : pct(x.after),
          },
          {
            key: "d",
            zh: "差异",
            en: "Difference",
            num: true,
            render: (x) => (
              <span className={signClass(x.difference)}>
                {x.metric === "budget_breaches" || x.metric === "beta"
                  ? fmtNum(x.difference)
                  : pct(x.difference)}
              </span>
            ),
          },
        ]}
      />
      <h3>{tr("行业风险", "Sector risk")}</h3>
      <Table
        rows={d.comparison.sector_risk}
        rowKey={(x, i) => String(x["group"] ?? i)}
        cols={[
          {
            key: "g",
            zh: "行业",
            en: "Sector",
            render: (x) => String(x["group"]),
          },
          {
            key: "b",
            zh: "风险贡献（前）",
            en: "Risk (before)",
            num: true,
            render: (x) => pct(x["risk_before"] as number),
          },
          {
            key: "a",
            zh: "风险贡献（后）",
            en: "Risk (after)",
            num: true,
            render: (x) => pct(x["risk_after"] as number),
          },
        ]}
      />
      <p className="muted small">{d.note}</p>
    </div>
  );
}

function WhatIf({ pid }: { pid: string }) {
  const [op, setOp] = useState("add_weight");
  const [sym, setSym] = useState("NVDA");
  const [val, setVal] = useState("0.02");
  const [edits, setEdits] = useState<Edit[]>([]);
  const [res, run] = useMutation((e: Edit[]) =>
    portfolioRiskApi.whatif(pid, e),
  );
  const add = (e: FormEvent) => {
    e.preventDefault();
    const n = Number(val);
    if (!Number.isFinite(n)) return;
    const edit: Edit =
      op === "set_cash_weight"
        ? { op, weight: n }
        : op.endsWith("quantity")
          ? { op, symbol: sym.trim().toUpperCase(), quantity: n }
          : { op, symbol: sym.trim().toUpperCase(), weight: n };
    setEdits((x) => [...x, edit]);
  };
  return (
    <>
      <form className="otm-form-row" onSubmit={add}>
        <label>
          {tr("操作", "Edit")}
          <select
            data-testid="pr-whatif-op"
            value={op}
            onChange={(e) => setOp(e.target.value)}
          >
            {OPS.map(([k, zh, en]) => (
              <option key={k} value={k}>
                {pick(zh, en)}
              </option>
            ))}
          </select>
        </label>
        {op !== "set_cash_weight" && (
          <label>
            {tr("代码", "Symbol")}
            <input
              data-testid="pr-whatif-symbol"
              value={sym}
              onChange={(e) => setSym(e.target.value)}
            />
          </label>
        )}
        <label>
          {tr("数值", "Value")}
          <input
            data-testid="pr-whatif-value"
            value={val}
            onChange={(e) => setVal(e.target.value)}
          />
        </label>
        <button type="submit" data-testid="pr-whatif-add">
          {tr("加入", "Add")}
        </button>
      </form>
      {edits.length > 0 && (
        <ul className="small" data-testid="pr-whatif-edits">
          {edits.map((e, i) => (
            <li key={i}>{fmtText(e)}</li>
          ))}
        </ul>
      )}
      <div className="otm-form-row">
        <button
          type="button"
          data-testid="pr-whatif-run"
          disabled={!edits.length}
          onClick={() => void run(edits)}
        >
          {tr("模拟（不改变原组合）", "Simulate (original unchanged)")}
        </button>
        <button type="button" className="link-btn" onClick={() => setEdits([])}>
          {tr("清空", "Clear")}
        </button>
      </div>
      {res.kind !== "idle" && (
        <ResourceView resource={res} what={tr("模拟结果", "simulation")}>
          {(d) =>
            d.comparison ? <Comparison d={d} /> : <Collecting data={d} />
          }
        </ResourceView>
      )}
    </>
  );
}

function Budget({ r }: { r: RiskReport }) {
  const order: Record<string, number> = {
    BREACH: 0,
    NEAR: 1,
    UNKNOWN: 2,
    WITHIN: 3,
  };
  const checks = [...r.budget.checks].sort(
    (a, b) => (order[a.status] ?? 9) - (order[b.status] ?? 9),
  );
  return (
    <>
      <p>
        <strong>{r.budget.label}</strong> · {tr("超限", "breaches")}{" "}
        {r.budget.breaches} · {tr("未知", "unknown")} {r.budget.unknown}
      </p>
      <Table<BudgetCheck>
        testId="pr-budget"
        rows={checks}
        rowKey={(c) => `${c.metric}-${c.object}`}
        cols={[
          {
            key: "s",
            zh: "状态",
            en: "Status",
            render: (c) => <Status s={c.status} />,
          },
          { key: "o", zh: "对象", en: "Object", render: (c) => c.object },
          {
            key: "m",
            zh: "指标",
            en: "Metric",
            render: (c) => metricLabel(c.metric),
          },
          {
            key: "c",
            zh: "当前",
            en: "Current",
            num: true,
            render: (c) =>
              c.metric.includes("beta") ? fmtNum(c.current) : pct(c.current),
          },
          {
            key: "a",
            zh: "上限",
            en: "Limit",
            num: true,
            render: (c) =>
              c.metric.includes("beta") ? fmtNum(c.allowed) : pct(c.allowed),
          },
          {
            key: "p",
            zh: "降风险方案（模拟）",
            en: "De-risking proposal (simulated)",
            render: (c) =>
              (c.proposals ?? []).map((p, i) => (
                <div key={i} className="small">
                  {p.action}
                  {p.metric_after != null && ` → ${pct(p.metric_after)}`}
                  {!p.feasible && ` (${tr("不可行", "infeasible")})`}
                </div>
              )),
          },
        ]}
      />
      <p className="muted small">{r.budget.note}</p>
    </>
  );
}

function Quality({ r }: { r: RiskReport }) {
  const q = r.data_quality;
  const g = r.governance;
  return (
    <>
      <p>
        <Status s={q.status} /> {q.note}
      </p>
      <Table
        testId="pr-quality"
        rows={q.symbols}
        rowKey={(s) => s.symbol}
        cols={[
          { key: "s", zh: "代码", en: "Symbol", render: (s) => s.symbol },
          {
            key: "d",
            zh: "最新日期",
            en: "Last date",
            render: (s) => s.last_date ?? MISSING,
          },
          {
            key: "c",
            zh: "收盘价",
            en: "Close",
            num: true,
            render: (s) => fmtNum(s.last_close),
          },
          { key: "src", zh: "来源", en: "Source", render: (s) => s.source },
          {
            key: "f",
            zh: "标记",
            en: "Flags",
            render: (s) => <FlagList flags={s.flags} />,
          },
          {
            key: "x",
            zh: "排除原因",
            en: "Excluded",
            render: (s) => s.excluded ?? "",
          },
        ]}
      />
      {Object.keys(q.fetch_failures).length > 0 && (
        <details>
          <summary>
            {tr(
              `${Object.keys(q.fetch_failures).length} 个代码取数失败（因子 / 基准，相关结果显示为“—”）`,
              `${Object.keys(q.fetch_failures).length} symbols failed to load (factors / benchmarks; dependent results show "—")`,
            )}
          </summary>
          <ul className="small">
            {Object.entries(q.fetch_failures).map(([s, e]) => (
              <li key={s}>
                {s}: {e}
              </li>
            ))}
          </ul>
        </details>
      )}
      <h3>{tr("版本与来源", "Versions and sources")}</h3>
      <div className="otm-summary" data-testid="pr-governance">
        <Kv k={tr("引擎版本", "Engine")} v={g.engine_version} />
        <Kv k={tr("计算时间", "Computed at")} v={g.computed_at} />
        <Kv k={tr("数据截至", "Data as of")} v={g.data_as_of ?? MISSING} />
        <Kv k={tr("分类版本", "Taxonomy")} v={g.taxonomy_version} />
        <Kv k={tr("输入版本", "Input version")} v={g.input_version} />
        <Kv k={tr("校准", "Calibration")} v={g.calibration} />
      </div>
      <p className="muted small">
        {g.sources.join(" · ")} · {g.no_execution}
      </p>
    </>
  );
}

// ---- create a portfolio ---------------------------------------------------------------------
/** Parses "MU 100" and "MU 2027-03-19 P 90 2" lines into position objects (input only). */
export function parsePositions(text: string): {
  positions: Record<string, unknown>[];
  errors: string[];
} {
  const positions: Record<string, unknown>[] = [];
  const errors: string[] = [];
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    const p = line.split(/\s+/);
    if (p.length === 2 && Number.isFinite(Number(p[1]))) {
      positions.push({ symbol: p[0]!.toUpperCase(), quantity: Number(p[1]) });
    } else if (
      p.length >= 5 &&
      /^\d{4}-\d{2}-\d{2}$/.test(p[1]!) &&
      /^[CP]$/i.test(p[2]!) &&
      Number.isFinite(Number(p[3])) &&
      Number.isFinite(Number(p[4]))
    ) {
      const o: Record<string, unknown> = {
        asset_type: "OPTION",
        underlying: p[0]!.toUpperCase(),
        expiry: p[1],
        right: p[2]!.toUpperCase(),
        strike: Number(p[3]),
        quantity: Number(p[4]),
        multiplier: 100,
      };
      for (const kv of p.slice(5)) {
        const [k, v] = kv.split("=");
        if ((k === "iv" || k === "price") && Number.isFinite(Number(v)))
          o[k] = Number(v);
      }
      positions.push(o);
    } else errors.push(line);
  }
  return { positions, errors };
}

function CreateForm({ onCreated }: { onCreated: (id: string) => void }) {
  const [id, setId] = useState("my-book");
  const [kind, setKind] = useState("MANUAL");
  const [cash, setCash] = useState("10000");
  const [text, setText] = useState("MU 100\nXLU 200");
  const [bad, setBad] = useState<string[]>([]);
  const [res, run] = useMutation((b: Record<string, unknown>) =>
    portfolioRiskApi.create(b),
  );
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const { positions, errors } = parsePositions(text);
    setBad(errors);
    if (errors.length) return;
    const ok = await run({
      id: id.trim().toLowerCase(),
      name: id.trim(),
      kind,
      positions,
      cash: { USD: Number(cash) || 0 },
    });
    if (ok) onCreated(id.trim().toLowerCase());
  };
  return (
    <details className="pr-create">
      <summary data-testid="pr-create-open">
        {tr("新建 / 修改组合", "Create / replace a portfolio")}
      </summary>
      <form onSubmit={(e) => void submit(e)} data-testid="pr-create">
        <div className="otm-form-row">
          <label>
            {tr("组合编号（小写字母、数字、-）", "Id (lowercase, digits, -)")}
            <input value={id} onChange={(e) => setId(e.target.value)} />
          </label>
          <label>
            {tr("类型", "Kind")}
            <select value={kind} onChange={(e) => setKind(e.target.value)}>
              {["MANUAL", "PAPER", "ACTUAL"].map((k) => (
                <option key={k} value={k}>
                  {kindLabel(k)}
                </option>
              ))}
            </select>
          </label>
          <label>
            {tr("现金（美元）", "Cash (USD)")}
            <input value={cash} onChange={(e) => setCash(e.target.value)} />
          </label>
        </div>
        <label className="pr-textarea">
          {tr(
            "持仓：每行“代码 股数”；期权写“标的 到期日 C/P 行权价 张数 [iv=0.45] [price=3.2]”",
            'Positions: one per line, "SYMBOL SHARES"; options "UNDERLYING EXPIRY C/P STRIKE CONTRACTS [iv=0.45] [price=3.2]"',
          )}
          <textarea
            rows={5}
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
        </label>
        {bad.length > 0 && (
          <p className="notice notice-warn">
            {tr("无法识别的行：", "Lines not understood: ")}
            {bad.join(" | ")}
          </p>
        )}
        <button type="submit" data-testid="pr-create-save">
          {tr("保存（只存本机服务内存）", "Save (server memory only)")}
        </button>
        {res.kind === "error" && <p className="neg">{res.error.message}</p>}
      </form>
    </details>
  );
}

// ---- page -----------------------------------------------------------------------------------
export function PortfolioRiskPage({ id }: { id?: string | null }) {
  const [tab, setTab] = useState<Tab>("overview");
  const [pid, setPid] = useState<string>(id ?? "model-ai-tech");
  const [refresh, setRefresh] = useState(0);
  const [drill, setDrill] = useState<Drill | null>(null);
  const [list, reloadList] = useResource(
    (signal) => portfolioRiskApi.portfolios({ signal }),
    [],
  );
  const [res, reload] = useResource(
    (signal) => portfolioRiskApi.report(pid, refresh > 0, { signal }),
    [pid, refresh],
  );
  usePollRetry(res, reload, PR_COLLECTING);
  const portfolios =
    list.kind === "ok" ? (list.envelope.data?.portfolios ?? []) : [];
  const onDrill = (d: Drill) => {
    setDrill(d);
    setTab("contribution");
  };

  return (
    <div className="page cta-page pr-page">
      <h1>{tr("组合风险", "Portfolio risk")}</h1>
      <p className="notice notice-warn" data-testid="pr-disclaimer">
        {tr(
          "组合风险引擎（portfolio-risk-v1）：VaR / ES、风险贡献、压力测试、因子、风险预算、期权和优化全部由服务器按固定公式计算，未经校准。假设模拟和优化只作用于副本，不会改变你的组合。仅供研究，不构成投资建议，平台不会下单。",
          "Portfolio risk engine (portfolio-risk-v1): VaR / ES, risk contribution, stress tests, factors, budgets, options and optimisation are computed by the server with fixed, uncalibrated formulas. What-if and optimisation work on copies and never change your portfolio. Research only, not investment advice; the platform never places orders.",
        )}
      </p>
      <div className="otm-form-row">
        <label>
          {tr("组合", "Portfolio")}
          <select
            data-testid="pr-portfolio"
            value={pid}
            onChange={(e) => {
              setPid(e.target.value);
              setDrill(null);
            }}
          >
            {!portfolios.some((p) => p.id === pid) && (
              <option value={pid}>{pid}</option>
            )}
            {portfolios.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name || p.id} · {kindLabel(p.kind)}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          data-testid="pr-refresh"
          onClick={() => setRefresh((n) => n + 1)}
        >
          {tr("重新取数", "Refresh data")}
        </button>
        <button
          type="button"
          className="link-btn"
          onClick={() => navigate("coordination", pid)}
        >
          {tr("策略协同 →", "Strategy coordination →")}
        </button>
      </div>
      <CreateForm
        onCreated={(n) => {
          reloadList();
          setPid(n);
        }}
      />
      <Tabs
        tabs={TABS}
        tab={tab}
        setTab={setTab}
        prefix="pr"
        label={tr("风险视图", "Risk views")}
      />
      {tab === "optimize" ? (
        <Optimize pid={pid} />
      ) : tab === "whatif" ? (
        <WhatIf pid={pid} />
      ) : (
        <ResourceView
          resource={res}
          onRetry={reload}
          what={tr("组合风险", "portfolio risk")}
        >
          {(r) =>
            !r.valuation ? (
              <Collecting data={r} />
            ) : (
              <>
                {tab === "overview" && <Overview r={r} />}
                {tab === "allocation" && <Allocation r={r} />}
                {tab === "exposure" && <Exposure r={r} onDrill={onDrill} />}
                {tab === "correlation" && <Correlation r={r} />}
                {tab === "contribution" && (
                  <Contribution
                    r={r}
                    drill={drill}
                    clear={() => setDrill(null)}
                    pid={pid}
                  />
                )}
                {tab === "var" && <VarSection r={r} />}
                {tab === "stress" && <Stress r={r} pid={pid} />}
                {tab === "factors" && <Factors r={r} />}
                {tab === "options" && <Options r={r} />}
                {tab === "budget" && <Budget r={r} />}
                {tab === "quality" && <Quality r={r} />}
              </>
            )
          }
        </ResourceView>
      )}
    </div>
  );
}
