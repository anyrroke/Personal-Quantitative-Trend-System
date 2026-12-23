// Phase 11 Strategy Coordination (coordination-v1, 2026-12-23). The server joins CTA,
// multi-timeframe, options-momentum and DCF outputs with the portfolio risk engine; this page
// only filters what to show and renders. Filters never recompute anything. Every suggestion
// links back to its strategy signals and risk numbers. Simulated only; never orders.
import { useEffect, useMemo, useState, type FormEvent } from "react";
import {
  coordinationApi,
  portfolioRiskApi,
  type CoordinationOverview,
  type Edit,
  type Instrument,
  type Plan,
  type Signal,
  type Suggestion,
} from "../api/portfolioRisk";
import { Panel } from "../components/Common";
import { FlagList } from "../components/FlagList";
import {
  Bar,
  Collecting,
  usePollRetry,
  money,
  pct,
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
import { Comparison, kindLabel } from "./PortfolioRiskPage";

const TABS = [
  ["overview", "组合策略总览", "Portfolio strategy overview"],
  ["cta", "CTA 信号矩阵", "CTA signal matrix"],
  ["mtf", "多周期趋势矩阵", "Multi-timeframe trend matrix"],
  ["options", "期权动量确认", "Options momentum confirmation"],
  ["dcf", "基本面 / DCF 背景", "Fundamental / DCF context"],
  ["conflicts", "策略冲突监控", "Strategy conflict monitor"],
  ["budget", "风险预算监控", "Risk budget monitor"],
  ["sector", "行业风险集中度", "Sector risk concentration"],
  ["sizing", "风险调整仓位", "Risk-adjusted sizing"],
  ["whatif", "策略到组合假设模拟", "Strategy-to-portfolio what-if"],
  ["adjust", "风险调整建议", "Suggested risk adjustments"],
  ["fresh", "信号新鲜度 / 数据质量", "Signal freshness / data quality"],
] as const;
type Tab = (typeof TABS)[number][0];

const TF = ["MTF_1D", "MTF_4H", "MTF_1H", "MTF_30M", "MTF_15M"];
const STRATEGIES: [string, string, string][] = [
  ["", "全部策略", "All strategies"],
  ["CTA", "CTA 趋势", "CTA trend"],
  ["MTF", "多周期", "Multi-timeframe"],
  ["OPTIONS", "期权动量", "Options momentum"],
  ["DCF", "DCF 估值", "DCF valuation"],
];
const HORIZONS: [string, string, string][] = [
  ["", "全部周期", "All horizons"],
  ["LONG", "长期", "Long"],
  ["MEDIUM", "中期", "Medium"],
  ["SHORT", "短期", "Short"],
  ["INTRADAY", "日内", "Intraday"],
];
const LEVELS: [string, string, string][] = [
  ["", "全部风险等级", "All risk levels"],
  ["HIGH", "高（有严重冲突或超限）", "High (severe conflict / breach)"],
  ["MEDIUM", "中", "Medium"],
  ["LOW", "低", "Low"],
];
const REGIMES = [
  "BULL_TREND",
  "BEAR_TREND",
  "SIDEWAYS",
  "HIGH_VOLATILITY",
  "LOW_VOLATILITY",
  "TRANSITION",
];

export function dirLabel(d: string | null | undefined): string {
  const t: Record<string, [string, string]> = {
    STRONG_BULLISH: ["强烈看涨", "Strong bullish"],
    BULLISH_WEAK: ["偏多（弱）", "Bullish (weak)"],
    BEARISH_WEAK: ["偏空（弱）", "Bearish (weak)"],
    BULLISH: ["看涨", "Bullish"],
    NEUTRAL: ["中性", "Neutral"],
    BEARISH: ["看跌", "Bearish"],
    STRONG_BEARISH: ["强烈看跌", "Strong bearish"],
    UNKNOWN: ["未知", "Unknown"],
    CONFIRMING: ["确认", "Confirming"],
    WEAKENING: ["转弱", "Weakening"],
    BREAKDOWN: ["破位", "Breakdown"],
    ALIGNED: ["一致", "Aligned"],
    MOSTLY_ALIGNED: ["大体一致", "Mostly aligned"],
    MIXED: ["分歧", "Mixed"],
    CONFLICTED: ["冲突", "Conflicted"],
    CHEAP: ["低估", "Cheap"],
    FAIR: ["合理", "Fair"],
    EXPENSIVE: ["偏贵", "Expensive"],
    EXTREMELY_EXPENSIVE: ["严重高估", "Extremely expensive"],
    CONFIRMS: ["期权确认", "Confirms"],
    CONTRADICTS: ["期权反向", "Contradicts"],
    NEUTRAL_CONFIRMATION: ["期权中性", "Neutral"],
  };
  const p = d ? t[d] : undefined;
  return p ? pick(p[0], p[1]) : (d ?? MISSING);
}

function dirClass(d: string | null | undefined): string {
  if (!d) return "";
  if (d.includes("BULL") || d === "CONFIRMING" || d === "CHEAP") return "pos";
  if (d.includes("BEAR") || d === "BREAKDOWN" || d.includes("EXPENSIVE"))
    return "neg";
  return "";
}

export function actionLabel(a: string): string {
  const t: Record<string, [string, string]> = {
    INCREASE: ["模拟：加仓", "Simulated: increase"],
    REDUCE: ["模拟：减仓", "Simulated: reduce"],
    HOLD: ["模拟：保持", "Simulated: hold"],
    NO_NEW_RISK: ["不新增风险", "No new risk"],
    UNKNOWN: ["数据不足", "Insufficient data"],
  };
  const p = t[a];
  return p ? pick(p[0], p[1]) : a;
}

function bindText(b: {
  object: string;
  metric: string;
  value: number | null;
  limit: number | null;
}): string {
  const f = (v: number | null) =>
    b.metric.includes("beta") ? fmtNum(v) : pct(v);
  return `${b.object} ${b.metric} ${f(b.value)} > ${f(b.limit)}`;
}

function conflictLabel(t: string): string {
  const m: Record<string, [string, string]> = {
    OPPORTUNITY_CONFLICT: ["机会冲突", "Opportunity conflict"],
    TIMING_CONFLICT: ["时机冲突", "Timing conflict"],
    CONFIRMATION_CONFLICT: ["确认冲突", "Confirmation conflict"],
    VALUATION_CONFLICT: ["估值冲突", "Valuation conflict"],
    PORTFOLIO_RISK_CONFLICT: ["组合风险冲突", "Portfolio risk conflict"],
    DATA_CONFLICT: ["数据冲突", "Data conflict"],
  };
  const p = m[t];
  return p ? pick(p[0], p[1]) : t;
}

/** Highest conflict severity of an instrument (display grouping only). */
export function riskLevel(i: Instrument): string {
  const s = i.conflicts.map((c) => c.severity);
  if (s.includes("HIGH") || (i.sizing?.binding_constraints.length ?? 0) > 0)
    return "HIGH";
  if (s.includes("MEDIUM")) return "MEDIUM";
  return "LOW";
}

interface Filters {
  instrument: string;
  sector: string;
  theme: string;
  strategy: string;
  horizon: string;
  level: string;
}
const NO_FILTER: Filters = {
  instrument: "",
  sector: "",
  theme: "",
  strategy: "",
  horizon: "",
  level: "",
};

function sigMatch(s: Signal, f: Filters): boolean {
  if (
    f.strategy &&
    !(s.strategy === f.strategy || s.strategy.startsWith(`${f.strategy}_`))
  )
    return false;
  if (f.horizon && s.horizon !== f.horizon) return false;
  return true;
}

export function applyFilters(rows: Instrument[], f: Filters): Instrument[] {
  const q = f.instrument.trim().toUpperCase();
  return rows.filter(
    (i) =>
      (!q || i.symbol.includes(q)) &&
      (!f.sector || i.sector === f.sector) &&
      (!f.theme || i.themes.includes(f.theme)) &&
      (!f.level || riskLevel(i) === f.level) &&
      (!f.strategy && !f.horizon
        ? true
        : i.signals.some((s) => sigMatch(s, f))),
  );
}

const sig = (i: Instrument, strategy: string) =>
  i.signals.find((s) => s.strategy === strategy);

function DirCell({ s }: { s: Signal | undefined }) {
  if (!s) return <span className="muted">{MISSING}</span>;
  return (
    <span className={dirClass(s.direction)} title={s.explanation}>
      {dirLabel(s.direction)}
      {s.score != null && <small> {fmtNum(s.score)}</small>}
      {s.validity !== "VALID" && (
        <small className="muted"> ({s.validity})</small>
      )}
    </span>
  );
}

// ---- detail (drill to one instrument) -------------------------------------------------------
function Detail({
  i,
  data,
  onWhatIf,
}: {
  i: Instrument;
  data: CoordinationOverview;
  onWhatIf: (e: Edit[]) => void;
}) {
  const sug = data.suggestions.find((s) => s.symbol === i.symbol);
  const z = i.sizing;
  const change = z?.suggested_change ?? null;
  return (
    <Panel title={`${i.symbol} · ${i.sector}`}>
      <div data-testid="co-detail">
        <p>
          {tr("长期", "Long term")}:{" "}
          <b className={dirClass(i.consensus.long_term_trend.direction)}>
            {dirLabel(i.consensus.long_term_trend.direction)}
          </b>{" "}
          · {tr("短期", "Short term")}:{" "}
          <b className={dirClass(i.consensus.short_term_trend.direction)}>
            {dirLabel(i.consensus.short_term_trend.direction)}
          </b>{" "}
          · {tr("期权", "Options")}:{" "}
          {dirLabel(i.consensus.options_confirmation)} ·{" "}
          {tr("估值", "Valuation")}:{" "}
          {dirLabel(i.consensus.fundamental_valuation)} ·{" "}
          {tr("整体", "Overall")}:{" "}
          <b>{dirLabel(i.consensus.overall_alignment)}</b>
        </p>
        <Table<Signal>
          rows={i.signals}
          rowKey={(s) => s.id}
          cols={[
            { key: "s", zh: "策略", en: "Strategy", render: (s) => s.strategy },
            {
              key: "d",
              zh: "方向",
              en: "Direction",
              render: (s) => <DirCell s={s} />,
            },
            {
              key: "c",
              zh: "置信度",
              en: "Confidence",
              num: true,
              render: (s) => pct(s.confidence, 0),
            },
            { key: "h", zh: "周期", en: "Horizon", render: (s) => s.horizon },
            {
              key: "t",
              zh: "数据时间",
              en: "Data time",
              render: (s) => s.data_time ?? MISSING,
            },
            {
              key: "v",
              zh: "模型版本",
              en: "Model",
              render: (s) => s.model_version,
            },
            {
              key: "e",
              zh: "说明",
              en: "Explanation",
              render: (s) => <small>{s.explanation}</small>,
            },
          ]}
        />
        {i.conflicts.length > 0 && (
          <ul className="small">
            {i.conflicts.map((c, k) => (
              <li key={k}>
                <Status s={c.severity} /> {conflictLabel(c.type)}（{c.code}）：
                {c.reason} → {c.handling}
              </li>
            ))}
          </ul>
        )}
        {z && (
          <>
            <h3>{tr("仓位计算依据", "Sizing basis")}</h3>
            <div className="otm-summary">
              <Kv
                k={tr("CTA 模型目标", "CTA model target")}
                v={pct(z.model_target_weight)}
              />
              <Kv
                k={tr("当前权重", "Current weight")}
                v={pct(z.current_weight)}
              />
              <Kv
                k={tr("风险预算允许", "Risk budget allows")}
                v={pct(z.risk_allowed_weight)}
              />
              <Kv
                k={tr("冲突折减", "Conflict scale")}
                v={fmtNum(z.conflict_scale)}
              />
              <Kv
                k={tr("模拟建议权重", "Suggested (simulated)")}
                v={pct(z.suggested_weight)}
              />
              <Kv
                k={tr("与组合相关性", "Corr. to book")}
                v={fmtNum(z.corr_to_book)}
              />
            </div>
            <ul className="small" data-testid="co-explanation">
              {z.explanation.map((e, k) => (
                <li key={k}>{e}</li>
              ))}
            </ul>
            {z.binding_constraints.length > 0 && (
              <p className="notice notice-warn">
                {tr("受限于：", "Bound by: ")}
                {z.binding_constraints.map(bindText).join("；")}
              </p>
            )}
          </>
        )}
        {sug && <Trace s={sug} />}
        {change != null && Math.abs(change) > 1e-9 && (
          <button
            type="button"
            data-testid="co-detail-whatif"
            onClick={() =>
              onWhatIf([
                {
                  op: "add_weight",
                  symbol: i.symbol,
                  weight: Number(change.toFixed(4)),
                },
              ])
            }
          >
            {tr(
              "在假设模拟中试算这一调整",
              "Try this change in the what-if simulator",
            )}
          </button>
        )}
        <button
          type="button"
          className="link-btn"
          onClick={() => navigate("portfolio-risk", data.portfolio.id)}
        >
          {tr("← 返回组合风险", "← Portfolio risk")}
        </button>
      </div>
    </Panel>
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

function Trace({ s }: { s: Suggestion }) {
  return (
    <details data-testid="co-trace">
      <summary>
        {tr(
          "追溯：原始信号与配置版本",
          "Trace: source signals and config versions",
        )}
      </summary>
      <ul className="small">
        {s.trace.signals.map((t) => (
          <li key={t.id}>
            {t.id} · {dirLabel(t.direction)} · {t.validity} ·{" "}
            {t.data_time ?? MISSING} · {t.model_version}
          </li>
        ))}
      </ul>
      <p className="muted small">{fmtText(s.trace["config"])}</p>
    </details>
  );
}

// ---- sections -------------------------------------------------------------------------------
function Overview({
  d,
  rows,
  pick_,
}: {
  d: CoordinationOverview;
  rows: Instrument[];
  pick_: (s: string) => void;
}) {
  const r = d.regime;
  return (
    <>
      <div className="otm-summary" data-testid="co-overview">
        <Kv
          k={tr("组合", "Portfolio")}
          v={`${d.portfolio.name || d.portfolio.id} · ${kindLabel(d.portfolio.kind)}`}
        />
        <Kv
          k={tr("市场状态", "Regime")}
          v={`${r.regime}${r.override ? tr("（模拟）", " (simulated)") : ""}`}
        />
        <Kv
          k={tr("状态来源", "Regime source")}
          v={`${r.source} · ${r.cta_regime ?? MISSING}`}
        />
        <Kv
          k={tr("组合波动率", "Portfolio vol")}
          v={pct(d.current_risk.summary["volatility"] as number)}
        />
        <Kv
          k={tr("预算超限", "Budget breaches")}
          v={String(d.current_risk.breaches)}
        />
        <Kv k={tr("压力测试频率", "Stress frequency")} v={r.stress_frequency} />
      </div>
      {r.limit_changes.length > 0 && (
        <p className="notice notice-warn">
          {tr("该市场状态下的预算调整：", "Budget changes in this regime: ")}
          {r.limit_changes
            .map((c) => `${c.limit} ${fmtNum(c.before)} → ${fmtNum(c.after)}`)
            .join("；")}
        </p>
      )}
      {r.checks.map((c) => (
        <p key={c.code} className="notice">
          {c.message}
        </p>
      ))}
      <Table<Instrument>
        testId="co-instruments"
        rows={rows}
        rowKey={(i) => i.symbol}
        onRow={(i) => pick_(i.symbol)}
        cols={[
          { key: "s", zh: "代码", en: "Symbol", render: (i) => i.symbol },
          { key: "sec", zh: "行业", en: "Sector", render: (i) => i.sector },
          {
            key: "l",
            zh: "长期",
            en: "Long term",
            render: (i) => (
              <span className={dirClass(i.consensus.long_term_trend.direction)}>
                {dirLabel(i.consensus.long_term_trend.direction)}
              </span>
            ),
          },
          {
            key: "st",
            zh: "短期",
            en: "Short term",
            render: (i) => dirLabel(i.consensus.short_term_trend.direction),
          },
          {
            key: "o",
            zh: "一致性",
            en: "Alignment",
            render: (i) => dirLabel(i.consensus.overall_alignment),
          },
          {
            key: "c",
            zh: "冲突",
            en: "Conflicts",
            num: true,
            render: (i) => String(i.conflicts.length),
          },
          {
            key: "lv",
            zh: "风险等级",
            en: "Risk level",
            render: (i) => <Status s={riskLevel(i)} />,
          },
          {
            key: "a",
            zh: "模拟动作",
            en: "Simulated action",
            render: (i) => (i.sizing ? actionLabel(i.sizing.status) : MISSING),
          },
          {
            key: "w",
            zh: "建议权重",
            en: "Suggested weight",
            num: true,
            render: (i) => pct(i.sizing?.suggested_weight),
          },
        ]}
      />
      <p className="muted small">{d.note}</p>
    </>
  );
}

function CtaMatrix({
  rows,
  pick_,
}: {
  rows: Instrument[];
  pick_: (s: string) => void;
}) {
  return (
    <Table<Instrument>
      testId="co-cta"
      rows={rows}
      rowKey={(i) => i.symbol}
      onRow={(i) => pick_(i.symbol)}
      cols={[
        { key: "s", zh: "代码", en: "Symbol", render: (i) => i.symbol },
        {
          key: "d",
          zh: "CTA 方向",
          en: "CTA direction",
          render: (i) => <DirCell s={sig(i, "CTA")} />,
        },
        {
          key: "c",
          zh: "置信度",
          en: "Confidence",
          num: true,
          render: (i) => pct(sig(i, "CTA")?.confidence, 0),
        },
        {
          key: "rg",
          zh: "CTA 状态",
          en: "CTA regime",
          render: (i) =>
            fmtText(sig(i, "CTA")?.explanation.split("regime ")[1]),
        },
        {
          key: "t",
          zh: "CTA 目标权重",
          en: "CTA target",
          num: true,
          render: (i) => pct(i.sizing?.model_target_weight),
        },
        {
          key: "f",
          zh: "标记",
          en: "Flags",
          render: (i) => <FlagList flags={sig(i, "CTA")?.flags ?? []} />,
        },
      ]}
    />
  );
}

function MtfMatrix({
  rows,
  pick_,
}: {
  rows: Instrument[];
  pick_: (s: string) => void;
}) {
  return (
    <Table<Instrument>
      testId="co-mtf"
      rows={rows}
      rowKey={(i) => i.symbol}
      onRow={(i) => pick_(i.symbol)}
      cols={[
        { key: "s", zh: "代码", en: "Symbol", render: (i) => i.symbol },
        ...TF.map((t) => ({
          key: t,
          zh: t.replace("MTF_", "").toLowerCase(),
          en: t.replace("MTF_", "").toLowerCase(),
          render: (i: Instrument) => <DirCell s={sig(i, t)} />,
        })),
        {
          key: "st",
          zh: "短期判断",
          en: "Short-term view",
          render: (i) => dirLabel(i.consensus.short_term_trend.direction),
        },
        {
          key: "hc",
          zh: "周期冲突",
          en: "Horizon conflict",
          render: (i) =>
            i.consensus.time_horizon_conflict
              ? tr("是", "yes")
              : tr("否", "no"),
        },
      ]}
    />
  );
}

function OptionsConf({
  rows,
  d,
}: {
  rows: Instrument[];
  d: CoordinationOverview;
}) {
  return (
    <>
      <p className="muted small">
        {tr(
          "期权和估值数据只对持仓和指定的详细代码拉取（每次最多 8 个），其余显示“未请求”。",
          "Options and valuation are fetched only for holdings and the detail symbols (at most 8); others show NOT_REQUESTED.",
        )}{" "}
        {tr("当前详细代码", "Detail symbols")}:{" "}
        {d.detail_symbols.join(", ") || MISSING}
      </p>
      <Table<Instrument>
        testId="co-options"
        rows={rows}
        rowKey={(i) => i.symbol}
        cols={[
          { key: "s", zh: "代码", en: "Symbol", render: (i) => i.symbol },
          {
            key: "o",
            zh: "期权动量",
            en: "Options momentum",
            render: (i) => <DirCell s={sig(i, "OPTIONS")} />,
          },
          {
            key: "c",
            zh: "对趋势的确认",
            en: "Confirmation",
            render: (i) => dirLabel(i.consensus.options_confirmation),
          },
          {
            key: "e",
            zh: "依据",
            en: "Basis",
            render: (i) => (
              <small>{sig(i, "OPTIONS")?.explanation ?? MISSING}</small>
            ),
          },
          {
            key: "f",
            zh: "标记",
            en: "Flags",
            render: (i) => <FlagList flags={sig(i, "OPTIONS")?.flags ?? []} />,
          },
        ]}
      />
    </>
  );
}

function DcfContext({ rows }: { rows: Instrument[] }) {
  return (
    <>
      <p className="muted small">
        {tr(
          "DCF 是长期背景，不是交易信号：它只影响加仓的折减，不产生买卖方向。",
          "DCF is long-term context, not a trading signal: it only scales additions and never sets a direction.",
        )}
      </p>
      <Table<Instrument>
        testId="co-dcf"
        rows={rows}
        rowKey={(i) => i.symbol}
        cols={[
          { key: "s", zh: "代码", en: "Symbol", render: (i) => i.symbol },
          {
            key: "v",
            zh: "估值背景",
            en: "Valuation context",
            render: (i) => (
              <span className={dirClass(i.consensus.fundamental_valuation)}>
                {dirLabel(i.consensus.fundamental_valuation)}
              </span>
            ),
          },
          {
            key: "e",
            zh: "依据",
            en: "Basis",
            render: (i) => (
              <small>{sig(i, "DCF")?.explanation ?? MISSING}</small>
            ),
          },
          {
            key: "t",
            zh: "数据时间",
            en: "Data time",
            render: (i) => sig(i, "DCF")?.data_time ?? MISSING,
          },
        ]}
      />
    </>
  );
}

function Conflicts({ rows }: { rows: Instrument[] }) {
  const all = rows.flatMap((i) =>
    i.conflicts.map((c) => ({ ...c, symbol: i.symbol })),
  );
  const order: Record<string, number> = { HIGH: 0, MEDIUM: 1, LOW: 2 };
  all.sort((a, b) => (order[a.severity] ?? 9) - (order[b.severity] ?? 9));
  return (
    <Table
      testId="co-conflicts"
      rows={all}
      rowKey={(c, k) => `${c.symbol}-${c.code}-${k}`}
      empty={tr(
        "当前筛选下没有策略冲突",
        "No conflicts under the current filters",
      )}
      cols={[
        {
          key: "sv",
          zh: "严重度",
          en: "Severity",
          render: (c) => <Status s={c.severity} />,
        },
        { key: "s", zh: "代码", en: "Symbol", render: (c) => c.symbol },
        {
          key: "t",
          zh: "类型",
          en: "Type",
          render: (c) => `${conflictLabel(c.type)}（${c.code}）`,
        },
        {
          key: "st",
          zh: "涉及策略",
          en: "Strategies",
          render: (c) => c.strategies.join(", "),
        },
        {
          key: "r",
          zh: "原因",
          en: "Reason",
          render: (c) => <small>{c.reason}</small>,
        },
        {
          key: "h",
          zh: "处理",
          en: "Handling",
          render: (c) => <small>{c.handling}</small>,
        },
      ]}
    />
  );
}

function Budget({ d }: { d: CoordinationOverview }) {
  const order: Record<string, number> = {
    BREACH: 0,
    NEAR: 1,
    UNKNOWN: 2,
    WITHIN: 3,
  };
  const rows = [...d.current_risk.checks].sort(
    (a, b) => (order[a.status] ?? 9) - (order[b.status] ?? 9),
  );
  return (
    <Table
      testId="co-budget"
      rows={rows}
      rowKey={(c) => `${c.metric}-${c.object}`}
      cols={[
        {
          key: "s",
          zh: "状态",
          en: "Status",
          render: (c) => <Status s={c.status} />,
        },
        { key: "o", zh: "对象", en: "Object", render: (c) => c.object },
        { key: "m", zh: "指标", en: "Metric", render: (c) => c.metric },
        {
          key: "v",
          zh: "当前",
          en: "Current",
          num: true,
          render: (c) =>
            c.metric.includes("beta") ? fmtNum(c.value) : pct(c.value),
        },
        {
          key: "l",
          zh: "上限",
          en: "Limit",
          num: true,
          render: (c) =>
            c.metric.includes("beta") ? fmtNum(c.limit) : pct(c.limit),
        },
        {
          key: "u",
          zh: "使用率",
          en: "Utilisation",
          render: (c) => (
            <Bar
              value={c.limit ? (c.value ?? 0) / c.limit : null}
              max={1.5}
              tone={c.status === "BREACH" ? "neg" : "warn"}
              label={c.limit ? pct((c.value ?? 0) / c.limit, 0) : MISSING}
            />
          ),
        },
      ]}
    />
  );
}

function Sector({ d, rows }: { d: CoordinationOverview; rows: Instrument[] }) {
  return (
    <>
      <h3>{tr("行业风险贡献", "Sector risk contribution")}</h3>
      <ul className="pr-bars" data-testid="co-sector">
        {ranked(d.current_risk.sector_risk).map(([g, v]) => (
          <li key={g}>
            <span>{g}</span>
            <Bar value={v} tone="warn" />
          </li>
        ))}
      </ul>
      <h3>{tr("主题暴露", "Theme exposure")}</h3>
      <ul className="pr-bars">
        {ranked(d.current_risk.theme_exposure).map(([g, v]) => (
          <li key={g}>
            <span>{g}</span>
            <Bar value={v} />
          </li>
        ))}
      </ul>
      <h3>{tr("当前筛选下的成员", "Members under the current filters")}</h3>
      <p className="small">
        {rows
          .map(
            (i) =>
              `${i.symbol}（${i.sector}，${tr("风险贡献", "risk")} ${pct(d.current_risk.risk_contribution[i.symbol])}）`,
          )
          .join("；")}
      </p>
    </>
  );
}

function Sizing({
  d,
  rows,
  pick_,
}: {
  d: CoordinationOverview;
  rows: Instrument[];
  pick_: (s: string) => void;
}) {
  const order = new Map(d.sizing_order.map((s, k) => [s, k]));
  const sorted = [...rows].sort(
    (a, b) => (order.get(a.symbol) ?? 99) - (order.get(b.symbol) ?? 99),
  );
  return (
    <>
      <p className="muted small">
        {tr(
          "按 CTA 强度 × 置信度依次分配风险预算；每一行的建议权重已扣除前面各行占用的预算。",
          "Risk budget is allocated in order of CTA strength × confidence; each row's suggestion already accounts for the rows before it.",
        )}
      </p>
      <Table<Instrument>
        testId="co-sizing"
        rows={sorted}
        rowKey={(i) => i.symbol}
        onRow={(i) => pick_(i.symbol)}
        cols={[
          { key: "s", zh: "代码", en: "Symbol", render: (i) => i.symbol },
          {
            key: "a",
            zh: "模拟动作",
            en: "Simulated action",
            render: (i) => (i.sizing ? actionLabel(i.sizing.status) : MISSING),
          },
          {
            key: "m",
            zh: "CTA 目标",
            en: "CTA target",
            num: true,
            render: (i) => pct(i.sizing?.model_target_weight),
          },
          {
            key: "c",
            zh: "当前",
            en: "Current",
            num: true,
            render: (i) => pct(i.sizing?.current_weight),
          },
          {
            key: "r",
            zh: "预算允许",
            en: "Budget allows",
            num: true,
            render: (i) => pct(i.sizing?.risk_allowed_weight),
          },
          {
            key: "sw",
            zh: "建议权重",
            en: "Suggested",
            num: true,
            render: (i) => pct(i.sizing?.suggested_weight),
          },
          {
            key: "d",
            zh: "变化",
            en: "Change",
            num: true,
            render: (i) => (
              <span className={signClass(i.sizing?.suggested_change)}>
                {pct(i.sizing?.suggested_change)}
              </span>
            ),
          },
          {
            key: "b",
            zh: "约束",
            en: "Binding",
            render: (i) =>
              i.sizing?.binding_constraints.map(bindText).join("；") || MISSING,
          },
        ]}
      />
    </>
  );
}

function Adjust({
  d,
  pick_,
  onWhatIf,
}: {
  d: CoordinationOverview;
  pick_: (s: string) => void;
  onWhatIf: (e: Edit[]) => void;
}) {
  return (
    <>
      <h3>{tr("组合方案对比（模拟）", "Plans compared (simulated)")}</h3>
      <Table<Plan>
        testId="co-plans"
        rows={d.plans}
        rowKey={(p) => p.name}
        cols={[
          {
            key: "n",
            zh: "方案",
            en: "Plan",
            render: (p) => (
              <>
                {p.name}
                {p.recommended && <b className="pos"> ★</b>}
              </>
            ),
          },
          {
            key: "d",
            zh: "说明",
            en: "Description",
            render: (p) => <small>{p.description}</small>,
          },
          {
            key: "v",
            zh: "波动率 前→后",
            en: "Vol before → after",
            num: true,
            render: (p) =>
              `${pct(p.before["volatility"] as number)} → ${pct(p.after["volatility"] as number)}`,
          },
          {
            key: "b",
            zh: "调整后仍超限",
            en: "Breaches after",
            num: true,
            render: (p) => String(p.breaches_after.length),
          },
          {
            key: "w",
            zh: "试算",
            en: "Try",
            render: (p) =>
              Object.keys(p.weight_changes).length ? (
                <button
                  type="button"
                  className="link-btn"
                  onClick={() =>
                    onWhatIf(
                      Object.entries(p.weight_changes).map(([s, w]) => ({
                        op: "add_weight",
                        symbol: s,
                        weight: Number(w.toFixed(4)),
                      })),
                    )
                  }
                >
                  {tr("假设模拟", "What-if")}
                </button>
              ) : (
                MISSING
              ),
          },
        ]}
      />
      <h3>{tr("逐项建议（每条可追溯）", "Suggestions (each traceable)")}</h3>
      <Table<Suggestion>
        testId="co-suggestions"
        rows={d.suggestions}
        rowKey={(s) => s.symbol}
        onRow={(s) => pick_(s.symbol)}
        cols={[
          { key: "s", zh: "代码", en: "Symbol", render: (s) => s.symbol },
          {
            key: "a",
            zh: "模拟动作",
            en: "Simulated action",
            render: (s) => actionLabel(s.action),
          },
          {
            key: "c",
            zh: "变化",
            en: "Change",
            num: true,
            render: (s) => (
              <span className={signClass(s.suggested_change)}>
                {pct(s.suggested_change)}
              </span>
            ),
          },
          {
            key: "w",
            zh: "依据",
            en: "Why",
            render: (s) => <small>{s.why.join("；")}</small>,
          },
          {
            key: "k",
            zh: "冲突",
            en: "Conflicts",
            render: (s) => s.conflicts.map(conflictLabel).join(", ") || MISSING,
          },
          { key: "t", zh: "追溯", en: "Trace", render: (s) => <Trace s={s} /> },
        ]}
      />
      <h3>{tr("超限项的降风险方案", "De-risking for breached limits")}</h3>
      <ul className="small" data-testid="co-adjustments">
        {d.risk_adjustments.map((a, k) => (
          <li key={k}>
            {a.object} · {a.metric}: {pct(a.current)} / {pct(a.allowed)} →{" "}
            {(a.proposals ?? []).map((p) => p.action).join("；")}
          </li>
        ))}
      </ul>
      <h3>{tr("分散化候选", "Diversifiers")}</h3>
      <Table
        rows={d.diversifiers}
        rowKey={(x) => x.symbol}
        cols={[
          { key: "s", zh: "代码", en: "Symbol", render: (x) => x.symbol },
          { key: "sec", zh: "行业", en: "Sector", render: (x) => x.sector },
          {
            key: "v",
            zh: "每加 1% 波动变化",
            en: "Vol change per +1%",
            num: true,
            render: (x) => pct(x.volatility_change_per_1pct, 3),
          },
          {
            key: "c",
            zh: "与组合相关性",
            en: "Corr. to book",
            num: true,
            render: (x) => fmtNum(x.corr_to_book),
          },
        ]}
      />
    </>
  );
}

function Fresh({ d, rows }: { d: CoordinationOverview; rows: Instrument[] }) {
  const all = rows.flatMap((i) =>
    i.consensus.signal_freshness.map((f) => ({ ...f, symbol: i.symbol })),
  );
  return (
    <>
      <Table
        testId="co-fresh"
        rows={all}
        rowKey={(f) => f.signal}
        cols={[
          { key: "s", zh: "信号", en: "Signal", render: (f) => f.signal },
          {
            key: "v",
            zh: "有效性",
            en: "Validity",
            render: (f) => <Status s={f.validity} />,
          },
          {
            key: "t",
            zh: "数据时间",
            en: "Data time",
            render: (f) => f.data_time ?? MISSING,
          },
          {
            key: "f",
            zh: "标记",
            en: "Flags",
            render: (f) => <FlagList flags={f.flags} />,
          },
        ]}
      />
      {Object.keys(d.fetch_errors).length > 0 && (
        <ul className="small neg">
          {Object.entries(d.fetch_errors).map(([k, v]) => (
            <li key={k}>
              {k}: {v}
            </li>
          ))}
        </ul>
      )}
      <p className="muted small" data-testid="co-versions">
        {tr("配置版本", "Config versions")}:{" "}
        {Object.entries(d.config)
          .map(([k, v]) => `${k}=${v}`)
          .join(" · ")}{" "}
        · {tr("计算时间", "computed")} {d.computed_at} ·{" "}
        {tr("数据截至", "data as of")} {d.data_as_of ?? MISSING}
      </p>
    </>
  );
}

const WOPS: [string, string, string][] = [
  ["add_weight", "增加权重", "Add weight"],
  ["set_weight", "设定权重", "Set weight"],
  ["scale_group", "按行业/主题缩放", "Scale a sector / theme"],
  ["replace_same_risk", "同风险替换", "Replace at equal risk"],
];

function WhatIf({ pid, preset }: { pid: string; preset: Edit[] }) {
  const [edits, setEdits] = useState<Edit[]>(preset);
  const [op, setOp] = useState("scale_group");
  const [a, setA] = useState("Semiconductors");
  const [b, setB] = useState("0.8");
  const [res, run] = useMutation((e: Edit[]) => coordinationApi.whatif(pid, e));
  useEffect(() => setEdits(preset), [preset]);
  const add = (e: FormEvent) => {
    e.preventDefault();
    const n = Number(b);
    let ed: Edit | null = null;
    if (op === "scale_group" && Number.isFinite(n))
      ed = { op, dimension: "sector", group: a.trim(), factor: n };
    else if (op === "replace_same_risk")
      ed = {
        op,
        symbol: a.trim().toUpperCase(),
        replacement: b.trim().toUpperCase(),
      };
    else if (Number.isFinite(n))
      ed = { op, symbol: a.trim().toUpperCase(), weight: n };
    if (ed) setEdits((x) => [...x, ed]);
  };
  const hint =
    op === "scale_group"
      ? [
          tr("行业", "Sector"),
          tr("倍数（0.8 = 缩到 80%）", "Factor (0.8 = to 80%)"),
        ]
      : op === "replace_same_risk"
        ? [tr("卖出代码", "Replace"), tr("换成", "With")]
        : [tr("代码", "Symbol"), tr("权重（小数）", "Weight (fraction)")];
  return (
    <>
      <form className="otm-form-row" onSubmit={add}>
        <label>
          {tr("操作", "Edit")}
          <select
            data-testid="co-whatif-op"
            value={op}
            onChange={(e) => setOp(e.target.value)}
          >
            {WOPS.map(([k, zh, en]) => (
              <option key={k} value={k}>
                {pick(zh, en)}
              </option>
            ))}
          </select>
        </label>
        <label>
          {hint[0]}
          <input
            data-testid="co-whatif-a"
            value={a}
            onChange={(e) => setA(e.target.value)}
          />
        </label>
        <label>
          {hint[1]}
          <input
            data-testid="co-whatif-b"
            value={b}
            onChange={(e) => setB(e.target.value)}
          />
        </label>
        <button type="submit" data-testid="co-whatif-add">
          {tr("加入", "Add")}
        </button>
      </form>
      {edits.length > 0 && (
        <ul className="small" data-testid="co-whatif-edits">
          {edits.map((e, k) => (
            <li key={k}>{fmtText(e)}</li>
          ))}
        </ul>
      )}
      <div className="otm-form-row">
        <button
          type="button"
          data-testid="co-whatif-run"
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
            !d.comparison ? (
              <Collecting data={d} />
            ) : (
              <>
                {d.strategy_alignment && (
                  <div className="otm-summary" data-testid="co-alignment">
                    <Kv
                      k={tr("CTA 一致度 前→后", "CTA alignment before → after")}
                      v={`${pct(d.strategy_alignment.before["cta_alignment"] as number)} → ${pct(d.strategy_alignment.after["cta_alignment"] as number)}`}
                    />
                    <Kv
                      k={tr(
                        "多周期一致度 前→后",
                        "MTF alignment before → after",
                      )}
                      v={`${pct(d.strategy_alignment.before["mtf_alignment"] as number)} → ${pct(d.strategy_alignment.after["mtf_alignment"] as number)}`}
                    />
                  </div>
                )}
                {d.translations && d.translations.length > 0 && (
                  <ul className="small">
                    {d.translations.map((t, k) => (
                      <li key={k}>{fmtText(t)}</li>
                    ))}
                  </ul>
                )}
                {d.options_exposure && (
                  <p className="small">
                    {tr("期权美元 Delta", "Options $ delta")}:{" "}
                    {Object.entries(d.options_exposure["after"] ?? {})
                      .map(
                        ([s, v]) =>
                          `${s} ${money((v as unknown as Record<string, number>)["total_dollar_delta"])}`,
                      )
                      .join("；") || MISSING}
                  </p>
                )}
                <Comparison d={d} />
              </>
            )
          }
        </ResourceView>
      )}
    </>
  );
}

