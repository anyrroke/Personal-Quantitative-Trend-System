// CTA-1 trend following (cta-v1, 2026-12-22). Every number comes from the server's deterministic
// engine (pqp.strategies.cta); this page only sends filters and renders. Missing values show as
// "—". Signals and positions are research / simulation only: the platform never places orders.
import {
  useEffect,
  useMemo,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import {
  CTA_COLLECTING,
  CTA_SORTS,
  CTA_TIMEFRAMES,
  ctaApi,
  type BtSummary,
  type CtaBacktest,
  type CtaOverview,
  type CtaRow,
  type CtaSignal,
  type CtaSort,
  type OverviewQuery,
} from "../api/cta";
import { Panel } from "../components/Common";
import { FlagList } from "../components/FlagList";
import { ResourceView } from "../components/States";
import { fmtInt, fmtNum, fmtRatio, signClass } from "../format";
import { pick, tr } from "../i18n";
import { useResource } from "../state/useResource";

const TABS = [
  ["overview", "总览", "Overview"],
  ["regime", "市场状态", "Regime"],
  ["ranking", "趋势强度排行", "Trend strength ranking"],
  ["signals", "信号扫描", "Signal scanner"],
  ["breakouts", "突破扫描", "Breakout scanner"],
  ["momentum", "动量排行", "Momentum ranking"],
  ["volatility", "波动率监控", "Volatility monitor"],
  ["sizing", "仓位计算", "Position sizing"],
  ["portfolio", "组合风险", "Portfolio risk"],
  ["backtest", "回测", "Backtest"],
  ["compare", "策略对比", "Strategy comparison"],
  ["explain", "信号解释", "Signal explanation"],
] as const;
type Tab = (typeof TABS)[number][0];

const MODES = [
  "ensemble",
  "momentum",
  "moving_average",
  "breakout",
  "vol_trend",
  "buy_hold",
  "sma_cross",
] as const;
const MODE_COLORS: Record<string, string> = {
  ensemble: "#2563eb",
  momentum: "#16a34a",
  moving_average: "#9333ea",
  breakout: "#ea580c",
  vol_trend: "#0891b2",
  buy_hold: "#6b7280",
  sma_cross: "#ca8a04",
};

export function modeLabel(m: string): string {
  const t: Record<string, [string, string]> = {
    ensemble: ["CTA 综合", "CTA ensemble"],
    momentum: ["仅动量", "Momentum only"],
    moving_average: ["仅均线", "Moving averages only"],
    breakout: ["仅突破", "Breakout only"],
    vol_trend: ["仅波动调整趋势", "Vol-adjusted trend only"],
    multi_timeframe: ["多周期", "Multi-timeframe"],
    buy_hold: ["买入持有", "Buy & hold"],
    sma_cross: [
      "现有技术趋势规则（SMA50>SMA200）",
      "Existing trend rule (SMA50>SMA200)",
    ],
  };
  const p = t[m];
  return p ? pick(p[0], p[1]) : m;
}

export function dirLabel(d: string | null | undefined): string {
  if (d === "LONG") return tr("偏多", "Long");
  if (d === "SHORT") return tr("偏空", "Short");
  if (d === "NEUTRAL") return tr("中性", "Neutral");
  return "—";
}

export function regimeLabel(r: string | null | undefined): string {
  const t: Record<string, [string, string]> = {
    TRENDING: ["趋势", "Trending"],
    RANGING: ["震荡", "Ranging"],
    HIGH_VOLATILITY: ["高波动", "High volatility"],
    TRANSITION: ["过渡", "Transition"],
  };
  const p = r ? t[r] : undefined;
  return p ? pick(p[0], p[1]) : "—";
}

function levelLabel(l: string | null | undefined): string {
  const t: Record<string, [string, string]> = {
    STRONG: ["强", "Strong"],
    MODERATE: ["中", "Moderate"],
    WEAK: ["弱", "Weak"],
    HIGH: ["高", "High"],
    MEDIUM: ["中", "Medium"],
    LOW: ["低", "Low"],
  };
  const p = l ? t[l] : undefined;
  return p ? pick(p[0], p[1]) : "—";
}

function actionLabel(a: string): string {
  const t: Record<string, [string, string]> = {
    ENTER_LONG: ["参考：偏多入场", "Reference: enter long"],
    ENTER_SHORT: ["参考：偏空入场", "Reference: enter short"],
    EXIT: ["参考：离场", "Reference: exit"],
    REVERSE: ["参考：反向", "Reference: reverse"],
    HOLD: ["维持", "Hold"],
    NO_ACTION: ["无动作", "No action"],
  };
  const p = t[a];
  return p ? pick(p[0], p[1]) : a;
}

function bindingLabel(b: string): string {
  const t: Record<string, [string, string]> = {
    RISK_BUDGET: ["风险预算", "Risk budget"],
    VOL_TARGET: ["波动率目标", "Volatility target"],
    MAX_SINGLE_WEIGHT: ["单票上限", "Single-name cap"],
    LIQUIDITY_ADV: ["流动性上限", "Liquidity (ADV) cap"],
    BELOW_DIRECTION_THRESHOLD: [
      "信号未过阈值",
      "Below the direction threshold",
    ],
    SHORT_NOT_ALLOWED: ["不允许做空", "Short not allowed"],
    NO_DATA: ["缺数据", "No data"],
  };
  const p = t[b];
  return p ? pick(p[0], p[1]) : b;
}

function eventLabel(e: string): string {
  const t: Record<string, [string, string]> = {
    BREAKOUT_UP: ["向上突破", "Breakout up"],
    BREAKOUT_DOWN: ["向下突破", "Breakout down"],
    EXIT_LONG: ["多头离场", "Long exit"],
    EXIT_SHORT: ["空头离场", "Short exit"],
  };
  const p = t[e];
  return p ? pick(p[0], p[1]) : e;
}

const sc = (v: number | null | undefined) =>
  fmtNum(typeof v === "number" && Math.abs(v) < 0.005 ? 0 : v, 2);
const pct = (v: number | null | undefined, d = 1) => fmtRatio(v, d);

function Table({
  head,
  children,
  testid,
}: {
  head: string[];
  children: ReactNode;
  testid?: string;
}) {
  return (
    <div className="table-wrap">
      <table data-testid={testid}>
        <thead>
          <tr>
            {head.map((h) => (
              <th key={h}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}

function ScoreBar({ score }: { score: number | null }) {
  if (score === null || !Number.isFinite(score)) return <span>—</span>;
  const w = Math.max(0, Math.min(100, score));
  const color =
    score >= 60
      ? "var(--good)"
      : score <= 40
        ? "var(--bad)"
        : "var(--muted, #6b7280)";
  return (
    <span className="cta-score" title={fmtNum(score, 1)}>
      <span
        className="cta-score-bar"
        style={{ width: `${w}%`, background: color }}
      />
      <span className="cta-score-num">{fmtNum(score, 1)}</span>
    </span>
  );
}

// ---- section renderers --------------------------------------------------------------------
function Overview({
  d,
  onPick,
}: {
  d: CtaOverview;
  onPick: (s: string) => void;
}) {
  const top = [...d.rows].slice(0, 5);
  const bottom = [...d.rows].reverse().slice(0, 5);
  return (
    <div className="cta-grid">
      <Panel title={tr("方向分布", "Direction counts")}>
        <dl className="otm-summary">
          {(["LONG", "NEUTRAL", "SHORT"] as const).map((k) => (
            <div key={k} style={{ display: "contents" }}>
              <dt>{dirLabel(k)}</dt>
              <dd>{fmtInt(d.direction_counts[k] ?? 0)}</dd>
            </div>
          ))}
        </dl>
      </Panel>
      <Panel title={tr("状态分布", "Regime counts")}>
        <dl className="otm-summary">
          {["TRENDING", "TRANSITION", "RANGING", "HIGH_VOLATILITY"].map((k) => (
            <div key={k} style={{ display: "contents" }}>
              <dt>{regimeLabel(k)}</dt>
              <dd>{fmtInt(d.regime_counts[k] ?? 0)}</dd>
            </div>
          ))}
        </dl>
      </Panel>
      <Panel title={tr("参数版本", "Parameter set")}>
        <dl className="otm-summary">
          <dt>{tr("版本", "Version")}</dt>
          <dd>{d.version}</dd>
          <dt>{tr("参数哈希", "Params hash")}</dt>
          <dd>
            <code>{d.params_hash}</code>
          </dd>
          <dt>{tr("股票数", "Symbols")}</dt>
          <dd>{fmtInt(d.rows.length)}</dd>
        </dl>
      </Panel>
      <Panel title={tr("趋势最强", "Strongest trends")}>
        <MiniList rows={top} onPick={onPick} />
      </Panel>
      <Panel title={tr("趋势最弱", "Weakest trends")}>
        <MiniList rows={bottom} onPick={onPick} />
      </Panel>
      <Panel title={tr("大盘指数", "Indexes")}>
        <MiniList rows={d.indexes} onPick={onPick} />
      </Panel>
    </div>
  );
}

function MiniList({
  rows,
  onPick,
}: {
  rows: CtaRow[];
  onPick: (s: string) => void;
}) {
  if (rows.length === 0) return <p className="muted">—</p>;
  return (
    <ul className="cta-mini">
      {rows.map((r) => (
        <li key={r.symbol}>
          <button
            type="button"
            className="link-btn"
            onClick={() => onPick(r.symbol)}
          >
            {r.symbol}
          </button>
          <ScoreBar score={r.trend_score} />
          <span>{dirLabel(r.direction)}</span>
        </li>
      ))}
    </ul>
  );
}

function RegimeSection({
  rows,
  onPick,
}: {
  rows: CtaRow[];
  onPick: (s: string) => void;
}) {
  return (
    <Table
      testid="cta-regime"
      head={[
        tr("股票", "Symbol"),
        tr("状态", "Regime"),
        tr("长线", "Long-term"),
        tr("短线", "Short-term"),
        tr("波动分位", "Vol percentile"),
        tr("突破强度", "Breakout strength"),
      ]}
    >
      {rows.map((r) => (
        <tr
          key={r.symbol}
          className="clickable"
          onClick={() => onPick(r.symbol)}
        >
          <td>{r.symbol}</td>
          <td>{regimeLabel(r.regime)}</td>
          <td className={signClass(r.long_term)}>{sc(r.long_term)}</td>
          <td className={signClass(r.short_term)}>{sc(r.short_term)}</td>
          <td>{pct(r.vol_percentile, 0)}</td>
          <td className={signClass(r.breakout_strength)}>
            {sc(r.breakout_strength)}
          </td>
        </tr>
      ))}
    </Table>
  );
}

function Ranking({
  rows,
  onPick,
  tf,
}: {
  rows: CtaRow[];
  onPick: (s: string) => void;
  tf?: string;
}) {
  return (
    <Table
      testid="cta-ranking"
      head={[
        "#",
        tr("股票", "Symbol"),
        tr("板块", "Sector"),
        tr("趋势分 0–100", "Trend score 0–100"),
        tr("方向", "Direction"),
        tr("强度", "Strength"),
        tr("置信度", "Confidence"),
        tr("状态", "Regime"),
        ...(tf ? [tr(`${tf} 周期分`, `${tf} score`)] : []),
        tr("收盘", "Close"),
      ]}
    >
      {rows.map((r, i) => (
        <tr
          key={r.symbol}
          className="clickable"
          onClick={() => onPick(r.symbol)}
        >
          <td>{i + 1}</td>
          <td>{r.symbol}</td>
          <td>{r.sector}</td>
          <td>
            <ScoreBar score={r.trend_score} />
          </td>
          <td
            className={
              r.direction === "LONG"
                ? "pos"
                : r.direction === "SHORT"
                  ? "neg"
                  : ""
            }
          >
            {dirLabel(r.direction)}
          </td>
          <td>{levelLabel(r.strength_label)}</td>
          <td>
            {levelLabel(r.confidence_label)} ({fmtNum(r.confidence, 2)})
          </td>
          <td>{regimeLabel(r.regime)}</td>
          {tf ? (
            <td className={signClass(r.selected_timeframe_score)}>
              {sc(r.selected_timeframe_score)}
            </td>
          ) : null}
          <td>{fmtNum(r.close, 2)}</td>
        </tr>
      ))}
    </Table>
  );
}

function Signals({
  rows,
  onPick,
}: {
  rows: CtaRow[];
  onPick: (s: string) => void;
}) {
  return (
    <Table
      testid="cta-signals"
      head={[
        tr("股票", "Symbol"),
        tr("动作（参考）", "Action (reference)"),
        tr("方向", "Direction"),
        tr("入场参考", "Entry ref."),
        tr("止损参考", "Stop ref."),
        tr("离场参考", "Exit ref."),
        ...CTA_TIMEFRAMES,
      ]}
    >
      {rows.map((r) => (
        <tr
          key={r.symbol}
          className="clickable"
          onClick={() => onPick(r.symbol)}
        >
          <td>{r.symbol}</td>
          <td>{actionLabel(r.action.action)}</td>
          <td>{dirLabel(r.direction)}</td>
          {r.direction === "NEUTRAL" ? (
            <td colSpan={3} className="muted">
              {tr("观望；突破触发位", "Neutral; breakout triggers")} ↑
              {fmtNum(r.references.entry_trigger_long ?? null)} / ↓
              {fmtNum(r.references.entry_trigger_short ?? null)}
            </td>
          ) : (
            <>
              <td>{fmtNum(r.references.entry ?? null)}</td>
              <td>{fmtNum(r.references.stop ?? null)}</td>
              <td>{fmtNum(r.references.exit ?? null)}</td>
            </>
          )}
          {CTA_TIMEFRAMES.map((t) => (
            <td key={t} className={signClass(r.timeframes[t])}>
              {sc(r.timeframes[t])}
            </td>
          ))}
        </tr>
      ))}
    </Table>
  );
}

function Breakouts({
  d,
  rows,
  onPick,
}: {
  d: CtaOverview;
  rows: CtaRow[];
  onPick: (s: string) => void;
}) {
  const shown = new Set(rows.map((r) => r.symbol));
  const ev = d.breakouts.filter((b) => shown.has(b.symbol));
  return (
    <>
      <h3>
        {tr(
          "近 5 个交易日的突破事件",
          "Breakout events in the last 5 sessions",
        )}
      </h3>
      {ev.length === 0 ? (
        <p className="muted" data-testid="cta-no-breakouts">
          {tr(
            "近 5 个交易日没有突破事件。",
            "No breakout events in the last 5 sessions.",
          )}
        </p>
      ) : (
        <Table
          head={[
            tr("股票", "Symbol"),
            tr("系统", "System"),
            tr("事件", "Event"),
            tr("几天前", "Sessions ago"),
          ]}
        >
          {ev.map((b) => (
            <tr
              key={`${b.symbol}-${b.system}`}
              className="clickable"
              onClick={() => onPick(b.symbol)}
            >
              <td>{b.symbol}</td>
              <td>
                {b.system === "fast"
                  ? tr("20 日", "20-day")
                  : tr("55 日", "55-day")}
              </td>
              <td>{eventLabel(b.event)}</td>
              <td>{fmtInt(b.bars_ago)}</td>
            </tr>
          ))}
        </Table>
      )}
      <h3>{tr("唐奇安通道位置", "Donchian channel position")}</h3>
      <Table
        head={[
          tr("股票", "Symbol"),
          tr("突破分", "Breakout score"),
          tr("55 日通道位置", "55-day channel position"),
        ]}
      >
        {[...rows]
          .sort(
            (a, b) => (b.breakout_strength ?? -9) - (a.breakout_strength ?? -9),
          )
          .map((r) => (
            <tr
              key={r.symbol}
              className="clickable"
              onClick={() => onPick(r.symbol)}
            >
              <td>{r.symbol}</td>
              <td className={signClass(r.breakout)}>{sc(r.breakout)}</td>
              <td className={signClass(r.breakout_strength)}>
                {sc(r.breakout_strength)}
              </td>
            </tr>
          ))}
      </Table>
    </>
  );
}

function Momentum({
  d,
  rows,
  onPick,
}: {
  d: CtaOverview;
  rows: CtaRow[];
  onPick: (s: string) => void;
}) {
  const shown = new Set(rows.map((r) => r.symbol));
  return (
    <Table
      testid="cta-momentum"
      head={[
        tr("股票", "Symbol"),
        tr("动量综合", "Momentum"),
        "20d",
        "60d",
        "120d",
        "250d",
      ]}
    >
      {d.momentum_ranking
        .filter((m) => shown.has(m.symbol))
        .map((m) => (
          <tr
            key={m.symbol}
            className="clickable"
            onClick={() => onPick(m.symbol)}
          >
            <td>{m.symbol}</td>
            <td className={signClass(m.momentum)}>{sc(m.momentum)}</td>
            {["20", "60", "120", "250"].map((k) => (
              <td key={k} className={signClass(m.lookbacks[k])}>
                {sc(m.lookbacks[k])}
              </td>
            ))}
          </tr>
        ))}
    </Table>
  );
}

function Volatility({
  rows,
  onPick,
}: {
  rows: CtaRow[];
  onPick: (s: string) => void;
}) {
  return (
    <Table
      testid="cta-vol"
      head={[
        tr("股票", "Symbol"),
        tr("ATR/价格", "ATR / price"),
        tr("20 日历史波动", "HV 20d"),
        tr("60 日历史波动", "HV 60d"),
        "EWMA",
        tr("定仓用波动（含下限）", "Sizing vol (floored)"),
        tr("波动分位", "Vol percentile"),
      ]}
    >
      {[...rows]
        .sort((a, b) => (b.sizing_vol ?? 0) - (a.sizing_vol ?? 0))
        .map((r) => (
          <tr
            key={r.symbol}
            className="clickable"
            onClick={() => onPick(r.symbol)}
          >
            <td>{r.symbol}</td>
            <td>{pct(r.atr_pct, 2)}</td>
            <td>{pct(r.hv20)}</td>
            <td>{pct(r.hv60)}</td>
            <td>{pct(r.ewma_vol)}</td>
            <td>{pct(r.sizing_vol)}</td>
            <td>{pct(r.vol_percentile, 0)}</td>
          </tr>
        ))}
    </Table>
  );
}

function Sizing({
  rows,
  equity,
  onPick,
}: {
  rows: CtaRow[];
  equity: number;
  onPick: (s: string) => void;
}) {
  return (
    <>
      <p className="muted">
        {tr(
          `按模拟资金 ${fmtInt(equity)} 计算：每个仓位最多承担 0.5% 资金的止损风险（3 倍 ATR 止损），同时受波动率目标、单票 20% 上限和成交额 1% 上限约束，取最小值。低波动时用 15% 的波动下限，不会无限放大仓位。`,
          `Simulated equity ${fmtInt(equity)}: each position risks at most 0.5% of equity to a 3-ATR stop, and is also capped by the volatility target, a 20% single-name cap and 1% of daily dollar volume; the smallest wins. Low volatility is floored at 15%, so size never grows without limit.`,
        )}
      </p>
      <Table
        testid="cta-sizing"
        head={[
          tr("股票", "Symbol"),
          tr("方向", "Direction"),
          tr("权重", "Weight"),
          tr("股数", "Shares"),
          tr("金额", "Notional"),
          tr("止损风险", "Risk to stop"),
          tr("约束来源", "Binding limit"),
        ]}
      >
        {rows.map((r) => (
          <tr
            key={r.symbol}
            className="clickable"
            onClick={() => onPick(r.symbol)}
          >
            <td>{r.symbol}</td>
            <td>{dirLabel(r.direction)}</td>
            <td className={signClass(r.position.weight)}>
              {pct(r.position.weight, 2)}
            </td>
            <td>{fmtInt(r.position.shares)}</td>
            <td>{fmtInt(r.position.notional)}</td>
            <td>{fmtInt(r.position.risk_to_stop)}</td>
            <td>{bindingLabel(r.position.binding)}</td>
          </tr>
        ))}
      </Table>
    </>
  );
}

function PortfolioSection({
  symbols,
  equity,
}: {
  symbols: string;
  equity: number;
}) {
  const [res, reload] = useResource(
    (signal) => ctaApi.portfolio(symbols, equity, { signal }),
    [symbols, equity],
  );
  usePoll(res, reload);
  return (
    <ResourceView
      resource={res}
      what={tr("组合风险", "portfolio risk")}
      onRetry={reload}
    >
      {(p) => {
        const r = p.risk;
        const syms = Object.keys(r.correlation ?? {});
        return (
          <div data-testid="cta-portfolio">
            <p className="notice">
              {tr(
                "以下全部是模拟仓位的风险测算，不对应任何真实账户，也不会下单。",
                "All figures are for simulated positions only; no real account, no orders.",
              )}
            </p>
            <div className="cta-grid">
              <Panel title={tr("敞口", "Exposure")}>
                <dl className="otm-summary">
                  <dt>{tr("总敞口", "Gross")}</dt>
                  <dd>{pct(r.gross)}</dd>
                  <dt>{tr("净敞口", "Net")}</dt>
                  <dd>{pct(r.net)}</dd>
                  <dt>{tr("多头", "Long")}</dt>
                  <dd>{pct(r.long)}</dd>
                  <dt>{tr("空头", "Short")}</dt>
                  <dd>{pct(r.short)}</dd>
                  <dt>{tr("最大单票", "Largest weight")}</dt>
                  <dd>{pct(r.max_weight)}</dd>
                  <dt>{tr("集中度 HHI", "Concentration HHI")}</dt>
                  <dd>{fmtNum(r.hhi, 3)}</dd>
                  <dt>{tr("上限缩放", "Cap scaling")}</dt>
                  <dd>{fmtNum(p.caps_scale, 3)}</dd>
                </dl>
              </Panel>
              <Panel title={tr("风险", "Risk")}>
                <dl className="otm-summary">
                  <dt>
                    {tr(
                      "组合热度（止损风险合计）",
                      "Portfolio heat (risk to stops)",
                    )}
                  </dt>
                  <dd>{pct(r.heat, 2)}</dd>
                  <dt>{tr("组合年化波动", "Portfolio volatility")}</dt>
                  <dd>{pct(r.portfolio_vol)}</dd>
                  <dt>{tr("波动率目标缩放", "Vol-target scale")}</dt>
                  <dd>{fmtNum(r.vol_target_scale, 2)}</dd>
                  <dt>
                    {tr(
                      "当前回撤（近一年模拟）",
                      "Current drawdown (1-year sim.)",
                    )}
                  </dt>
                  <dd>{pct(r.drawdown?.current ?? null)}</dd>
                  <dt>
                    {tr("最大回撤（近一年模拟）", "Max drawdown (1-year sim.)")}
                  </dt>
                  <dd>{pct(r.drawdown?.max ?? null)}</dd>
                </dl>
              </Panel>
              <Panel title={tr("越限", "Limit breaches")}>
                {r.breaches.length === 0 ? (
                  <p data-testid="cta-no-breach">
                    {tr("没有越限。", "No limit breached.")}
                  </p>
                ) : (
                  <ul>
                    {r.breaches.map((b, i) => (
                      <li key={i} className="neg">
                        {String(b.limit)} {String(b.symbol ?? b.sector ?? "")}:{" "}
                        {fmtNum(b.value as number, 3)} &gt;{" "}
                        {fmtNum(b.max as number, 3)}
                      </li>
                    ))}
                  </ul>
                )}
              </Panel>
            </div>
            <h3>{tr("板块敞口", "Sector exposure")}</h3>
            <Table
              head={[tr("板块", "Sector"), tr("总", "Gross"), tr("净", "Net")]}
            >
              {Object.entries(r.sectors).map(([k, v]) => (
                <tr key={k}>
                  <td>{k}</td>
                  <td>{pct(v.gross)}</td>
                  <td className={signClass(v.net)}>{pct(v.net)}</td>
                </tr>
              ))}
            </Table>
            <h3>{tr("仓位与风险贡献", "Positions and risk contribution")}</h3>
            <Table
              head={[
                tr("股票", "Symbol"),
                tr("方向", "Direction"),
                tr("权重（上限后）", "Weight (after caps)"),
                tr("风险贡献", "Risk contribution"),
                tr("状态", "Regime"),
              ]}
            >
              {p.positions.map((x) => (
                <tr key={x.symbol}>
                  <td>{x.symbol}</td>
                  <td>{dirLabel(x.direction)}</td>
                  <td className={signClass(x.weight_after_caps)}>
                    {pct(x.weight_after_caps, 2)}
                  </td>
                  <td>{pct(r.risk_contribution[x.symbol] ?? null)}</td>
                  <td>{regimeLabel(x.regime)}</td>
                </tr>
              ))}
            </Table>
            {syms.length > 1 && syms.length <= 25 ? (
              <>
                <h3>
                  {tr(
                    "相关系数（近一年日收益）",
                    "Correlation (1-year daily returns)",
                  )}
                </h3>
                <div className="table-wrap">
                  <table className="cta-corr" data-testid="cta-corr">
                    <thead>
                      <tr>
                        <th />
                        {syms.map((s) => (
                          <th key={s}>{s}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {syms.map((a) => (
                        <tr key={a}>
                          <th>{a}</th>
                          {syms.map((b) => {
                            const v = r.correlation[a]?.[b] ?? null;
                            const alpha =
                              v === null ? 0 : Math.min(1, Math.abs(v)) * 0.6;
                            const bg =
                              v === null
                                ? "transparent"
                                : v >= 0
                                  ? `rgba(220,38,38,${alpha})`
                                  : `rgba(37,99,235,${alpha})`;
                            return (
                              <td key={b} style={{ background: bg }}>
                                {fmtNum(v, 2)}
                              </td>
                            );
                          })}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            ) : null}
          </div>
        );
      }}
    </ResourceView>
  );
}

const COMPARE_KEYS: [keyof BtSummary, string, string, "pct" | "num" | "int"][] =
  [
    ["cagr", "年化收益", "CAGR", "pct"],
    ["sharpe", "夏普", "Sharpe", "num"],
    ["sortino", "索提诺", "Sortino", "num"],
    ["calmar", "卡玛", "Calmar", "num"],
    ["max_drawdown", "最大回撤", "Max drawdown", "pct"],
    ["volatility", "年化波动", "Volatility", "pct"],
    ["win_rate", "胜率", "Win rate", "pct"],
    ["profit_factor", "盈亏比", "Profit factor", "num"],
    ["avg_holding_sessions", "平均持仓天数", "Avg holding (sessions)", "num"],
    ["turnover", "年换手", "Turnover", "num"],
    ["exposure", "平均敞口", "Exposure", "pct"],
    ["time_in_market", "在场时间", "Time in market", "pct"],
    ["trades", "交易次数", "Trades", "int"],
  ];

function fmtK(v: unknown, k: "pct" | "num" | "int"): string {
  const n = typeof v === "number" ? v : null;
  return k === "pct" ? pct(n) : k === "int" ? fmtInt(n) : fmtNum(n, 2);
}

function Lines({ curves }: { curves: CtaBacktest["curves"] }) {
  const W = 760;
  const H = 260;
  const P = 36;
  const all = MODES.flatMap((m) =>
    (curves[m] ?? []).map((p) => p.equity),
  ).filter((v) => v > 0);
  const base = curves.ensemble ?? curves.buy_hold ?? [];
  if (all.length === 0 || base.length < 2) return null;
  const lo = Math.log(Math.min(...all));
  const hi = Math.log(Math.max(...all));
  const y = (v: number) =>
    H - P - ((Math.log(v) - lo) / (hi - lo || 1)) * (H - 2 * P);
  return (
    <figure className="cta-lines">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={tr(
          "各策略净值（对数刻度）",
          "Equity by strategy (log scale)",
        )}
      >
        {MODES.map((m) => {
          const pts = curves[m] ?? [];
          if (pts.length < 2) return null;
          const d = pts
            .map(
              (p, i) =>
                `${i ? "L" : "M"}${(P + (i / (pts.length - 1)) * (W - 2 * P)).toFixed(1)},${y(p.equity).toFixed(1)}`,
            )
            .join("");
          return (
            <path
              key={m}
              d={d}
              fill="none"
              stroke={MODE_COLORS[m]}
              strokeWidth={m === "ensemble" ? 2.2 : 1.3}
            />
          );
        })}
        <text x={P} y={H - 8} fontSize="11">
          {base[0]?.date}
        </text>
        <text x={W - P} y={H - 8} fontSize="11" textAnchor="end">
          {base[base.length - 1]?.date}
        </text>
      </svg>
      <figcaption className="cta-legend">
        {MODES.map((m) => (
          <span key={m}>
            <i style={{ background: MODE_COLORS[m] }} />
            {modeLabel(m)}
          </span>
        ))}
      </figcaption>
    </figure>
  );
}

function BacktestSection({
  bt,
  setBt,
  defaultSymbols,
  view,
}: {
  bt: { symbols: string; start: string } | null;
  setBt: (v: { symbols: string; start: string }) => void;
  defaultSymbols: string;
  view: "backtest" | "compare";
}) {
  const [draft, setDraft] = useState({
    symbols: bt?.symbols ?? defaultSymbols,
    start: bt?.start ?? "2008-01-01",
  });
  const [res, reload] = useResource(
    (signal) =>
      ctaApi.backtest(bt?.symbols ?? "", bt?.start || undefined, true, {
        signal,
      }),
    [bt],
    bt !== null,
  );
  usePoll(res, reload);
  const run = (e: FormEvent) => {
    e.preventDefault();
    setBt({ symbols: draft.symbols.trim().toUpperCase(), start: draft.start });
  };
  return (
    <>
      <form
        className="otm-form"
        onSubmit={run}
        aria-label={tr("回测设置", "Back-test settings")}
      >
        <div className="otm-form-row">
          <label>
            {tr("回测股票（逗号分隔）", "Symbols (comma separated)")}
            <input
              data-testid="cta-bt-symbols"
              style={{ width: 320 }}
              value={draft.symbols}
              onChange={(e) => setDraft({ ...draft, symbols: e.target.value })}
            />
          </label>
          <label>
            {tr("开始日期", "Start date")}
            <input
              type="date"
              value={draft.start}
              onChange={(e) => setDraft({ ...draft, start: e.target.value })}
            />
          </label>
          <button type="submit" data-testid="cta-bt-run">
            {tr("运行回测", "Run back-test")}
          </button>
        </div>
      </form>
      <p className="notice notice-warn">
        {tr(
          "回测用真实历史日线（Yahoo，含分红复权），信号按收盘计算、次日开盘成交，计入佣金、滑点、冲击成本、跳空止损和做空借券费。观察池是今天仍在交易的股票，存在幸存者偏差；过去表现不代表未来。",
          "Back-tests use real daily history (Yahoo, dividend-adjusted); signals at the close fill at the next open, with commission, slippage, impact, gap stops and short borrow. The pool is today's survivors (survivorship bias); past performance does not predict the future.",
        )}
      </p>
      {bt === null ? (
        <p className="muted">
          {tr(
            "填好股票后点「运行回测」。全部 7 种策略、走步样本外检验和参数敏感性一起计算，需要几分钟（8 只股票约 4 分钟），算完会自动显示。",
            "Fill in the symbols and press Run. All 7 strategies, walk-forward out-of-sample and parameter sensitivity are computed together; this takes a few minutes (about 4 for 8 symbols) and shows up automatically.",
          )}
        </p>
      ) : (
        <ResourceView
          resource={res}
          what={tr("回测", "back-test")}
          onRetry={reload}
        >
          {(d) =>
            d.running || d.collecting ? (
              <p className="muted" data-testid="cta-bt-running">
                {tr(
                  "正在计算，稍后自动刷新…",
                  "Computing; refreshing automatically…",
                )}
              </p>
            ) : view === "backtest" ? (
              <BacktestView d={d} />
            ) : (
              <CompareView d={d} />
            )
          }
        </ResourceView>
      )}
    </>
  );
}

function BacktestView({ d }: { d: CtaBacktest }) {
  const wf = d.walk_forward;
  const sens = d.sensitivity;
  return (
    <div data-testid="cta-backtest">
      <Lines curves={d.curves} />
      <h3>{tr("数据范围", "Data")}</h3>
      <Table
        head={[
          tr("股票", "Symbol"),
          tr("起", "First"),
          tr("止", "Last"),
          tr("交易日", "Sessions"),
          tr("数据标记", "Data flags"),
        ]}
      >
        {Object.entries(d.data).map(([s, x]) => (
          <tr key={s}>
            <td>{s}</td>
            <td>{x.first}</td>
            <td>{x.last}</td>
            <td>{fmtInt(x.bars)}</td>
            <td>
              <FlagList flags={x.flags} />
            </td>
          </tr>
        ))}
      </Table>
      {wf ? (
        <>
          <h3>
            {tr(
              "走步样本外检验（3 年训练 / 1 年测试）",
              "Walk-forward out-of-sample (3-year train / 1-year test)",
            )}
          </h3>
          <p className="muted">
            {tr("参数选择稳定度", "Parameter-choice stability")}:{" "}
            {pct(wf.parameter_choice_stability, 0)}
          </p>
          <Table
            head={[
              tr("训练期", "Train"),
              tr("测试期", "Test"),
              tr("选中参数", "Chosen params"),
              tr("样本外夏普", "OOS Sharpe"),
              tr("默认参数夏普", "Default-params Sharpe"),
              tr("样本外回撤", "OOS max DD"),
            ]}
          >
            {wf.windows.map((w) => (
              <tr key={w.test[0]}>
                <td>
                  {w.train[0]} → {w.train[1]}
                </td>
                <td>
                  {w.test[0]} → {w.test[1]}
                </td>
                <td>
                  <code>
                    {Object.entries(w.chosen)
                      .map(([k, v]) => `${k}=${String(v)}`)
                      .join(", ")}
                  </code>
                </td>
                <td>{fmtNum(w.test_summary.sharpe, 2)}</td>
                <td>{fmtNum(w.default_params_test_summary.sharpe, 2)}</td>
                <td>{pct(w.test_summary.max_drawdown)}</td>
              </tr>
            ))}
          </Table>
        </>
      ) : null}
      {sens ? (
        <>
          <h3>
            {tr("参数敏感性", "Parameter sensitivity")}:{" "}
            <span className={sens.stability === "STABLE" ? "pos" : "neg"}>
              {sens.stability === "STABLE"
                ? tr("稳定", "Stable")
                : tr("不稳定", "Unstable")}
            </span>
          </h3>
          <p className="muted">{sens.rule}</p>
          <Table
            head={[
              tr("参数", "Params"),
              tr("夏普", "Sharpe"),
              tr("年化", "CAGR"),
              tr("最大回撤", "Max DD"),
            ]}
          >
            {sens.points.map((p, i) => (
              <tr key={i}>
                <td>
                  <code>
                    {Object.entries(p.params)
                      .map(([k, v]) => `${k}=${String(v)}`)
                      .join(", ")}
                  </code>
                </td>
                <td>{fmtNum(p.sharpe, 2)}</td>
                <td>{pct(p.cagr)}</td>
                <td>{pct(p.max_drawdown)}</td>
              </tr>
            ))}
          </Table>
        </>
      ) : null}
    </div>
  );
}

function CompareView({ d }: { d: CtaBacktest }) {
  return (
    <div data-testid="cta-compare">
      <Table head={[tr("指标", "Metric"), ...MODES.map(modeLabel)]}>
        {COMPARE_KEYS.map(([k, zh, en, kind]) => (
          <tr key={String(k)}>
            <th>{pick(zh, en)}</th>
            {MODES.map((m) => (
              <td key={m}>{fmtK(d.summaries[m]?.[k], kind)}</td>
            ))}
          </tr>
        ))}
        <tr>
          <th>{tr("成本合计", "Costs paid")}</th>
          {MODES.map((m) => (
            <td key={m}>{fmtInt(d.summaries[m]?.costs_paid ?? null)}</td>
          ))}
        </tr>
      </Table>
      <h3>
        {tr(
          "同波动率对比（把每种策略放大/缩小到买入持有的波动率）",
          "Volatility-matched (each strategy scaled to buy & hold volatility)",
        )}
      </h3>
      <p className="muted">
        {tr(
          "CTA 按风险预算定仓，单票常常只有几个百分点的仓位，直接比收益对满仓的买入持有不公平。这里把每条收益曲线按同一波动率缩放后再比（最多放大 10 倍），这是对比口径，不是可执行的杠杆建议。",
          "CTA sizes by risk budget, so a single name is often only a few percent of equity; comparing raw returns with fully-invested buy & hold is unfair. Each return series is scaled to the same volatility (at most 10×) before comparing — a comparison basis, not a leverage suggestion.",
        )}
      </p>
      <Table
        head={[
          tr("策略", "Strategy"),
          tr("缩放倍数", "Scale"),
          tr("年化（同波动）", "CAGR (vol-matched)"),
          tr("最大回撤（同波动）", "Max DD (vol-matched)"),
        ]}
      >
        {MODES.map((m) => {
          const v = d.summaries[m]?.vol_matched;
          return (
            <tr key={m}>
              <td>{modeLabel(m)}</td>
              <td>
                {fmtNum(v?.k ?? null, 2)}
                {v?.capped ? tr("（已封顶）", " (capped)") : ""}
              </td>
              <td className={signClass(v?.cagr ?? null)}>
                {pct(v?.cagr ?? null)}
              </td>
              <td>{pct(v?.max_drawdown ?? null)}</td>
            </tr>
          );
        })}
      </Table>
    </div>
  );
}

function ExplainSection({
  symbol,
  equity,
}: {
  symbol: string | null;
  equity: number;
}) {
  const [res, reload] = useResource(
    (signal) => ctaApi.signal(symbol ?? "", equity, { signal }),
    [symbol, equity],
    symbol !== null,
  );
  usePoll(res, reload);
  if (!symbol)
    return (
      <p className="muted">
        {tr(
          "在任一表格里点一只股票，这里会显示它的完整信号解释。",
          "Click a symbol in any table to see its full signal explanation here.",
        )}
      </p>
    );
  return (
    <ResourceView
      resource={res}
      what={tr("信号解释", "signal explanation")}
      onRetry={reload}
    >
      {(s) =>
        s.error ? (
          <p className="neg">
            {s.error}: {s.detail}
          </p>
        ) : (
          <Explain s={s} />
        )
      }
    </ResourceView>
  );
}

function Explain({ s }: { s: CtaSignal }) {
  const ex = s.explanation;
  const mom = ex.momentum as {
    lookbacks?: {
      lookback: number;
      return: number | null;
      signal: number | null;
      status: string;
    }[];
  };
  const ma = ex.moving_average as {
    components?: Record<string, number | null>;
    values?: Record<string, number | null>;
    distance_pct?: Record<string, number | null>;
  };
  const br = ex.breakout as {
    systems?: {
      system: string;
      state: number | null;
      upper: number | null;
      lower: number | null;
      last_event?: { event: string; bars_ago: number } | null;
    }[];
  };
  const rg = ex.regime as {
    regime?: string;
    confidence?: number;
    evidence?: {
      name: string;
      value: number | null;
      test: string;
      supports: boolean | null;
    }[];
  };
  const mtf = ex.multi_timeframe as {
    score?: number | null;
    long_term?: number | null;
    short_term?: number | null;
    timeframes?: {
      timeframe: string;
      status: string;
      bars: number;
      score: number | null;
    }[];
    extended_hours?: Record<string, unknown> | null;
    flags?: string[];
  };
  return (
    <div data-testid="cta-explain">
      <h3>
        {s.symbol} · {s.date} · {tr("趋势分", "Trend score")}{" "}
        {fmtNum(s.trend_score, 1)} · {dirLabel(s.direction)} ·{" "}
        {regimeLabel(s.regime)}
      </h3>
      <div className="cta-grid">
        <Panel title={tr("结论", "Summary")}>
          <dl className="otm-summary">
            <dt>{tr("综合分（-1 到 1）", "Composite (-1 to 1)")}</dt>
            <dd className={signClass(s.composite)}>{sc(s.composite)}</dd>
            <dt>{tr("强度", "Strength")}</dt>
            <dd>{levelLabel(s.strength_label)}</dd>
            <dt>{tr("置信度", "Confidence")}</dt>
            <dd>
              {levelLabel(s.confidence_label)} ({fmtNum(s.confidence, 2)})
            </dd>
            <dt>{tr("动作（参考）", "Action (reference)")}</dt>
            <dd>{actionLabel(s.action.action)}</dd>
            <dt>{tr("入场 / 止损 / 离场参考", "Entry / stop / exit refs")}</dt>
            <dd>
              {fmtNum(s.references.entry ?? null)} /{" "}
              {fmtNum(s.references.stop ?? null)} /{" "}
              {fmtNum(s.references.exit ?? null)}
            </dd>
            <dt>{tr("依据", "Basis")}</dt>
            <dd>{s.references.basis}</dd>
            <dt>{tr("模拟仓位", "Simulated position")}</dt>
            <dd>
              {pct(s.position.weight, 2)} · {bindingLabel(s.position.binding)}
            </dd>
            <dt>{tr("参数", "Parameters")}</dt>
            <dd>
              <code>
                {s.config.version} / {s.config.params_hash}
              </code>
            </dd>
          </dl>
        </Panel>
        <Panel
          title={tr(
            "各策略贡献（已按相关性降权）",
            "Contributions (correlation-penalised)",
          )}
        >
          <Table
            head={[
              tr("策略", "Family"),
              tr("得分", "Score"),
              tr("原权重", "Base"),
              tr("相关惩罚", "Penalty"),
              tr("实际权重", "Weight"),
              tr("贡献", "Contribution"),
            ]}
          >
            {Object.entries(ex.ensemble.contributions).map(([k, c]) => (
              <tr key={k}>
                <td>{modeLabel(k)}</td>
                <td className={signClass(c.score)}>{sc(c.score)}</td>
                <td>{pct(c.base_weight, 0)}</td>
                <td>{fmtNum(c.correlation_penalty, 2)}</td>
                <td>{pct(c.weight, 1)}</td>
                <td className={signClass(c.contribution)}>
                  {fmtNum(c.contribution, 3)}
                </td>
              </tr>
            ))}
          </Table>
        </Panel>
        <Panel title={tr("市场状态证据", "Regime evidence")}>
          <p>
            {regimeLabel(rg.regime)} · {tr("置信度", "confidence")}{" "}
            {fmtNum(rg.confidence ?? null, 2)}
          </p>
          <p className="muted">
            {tr(
              "✓ 支持当前判定，✗ 不支持，· 与当前判定无关；置信度只按相关证据计算。",
              "✓ supports the current regime, ✗ does not, · not relevant to it; confidence counts relevant evidence only.",
            )}
          </p>
          <ul className="cta-evidence">
            {(rg.evidence ?? []).map((e) => (
              <li
                key={e.name}
                className={
                  e.supports === null ? "muted" : e.supports ? "pos" : "neg"
                }
              >
                {e.supports === null ? "·" : e.supports ? "✓" : "✗"} {e.name} ={" "}
                {fmtNum(e.value, 2)} <span className="muted">({e.test})</span>
              </li>
            ))}
          </ul>
        </Panel>
        <Panel title={tr("时间序列动量", "Time-series momentum")}>
          <Table
            head={[
              tr("回看", "Lookback"),
              tr("收益", "Return"),
              tr("信号", "Signal"),
              tr("状态", "Status"),
            ]}
          >
            {(mom.lookbacks ?? []).map((l) => (
              <tr key={l.lookback}>
                <td>{l.lookback}d</td>
                <td className={signClass(l.return)}>{pct(l.return)}</td>
                <td className={signClass(l.signal)}>{sc(l.signal)}</td>
                <td>
                  {l.status === "OK" ? "OK" : tr("数据不够", "Not enough data")}
                </td>
              </tr>
            ))}
          </Table>
        </Panel>
        <Panel title={tr("均线", "Moving averages")}>
          <p>
            {tr("排列", "Alignment")} {sc(ma.components?.alignment ?? null)} ·{" "}
            {tr("斜率", "Slope")} {sc(ma.components?.slope ?? null)} ·{" "}
            {tr("价格位置", "Position")} {sc(ma.components?.position ?? null)}
          </p>
          <Table
            head={[
              tr("均线", "Average"),
              tr("数值", "Value"),
              tr("价格偏离", "Distance"),
            ]}
          >
            {Object.entries(ma.values ?? {}).map(([k, v]) => (
              <tr key={k}>
                <td>{k}</td>
                <td>{fmtNum(v)}</td>
                <td className={signClass(ma.distance_pct?.[k] ?? null)}>
                  {pct(ma.distance_pct?.[k] ?? null)}
                </td>
              </tr>
            ))}
          </Table>
        </Panel>
        <Panel title={tr("唐奇安突破", "Donchian breakout")}>
          <Table
            head={[
              tr("系统", "System"),
              tr("持仓状态", "State"),
              tr("上轨", "Upper"),
              tr("下轨", "Lower"),
              tr("最近事件", "Last event"),
            ]}
          >
            {(br.systems ?? []).map((x) => (
              <tr key={x.system}>
                <td>
                  {x.system === "fast"
                    ? tr("20 日", "20-day")
                    : tr("55 日", "55-day")}
                </td>
                <td>
                  {x.state === 1
                    ? tr("多", "Long")
                    : x.state === -1
                      ? tr("空", "Short")
                      : tr("空仓", "Flat")}
                </td>
                <td>{fmtNum(x.upper)}</td>
                <td>{fmtNum(x.lower)}</td>
                <td>
                  {x.last_event
                    ? `${eventLabel(x.last_event.event)} · ${x.last_event.bars_ago} ${tr("天前", "sessions ago")}`
                    : "—"}
                </td>
              </tr>
            ))}
          </Table>
          <p className="muted">
            {tr(
              "通道只用前 N 根已完成的K线，不含当天。",
              "Channels use the prior N completed bars only, never the current one.",
            )}
          </p>
        </Panel>
        <Panel title={tr("多周期", "Multi-timeframe")}>
          <p>
            {tr("综合", "Score")} {sc(mtf.score ?? null)} ·{" "}
            {tr("长线（日线+4小时）", "Long-term (1d+4h)")}{" "}
            {sc(mtf.long_term ?? null)} ·{" "}
            {tr("短线（1小时/30分/15分）", "Short-term (1h/30m/15m)")}{" "}
            {sc(mtf.short_term ?? null)}
          </p>
          <Table
            head={[
              tr("周期", "Timeframe"),
              tr("K线数", "Bars"),
              tr("得分", "Score"),
              tr("状态", "Status"),
            ]}
          >
            {(mtf.timeframes ?? []).map((t) => (
              <tr key={t.timeframe}>
                <td>{t.timeframe}</td>
                <td>{fmtInt(t.bars)}</td>
                <td className={signClass(t.score)}>{sc(t.score)}</td>
                <td>
                  {t.status === "OK" ? "OK" : tr("K线不够", "Not enough bars")}
                </td>
              </tr>
            ))}
          </Table>
          <p className="muted">
            {tr(
              "只用常规交易时段计算；盘前盘后只能削弱短线判断（最多 10%），不能改变日线趋势。",
              "Computed on the regular session only; pre/post-market can only damp the short-term view (at most 10%) and never changes the daily trend.",
            )}
          </p>
          {mtf.flags && mtf.flags.length ? (
            <FlagList flags={mtf.flags} />
          ) : null}
        </Panel>
      </div>
      <h3>{tr("近一年收盘与综合分", "Close and composite, last year")}</h3>
      <CloseAndScore chart={s.chart} />
      <h3>{tr("数据质量", "Data quality")}</h3>
      <Table head={[tr("周期", "Timeframe"), tr("内容", "Details")]}>
        {Object.entries(s.data_quality).map(([k, v]) => (
          <tr key={k}>
            <td>{k}</td>
            <td>
              <code>{JSON.stringify(v)}</code>
            </td>
          </tr>
        ))}
      </Table>
      {Object.keys(s.errors ?? {}).length ? (
        <p className="neg">
          {tr("取数错误", "Fetch errors")}:{" "}
          {Object.entries(s.errors)
            .map(([k, v]) => `${k}: ${v}`)
            .join("; ")}
        </p>
      ) : null}
    </div>
  );
}

function CloseAndScore({ chart }: { chart: CtaSignal["chart"] }) {
  const W = 760;
  const H = 220;
  const P = 34;
  if (chart.length < 2) return null;
  const closes = chart.map((c) => c.close);
  const lo = Math.min(...closes);
  const hi = Math.max(...closes);
  const x = (i: number) => P + (i / (chart.length - 1)) * (W - 2 * P);
  const yc = (v: number) => H - P - ((v - lo) / (hi - lo || 1)) * (H - 2 * P);
  const yv = (v: number) => H - P - ((v + 1) / 2) * (H - 2 * P);
  const line = chart
    .map(
      (c, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${yc(c.close).toFixed(1)}`,
    )
    .join("");
  let comp = "";
  chart.forEach((c, i) => {
    if (c.composite === null) return;
    comp += `${comp ? "L" : "M"}${x(i).toFixed(1)},${yv(c.composite).toFixed(1)}`;
  });
  return (
    <figure className="cta-lines" data-testid="cta-chart">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={tr("收盘价与综合分", "Close and composite")}
      >
        <line
          x1={P}
          x2={W - P}
          y1={yv(0)}
          y2={yv(0)}
          stroke="#d1d5db"
          strokeDasharray="4 4"
        />
        <path d={line} fill="none" stroke="#111827" strokeWidth={1.4} />
        <path
          d={comp}
          fill="none"
          stroke="#2563eb"
          strokeWidth={1.4}
          opacity={0.8}
        />
        <text x={P} y={H - 8} fontSize="11">
          {chart[0]?.date}
        </text>
        <text x={W - P} y={H - 8} fontSize="11" textAnchor="end">
          {chart[chart.length - 1]?.date}
        </text>
      </svg>
      <figcaption className="cta-legend">
        <span>
          <i style={{ background: "#111827" }} />
          {tr("收盘价（复权）", "Close (adjusted)")}
        </span>
        <span>
          <i style={{ background: "#2563eb" }} />
          {tr("综合分（-1 到 1，虚线为 0）", "Composite (-1 to 1, dashed = 0)")}
        </span>
      </figcaption>
    </figure>
  );
}

function usePoll(
  res: ReturnType<typeof useResource>[0],
  reload: () => void,
): void {
  const busy =
    res.kind === "ok" &&
    (res.envelope.meta.flags.includes(CTA_COLLECTING) ||
      res.envelope.meta.flags.includes("CTA_BACKTEST_RUNNING"));
  useEffect(() => {
    if (!busy) return;
    const t = setTimeout(reload, 3000);
    return () => clearTimeout(t);
  }, [busy, reload, res]);
}

// ---- page ---------------------------------------------------------------------------------
interface Draft {
  symbols: string;
  sector: string;
  scope: "all" | "stocks" | "indexes";
  timeframe: string;
  direction: string;
  sort: CtaSort;
  equity: number;
}

const DEFAULT: Draft = {
  symbols: "",
  sector: "",
  scope: "all",
  timeframe: "",
  direction: "",
  sort: "trend_score",
  equity: 1_000_000,
};

function sortLabel(s: string): string {
  const t: Record<string, [string, string]> = {
    trend_score: ["趋势分", "Trend score"],
    momentum: ["动量", "Momentum"],
    strength: ["强度", "Strength"],
    confidence: ["置信度", "Confidence"],
    volatility: ["波动率", "Volatility"],
    symbol: ["代码", "Symbol"],
  };
  const p = t[s];
  return p ? pick(p[0], p[1]) : s;
}

export function CtaPage() {
  const [tab, setTab] = useState<Tab>("overview");
  const [draft, setDraft] = useState<Draft>(DEFAULT);
  const [query, setQuery] = useState<Draft>(DEFAULT);
  const [picked, setPicked] = useState<string | null>(null);
  const [bt, setBt] = useState<{ symbols: string; start: string } | null>(null);
  const oq: OverviewQuery = useMemo(
    () => ({
      symbols: query.symbols || undefined,
      sector: query.sector || undefined,
      timeframe: query.timeframe || undefined,
      direction: query.direction || undefined,
      sort: query.sort,
      equity: query.equity,
    }),
    [query],
  );
  const [res, reload] = useResource(
    (signal) => ctaApi.overview(oq, { signal }),
    [oq],
  );
  usePoll(res, reload);
  const pick_ = (s: string) => {
    setPicked(s);
    setTab("explain");
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setQuery({ ...draft, symbols: draft.symbols.trim().toUpperCase() });
  };
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) =>
    setDraft((d) => ({ ...d, [k]: v }));
  const sectors = res.kind === "ok" ? (res.envelope.data?.sectors ?? []) : [];
  const symbolsForOthers =
    query.symbols || "SPY,QQQ,NVDA,MU,AMD,MSFT,AAPL,GOOGL";

  return (
    <div className="page cta-page">
      <h1>{tr("CTA 趋势跟踪", "CTA trend following")}</h1>
      <p className="notice notice-warn" data-testid="cta-disclaimer">
        {tr(
          "CTA 趋势模型（cta-v1）：动量、均线、唐奇安突破、波动率调整趋势和多周期五类信号，按相关性降权后合成。所有结论由服务器按固定规则计算、未经校准，仓位是模拟仓位。仅供研究，不构成投资建议，平台不会下单。",
          "CTA trend model (cta-v1): momentum, moving averages, Donchian breakout, volatility-adjusted trend and multi-timeframe signals, combined with correlation penalties. Everything is computed by the server with fixed, uncalibrated rules; positions are simulated. Research only, not investment advice; the platform never places orders.",
        )}
      </p>
      <form
        className="otm-form"
        onSubmit={submit}
        aria-label={tr("筛选", "Filters")}
      >
        <div className="otm-form-row">
          <label>
            {tr("股票（留空=观察池 21 只）", "Symbols (blank = 21-name pool)")}
            <input
              data-testid="cta-symbols"
              style={{ width: 260 }}
              placeholder="MU,NVDA,F5…"
              value={draft.symbols}
              onChange={(e) => set("symbols", e.target.value)}
            />
          </label>
          <label>
            {tr("板块", "Sector")}
            <select
              data-testid="cta-sector"
              value={draft.sector}
              onChange={(e) => set("sector", e.target.value)}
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
            {tr("指数", "Index")}
            <select
              data-testid="cta-scope"
              value={draft.scope}
              onChange={(e) => set("scope", e.target.value as Draft["scope"])}
            >
              <option value="all">
                {tr("股票和指数", "Stocks and indexes")}
              </option>
              <option value="stocks">{tr("只看股票", "Stocks only")}</option>
              <option value="indexes">
                {tr("只看指数 ETF", "Index ETFs only")}
              </option>
            </select>
          </label>
          <label>
            {tr("周期", "Timeframe")}
            <select
              data-testid="cta-timeframe"
              value={draft.timeframe}
              onChange={(e) => set("timeframe", e.target.value)}
            >
              <option value="">{tr("多周期综合", "All (combined)")}</option>
              {CTA_TIMEFRAMES.map((t) => (
                <option key={t} value={t}>
                  {t}
                </option>
              ))}
            </select>
          </label>
          <label>
            {tr("方向", "Direction")}
            <select
              data-testid="cta-direction"
              value={draft.direction}
              onChange={(e) => set("direction", e.target.value)}
            >
              <option value="">{tr("全部", "All")}</option>
              <option value="LONG">{dirLabel("LONG")}</option>
              <option value="SHORT">{dirLabel("SHORT")}</option>
              <option value="NEUTRAL">{dirLabel("NEUTRAL")}</option>
            </select>
          </label>
          <label>
            {tr("排序", "Sort")}
            <select
              value={draft.sort}
              onChange={(e) => set("sort", e.target.value as CtaSort)}
            >
              {CTA_SORTS.map((s) => (
                <option key={s} value={s}>
                  {sortLabel(s)}
                </option>
              ))}
            </select>
          </label>
          <label>
            {tr("模拟资金", "Simulated equity")}
            <input
              type="number"
              min={1000}
              step={1000}
              value={draft.equity}
              onChange={(e) =>
                set("equity", Number(e.target.value) || DEFAULT.equity)
              }
            />
          </label>
          <button type="submit" data-testid="cta-apply">
            {tr("应用", "Apply")}
          </button>
        </div>
      </form>
      <div
        className="model-tabs"
        role="tablist"
        aria-label={tr("CTA 视图", "CTA views")}
      >
        {TABS.map(([k, zh, en]) => (
          <button
            key={k}
            type="button"
            role="tab"
            aria-selected={tab === k}
            className={tab === k ? "tab active" : "tab"}
            onClick={() => setTab(k)}
            data-testid={`cta-tab-${k}`}
          >
            {pick(zh, en)}
          </button>
        ))}
      </div>
      {tab === "portfolio" ? (
        <PortfolioSection symbols={query.symbols} equity={query.equity} />
      ) : tab === "backtest" || tab === "compare" ? (
        <BacktestSection
          bt={bt}
          setBt={setBt}
          defaultSymbols={symbolsForOthers}
          view={tab}
        />
      ) : tab === "explain" ? (
        <ExplainSection symbol={picked} equity={query.equity} />
      ) : (
        <ResourceView
          resource={res}
          what={tr("CTA 信号", "CTA signals")}
          onRetry={reload}
        >
          {(d) => {
            const rows = d.rows.filter((r) =>
              query.scope === "indexes"
                ? r.is_index
                : query.scope === "stocks"
                  ? !r.is_index
                  : true,
            );
            return (
              <>
                {d.collecting && d.collecting.length ? (
                  <p className="muted" data-testid="cta-collecting">
                    {tr(
                      `正在拉取：${d.collecting.join("、")}（首次较慢，会自动刷新）`,
                      `Fetching: ${d.collecting.join(", ")} (first load is slow; refreshing automatically)`,
                    )}
                  </p>
                ) : null}
                {d.failed.length ? (
                  <p className="neg" data-testid="cta-failed">
                    {tr("取数失败", "Could not load")}:{" "}
                    {d.failed
                      .map((f) => `${f.symbol} (${f.detail ?? f.error})`)
                      .join(tr("、", ", "))}
                  </p>
                ) : null}
                {tab === "overview" ? (
                  <Overview d={{ ...d, rows }} onPick={pick_} />
                ) : null}
                {tab === "regime" ? (
                  <RegimeSection rows={rows} onPick={pick_} />
                ) : null}
                {tab === "ranking" ? (
                  <Ranking
                    rows={rows}
                    onPick={pick_}
                    {...(query.timeframe ? { tf: query.timeframe } : {})}
                  />
                ) : null}
                {tab === "signals" ? (
                  <Signals rows={rows} onPick={pick_} />
                ) : null}
                {tab === "breakouts" ? (
                  <Breakouts d={d} rows={rows} onPick={pick_} />
                ) : null}
                {tab === "momentum" ? (
                  <Momentum d={d} rows={rows} onPick={pick_} />
                ) : null}
                {tab === "volatility" ? (
                  <Volatility rows={rows} onPick={pick_} />
                ) : null}
                {tab === "sizing" ? (
                  <Sizing rows={rows} equity={query.equity} onPick={pick_} />
                ) : null}
              </>
            );
          }}
        </ResourceView>
      )}
    </div>
  );
}