// ---- page -----------------------------------------------------------------------------------
export function StrategyCoordinationPage({ param }: { param?: string | null }) {
  const [initPid, initSym] = (param ?? "").split("/");
  const [tab, setTab] = useState<Tab>("overview");
  const [pid, setPid] = useState(initPid || "model-ai-tech");
  const [draft, setDraft] = useState({
    symbols: "",
    detail: initSym ?? "",
    regime: "",
  });
  const [query, setQuery] = useState(draft);
  const [f, setF] = useState<Filters>({
    ...NO_FILTER,
    instrument: initSym ?? "",
  });
  const [picked, setPicked] = useState<string | null>(initSym || null);
  const [preset, setPreset] = useState<Edit[]>([]);
  const [list] = useResource(
    (signal) => portfolioRiskApi.portfolios({ signal }),
    [],
  );
  const [res, reload] = useResource(
    (signal) => coordinationApi.overview(pid, query, { signal }),
    [pid, query],
  );
  usePollRetry(res, reload, "COORDINATION_COLLECTING");
  const data = res.kind === "ok" ? res.envelope.data : null;
  const rows = useMemo(
    () => (data?.instruments ? applyFilters(data.instruments, f) : []),
    [data, f],
  );
  const sectors = [
    ...new Set((data?.instruments ?? []).map((i) => i.sector)),
  ].sort();
  const themes = [
    ...new Set((data?.instruments ?? []).flatMap((i) => i.themes)),
  ].sort();
  const portfolios =
    list.kind === "ok" ? (list.envelope.data?.portfolios ?? []) : [];
  const pick_ = (s: string) => setPicked(s);
  const toWhatIf = (e: Edit[]) => {
    setPreset(e);
    setTab("whatif");
  };
  const setFilter = <K extends keyof Filters>(k: K, v: Filters[K]) =>
    setF((x) => ({ ...x, [k]: v }));
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setQuery({
      ...draft,
      symbols: draft.symbols.trim().toUpperCase(),
      detail: draft.detail.trim().toUpperCase(),
    });
  };
  const focus =
    picked && data
      ? data.instruments?.find((i) => i.symbol === picked)
      : undefined;

  return (
    <div className="page cta-page pr-page">
      <h1>{tr("策略协同", "Strategy coordination")}</h1>
      <p className="notice notice-warn" data-testid="co-disclaimer">
        {tr(
          "策略协同引擎（coordination-v1）：把 CTA、多周期、期权动量和 DCF 估值与组合风险预算放在一起看。建议仓位由服务器按固定规则和风险预算计算，只是模拟，不会改变你的组合。仅供研究，不构成投资建议，平台不会下单。",
          "Strategy coordination (coordination-v1): CTA, multi-timeframe, options momentum and DCF valuation viewed against the portfolio risk budget. Suggested weights are computed by the server from fixed rules and budgets; they are simulations and never change your portfolio. Research only, not investment advice; the platform never places orders.",
        )}
      </p>
      <form
        className="otm-form"
        onSubmit={submit}
        aria-label={tr("查询", "Query")}
      >
        <div className="otm-form-row">
          <label>
            {tr("组合", "Portfolio")}
            <select
              data-testid="co-portfolio"
              value={pid}
              onChange={(e) => setPid(e.target.value)}
            >
              {!portfolios.some((p) => p.id === pid) && (
                <option value={pid}>{pid}</option>
              )}
              {portfolios.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name || p.id}
                </option>
              ))}
            </select>
          </label>
          <label>
            {tr(
              "额外代码（留空 = 持仓 + CTA 观察池）",
              "Extra symbols (blank = holdings + CTA pool)",
            )}
            <input
              data-testid="co-symbols"
              value={draft.symbols}
              placeholder="MU,NVDA"
              onChange={(e) =>
                setDraft((d) => ({ ...d, symbols: e.target.value }))
              }
            />
          </label>
          <label>
            {tr("拉取期权/估值的代码", "Options / valuation for")}
            <input
              data-testid="co-detail-symbols"
              value={draft.detail}
              placeholder="MU,NVDA"
              onChange={(e) =>
                setDraft((d) => ({ ...d, detail: e.target.value }))
              }
            />
          </label>
          <label>
            {tr("模拟市场状态", "Simulate regime")}
            <select
              data-testid="co-regime"
              value={draft.regime}
              onChange={(e) =>
                setDraft((d) => ({ ...d, regime: e.target.value }))
              }
            >
              <option value="">{tr("按实际", "Actual")}</option>
              {REGIMES.map((r) => (
                <option key={r} value={r}>
                  {r}
                </option>
              ))}
            </select>
          </label>
          <button type="submit" data-testid="co-apply">
            {tr("应用", "Apply")}
          </button>
        </div>
        <div className="otm-form-row" aria-label={tr("筛选", "Filters")}>
          <label>
            {tr("标的", "Instrument")}
            <input
              data-testid="co-f-instrument"
              value={f.instrument}
              onChange={(e) => setFilter("instrument", e.target.value)}
            />
          </label>
          <label>
            {tr("行业", "Sector")}
            <select
              data-testid="co-f-sector"
              value={f.sector}
              onChange={(e) => setFilter("sector", e.target.value)}
            >
              <option value="">{tr("全部", "All")}</option>
              {sectors.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          </label>
          <label>
            {tr("主题", "Theme")}
            <select
              data-testid="co-f-theme"
              value={f.theme}
              onChange={(e) => setFilter("theme", e.target.value)}
            >
              <option value="">{tr("全部", "All")}</option>
              {themes.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          </label>
          {(
            [
              ["strategy", STRATEGIES, "co-f-strategy"],
              ["horizon", HORIZONS, "co-f-horizon"],
              ["level", LEVELS, "co-f-level"],
            ] as const
          ).map(([k, opts, id]) => (
            <label key={k}>
              {k === "strategy"
                ? tr("策略", "Strategy")
                : k === "horizon"
                  ? tr("周期", "Horizon")
                  : tr("风险等级", "Risk level")}
              <select
                data-testid={id}
                value={f[k]}
                onChange={(e) => setFilter(k, e.target.value)}
              >
                {opts.map(([v, zh, en]) => (
                  <option key={v} value={v}>
                    {pick(zh, en)}
                  </option>
                ))}
              </select>
            </label>
          ))}
          <button
            type="button"
            className="link-btn"
            onClick={() => setF(NO_FILTER)}
          >
            {tr("清除筛选", "Clear filters")}
          </button>
        </div>
      </form>
      <Tabs
        tabs={TABS}
        tab={tab}
        setTab={setTab}
        prefix="co"
        label={tr("协同视图", "Coordination views")}
      />
      {tab === "whatif" ? (
        <WhatIf pid={pid} preset={preset} />
      ) : (
        <ResourceView
          resource={res}
          onRetry={reload}
          what={tr("策略协同", "coordination")}
        >
          {(d) =>
            !d.instruments ? (
              <Collecting data={d} />
            ) : (
              <>
                {tab === "overview" && (
                  <Overview d={d} rows={rows} pick_={pick_} />
                )}
                {tab === "cta" && <CtaMatrix rows={rows} pick_={pick_} />}
                {tab === "mtf" && <MtfMatrix rows={rows} pick_={pick_} />}
                {tab === "options" && <OptionsConf rows={rows} d={d} />}
                {tab === "dcf" && <DcfContext rows={rows} />}
                {tab === "conflicts" && <Conflicts rows={rows} />}
                {tab === "budget" && <Budget d={d} />}
                {tab === "sector" && <Sector d={d} rows={rows} />}
                {tab === "sizing" && <Sizing d={d} rows={rows} pick_={pick_} />}
                {tab === "adjust" && (
                  <Adjust d={d} pick_={pick_} onWhatIf={toWhatIf} />
                )}
                {tab === "fresh" && <Fresh d={d} rows={rows} />}
                {focus && <Detail i={focus} data={d} onWhatIf={toWhatIf} />}
              </>
            )
          }
        </ResourceView>
      )}
    </div>
  );
}
