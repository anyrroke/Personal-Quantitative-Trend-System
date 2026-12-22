import { useState, type FormEvent } from "react";
import { api } from "../api/endpoints";
import type {
  CorrelationCell,
  HoldingInput,
  OptimizationMethod,
  PortfolioAnalysisRequest,
  PortfolioReport,
  SizingRequest,
} from "../api/types";
import {
  KeyValues,
  ObjectView,
  Panel,
  SuggestionLabel,
} from "../components/Common";
import { ResourceView } from "../components/States";
import { RiskBadge, TextStatus } from "../components/StatusBadge";
import { fmtInt, fmtNum, fmtRatio, fmtText } from "../format";
import { useMutation, useResource } from "../state/useResource";
import { tr } from "../i18n";

const METHODS: OptimizationMethod[] = [
  "EQUAL_WEIGHT",
  "INVERSE_VOLATILITY",
  "RISK_PARITY",
  "MIN_VARIANCE",
];

/** Display name of an optimisation method; the option value stays the server code. */
function methodLabel(m: OptimizationMethod): string {
  const names: Record<OptimizationMethod, [string, string]> = {
    EQUAL_WEIGHT: ["等权重", "Equal weight"],
    INVERSE_VOLATILITY: ["波动率倒数加权", "Inverse volatility"],
    RISK_PARITY: ["风险平价", "Risk parity"],
    MIN_VARIANCE: ["最小方差", "Minimum variance"],
  };
  const e = names[m];
  return e ? tr(e[0], e[1]) : m;
}

interface HoldingDraft {
  instrument_id: string;
  symbol: string;
  quantity: string;
  cost_basis: string;
  sector: string;
}
const emptyHolding = (): HoldingDraft => ({
  instrument_id: "",
  symbol: "",
  quantity: "",
  cost_basis: "",
  sector: "",
});

function num(text: string): number | undefined {
  const t = text.trim();
  if (t === "") return undefined;
  const v = Number(t);
  return Number.isFinite(v) ? v : undefined;
}

export function CorrelationTable({ cells }: { cells: CorrelationCell[] }) {
  const names = [...new Set(cells.flatMap((c) => [c.a, c.b]))];
  if (names.length === 0)
    return (
      <p className="muted">{tr("没有相关性数据", "No correlation data")}</p>
    );
  const lookup = new Map<string, number | null>();
  for (const c of cells) {
    lookup.set(`${c.a}|${c.b}`, c.value);
    lookup.set(`${c.b}|${c.a}`, c.value);
  }
  return (
    <div className="table-wrap">
      <table aria-label={tr("相关性", "Correlation")}>
        <thead>
          <tr>
            <th />
            {names.map((n) => (
              <th key={n} className="num">
                {n}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {names.map((r) => (
            <tr key={r}>
              <th>{r}</th>
              {names.map((c) => (
                <td key={c} className="num">
                  {fmtNum(lookup.get(`${r}|${c}`) ?? null)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function PortfolioReportView({ d }: { d: PortfolioReport }) {
  return (
    <div className="grid">
      <Panel title={tr("持仓", "Positions")} className="span-2">
        <KeyValues
          items={[
            [tr("总市值", "Total value"), fmtNum(d.total_value)],
            [tr("现金占比", "Cash weight"), fmtRatio(d.cash_weight)],
          ]}
        />
        {d.positions.length === 0 ? (
          <p className="muted">{tr("没有持仓", "No positions")}</p>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>{tr("代码", "Symbol")}</th>
                  <th className="num">{tr("数量", "Qty")}</th>
                  <th className="num">{tr("价格", "Price")}</th>
                  <th className="num">{tr("市值", "Value")}</th>
                  <th className="num">{tr("权重", "Weight")}</th>
                  <th>{tr("状态", "Status")}</th>
                  <th>{tr("提示", "Flags")}</th>
                </tr>
              </thead>
              <tbody>
                {d.positions.map((p) => (
                  <tr key={p.symbol}>
                    <td>{p.symbol}</td>
                    <td className="num">{fmtNum(p.quantity, 0)}</td>
                    <td className="num">{fmtNum(p.price)}</td>
                    <td className="num">{fmtNum(p.market_value)}</td>
                    <td className="num">{fmtRatio(p.weight)}</td>
                    <td>
                      <TextStatus value={p.status} />
                    </td>
                    <td>{p.flags.length ? p.flags.join(", ") : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
      <Panel title={tr("风险", "Risk")}>
        {d.risk ? (
          <KeyValues
            items={[
              [
                tr("风险等级", "Risk level"),
                <RiskBadge level={d.risk.level} />,
              ],
              [tr("波动率", "Volatility"), fmtRatio(d.risk.volatility)],
              [tr("最大回撤", "Max drawdown"), fmtRatio(d.risk.max_drawdown)],
              [
                tr("当前回撤", "Current drawdown"),
                fmtRatio(d.risk.current_drawdown),
              ],
              [
                tr("平均相关性", "Average correlation"),
                fmtNum(d.risk.average_correlation),
              ],
              [
                tr("集中度（HHI）", "Concentration (HHI)"),
                fmtNum(d.risk.hhi, 4),
              ],
              [tr("有效持仓数", "Effective N"), fmtNum(d.risk.effective_n)],
              [
                tr(
                  "流动性：清仓最多需要的天数",
                  "Liquidity: max days to liquidate",
                ),
                fmtNum(d.risk.max_days_to_liquidate),
              ],
            ]}
          />
        ) : (
          <p className="muted">—</p>
        )}
      </Panel>
      <Panel title={tr("限额", "Limits")}>
        {d.limits.length === 0 ? (
          <p className="muted">{tr("没有限额数据", "No limits reported")}</p>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>{tr("限额项", "Limit")}</th>
                  <th className="num">{tr("当前值", "Value")}</th>
                  <th className="num">{tr("上限", "Limit")}</th>
                  <th>{tr("状态", "Status")}</th>
                </tr>
              </thead>
              <tbody>
                {d.limits.map((l) => (
                  <tr key={l.name}>
                    <td>{l.name}</td>
                    <td className="num">{fmtNum(l.value, 4)}</td>
                    <td className="num">{fmtNum(l.limit, 4)}</td>
                    <td>
                      <TextStatus value={l.status} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
      <Panel title={tr("相关性", "Correlation")}>
        <CorrelationTable cells={d.correlation} />
      </Panel>
      <Panel title={tr("优化建议", "Optimisation suggestion")}>
        <SuggestionLabel />
        {d.optimization ? (
          <>
            <KeyValues
              items={[
                [tr("方法", "Method"), d.optimization.method],
                [
                  tr("状态", "Status"),
                  <TextStatus value={d.optimization.status} />,
                ],
                [
                  tr("是否收敛", "Converged"),
                  fmtText(d.optimization.converged),
                ],
                [
                  tr("最优性差距", "Optimality gap"),
                  fmtNum(d.optimization.optimality_gap, 6),
                ],
              ]}
            />
            <KeyValues
              items={Object.entries(d.optimization.weights).map(([s, w]) => [
                s,
                fmtRatio(w),
              ])}
            />
          </>
        ) : (
          <p className="muted">
            {tr("未要求优化", "No optimisation requested")}
          </p>
        )}
      </Panel>
    </div>
  );
}

function SizingPanel() {
  const [f, setF] = useState({
    symbol: "",
    entry_price: "",
    equity: "",
    available_cash: "",
    atr: "",
    stop_pct: "",
    asset_volatility: "",
    adv_shares: "",
  });
  const [formError, setFormError] = useState<string | null>(null);
  const [res, run] = useMutation((body: SizingRequest) => api.sizing(body));
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) =>
    setF({ ...f, [k]: e.target.value });

  async function onSubmit(e: FormEvent): Promise<void> {
    e.preventDefault();
    const entry = num(f.entry_price);
    const equity = num(f.equity);
    const cash = num(f.available_cash);
    if (
      !f.symbol.trim() ||
      entry === undefined ||
      equity === undefined ||
      cash === undefined
    ) {
      setFormError(
        tr(
          "代码、买入价、账户总资产和可用现金为必填，且须是数字。",
          "Symbol, entry price, equity and available cash are required numbers.",
        ),
      );
      return;
    }
    setFormError(null);
    const body: SizingRequest = {
      symbol: f.symbol.trim(),
      entry_price: entry,
      equity,
      available_cash: cash,
    };
    const optional = [
      "atr",
      "stop_pct",
      "asset_volatility",
      "adv_shares",
    ] as const;
    for (const k of optional) {
      const v = num(f[k]);
      if (v !== undefined) body[k] = v;
    }
    await run(body);
  }

  return (
    <Panel title={tr("仓位与止损建议", "Position sizing & stop suggestion")}>
      <SuggestionLabel />
      <form
        className="form"
        onSubmit={onSubmit}
        aria-label={tr("仓位计算表单", "Sizing form")}
      >
        <div className="row">
          <label>
            {tr("代码", "Symbol")}
            <input value={f.symbol} onChange={set("symbol")} />
          </label>
          <label>
            {tr("买入价", "Entry price")}
            <input
              inputMode="decimal"
              value={f.entry_price}
              onChange={set("entry_price")}
            />
          </label>
        </div>
        <div className="row">
          <label>
            {tr("账户总资产", "Equity")}
            <input
              inputMode="decimal"
              value={f.equity}
              onChange={set("equity")}
            />
          </label>
          <label>
            {tr("可用现金", "Available cash")}
            <input
              inputMode="decimal"
              value={f.available_cash}
              onChange={set("available_cash")}
            />
          </label>
        </div>
        <div className="row">
          <label>
            {tr("ATR（可选）", "ATR (opt.)")}
            <input inputMode="decimal" value={f.atr} onChange={set("atr")} />
          </label>
          <label>
            {tr("止损 %（可选）", "Stop % (opt.)")}
            <input
              inputMode="decimal"
              value={f.stop_pct}
              onChange={set("stop_pct")}
            />
          </label>
        </div>
        <div className="row">
          <label>
            {tr("资产波动率（可选）", "Asset vol. (opt.)")}
            <input
              inputMode="decimal"
              value={f.asset_volatility}
              onChange={set("asset_volatility")}
            />
          </label>
          <label>
            {tr("日均成交量（股，可选）", "ADV shares (opt.)")}
            <input
              inputMode="decimal"
              value={f.adv_shares}
              onChange={set("adv_shares")}
            />
          </label>
        </div>
        <button type="submit" disabled={res.kind === "loading"}>
          {tr("获取仓位建议", "Get sizing suggestion")}
        </button>
        {formError && (
          <p className="error-text" role="alert">
            {formError}
          </p>
        )}
      </form>
      <ResourceView resource={res} what={tr("仓位建议", "sizing suggestion")}>
        {(d) => (
          <>
            <SuggestionLabel />
            <KeyValues
              items={[
                [tr("建议股数", "Suggested shares"), fmtInt(d.shares)],
                [tr("建议止损价", "Suggested stop"), fmtNum(d.stop)],
                [tr("止损方法", "Stop method"), fmtText(d.stop_method)],
                [
                  tr("起限制作用的条件", "Binding constraint"),
                  fmtText(d.binding),
                ],
                [tr("止损时的亏损", "Loss at stop"), fmtNum(d.loss_at_stop)],
                [
                  tr("提示", "Flags"),
                  d.flags.length ? d.flags.join(", ") : "—",
                ],
              ]}
            />
            <h3>{tr("候选结果", "Candidates")}</h3>
            <ObjectView value={d.candidates} />
          </>
        )}
      </ResourceView>
    </Panel>
  );
}

export function PortfolioPage() {
  const [stored, reloadStored] = useResource(
    (signal) => api.portfolio({}, { signal }),
    [],
  );
  const [holdings, setHoldings] = useState<HoldingDraft[]>([emptyHolding()]);
  const [cash, setCash] = useState("");
  const [currency, setCurrency] = useState("USD");
  const [method, setMethod] = useState<OptimizationMethod | "">("");
  const [maxWeight, setMaxWeight] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const [analysis, analyse] = useMutation((body: PortfolioAnalysisRequest) =>
    api.portfolioAnalysis(body),
  );

  const update = (i: number, k: keyof HoldingDraft, v: string): void =>
    setHoldings(holdings.map((h, j) => (j === i ? { ...h, [k]: v } : h)));

  async function onSubmit(e: FormEvent): Promise<void> {
    e.preventDefault();
    const cashV = num(cash);
    const rows: HoldingInput[] = [];
    for (const h of holdings) {
      if (!h.instrument_id.trim() && !h.symbol.trim() && !h.quantity.trim())
        continue;
      const q = num(h.quantity);
      const iid = /^\d+$/.test(h.instrument_id.trim())
        ? Number(h.instrument_id.trim())
        : undefined;
      if (iid === undefined || !h.symbol.trim() || q === undefined) {
        setFormError(
          tr(
            "每个持仓都需要数字证券 ID、代码和数字数量。",
            "Each holding needs a numeric instrument ID, a symbol and a numeric quantity.",
          ),
        );
        return;
      }
      const row: HoldingInput = {
        instrument_id: iid,
        symbol: h.symbol.trim(),
        quantity: q,
      };
      const cb = num(h.cost_basis);
      if (cb !== undefined) row.cost_basis = cb;
      if (h.sector.trim()) row.sector = h.sector.trim();
      rows.push(row);
    }
    if (cashV === undefined) {
      setFormError(
        tr("现金为必填（没有就填 0）。", "Cash is required (enter 0 if none)."),
      );
      return;
    }
    setFormError(null);
    const body: PortfolioAnalysisRequest = {
      base_currency: currency.trim() || "USD",
      cash: cashV,
      holdings: rows,
    };
    if (method) body.optimization = method;
    const mw = num(maxWeight);
    if (mw !== undefined) body.max_weight = mw;
    await analyse(body);
  }

  return (
    <div className="page">
      <h1>{tr("组合与风险", "Portfolio & Risk")}</h1>
      <p className="muted">
        {tr(
          "持仓需手动输入，不会从券商或账户读取任何数据。",
          "Holdings are entered manually; nothing is read from a broker or account.",
        )}
      </p>
      <div className="grid">
        <Panel title={tr("输入持仓", "Holdings input")} className="span-2">
          <form
            className="form"
            onSubmit={onSubmit}
            aria-label={tr("组合分析表单", "Portfolio analysis form")}
          >
            {holdings.map((h, i) => (
              <fieldset key={i} className="holding">
                <legend>{tr(`持仓 ${i + 1}`, `Holding ${i + 1}`)}</legend>
                <div className="row">
                  <label>
                    {tr("证券 ID", "Instrument ID")}
                    <input
                      value={h.instrument_id}
                      onChange={(e) =>
                        update(i, "instrument_id", e.target.value)
                      }
                    />
                  </label>
                  <label>
                    {tr("代码", "Symbol")}
                    <input
                      value={h.symbol}
                      onChange={(e) => update(i, "symbol", e.target.value)}
                    />
                  </label>
                </div>
                <div className="row">
                  <label>
                    {tr("数量", "Quantity")}
                    <input
                      inputMode="decimal"
                      value={h.quantity}
                      onChange={(e) => update(i, "quantity", e.target.value)}
                    />
                  </label>
                  <label>
                    {tr("成本价（可选）", "Cost basis (opt.)")}
                    <input
                      inputMode="decimal"
                      value={h.cost_basis}
                      onChange={(e) => update(i, "cost_basis", e.target.value)}
                    />
                  </label>
                  <label>
                    {tr("行业（可选）", "Sector (opt.)")}
                    <input
                      value={h.sector}
                      onChange={(e) => update(i, "sector", e.target.value)}
                    />
                  </label>
                </div>
                {holdings.length > 1 && (
                  <button
                    type="button"
                    className="secondary"
                    onClick={() =>
                      setHoldings(holdings.filter((_, j) => j !== i))
                    }
                  >
                    {tr("删除", "Remove")}
                  </button>
                )}
              </fieldset>
            ))}
            <button
              type="button"
              className="secondary"
              onClick={() => setHoldings([...holdings, emptyHolding()])}
            >
              {tr("添加持仓", "Add holding")}
            </button>
            <div className="row">
              <label>
                {tr("基础货币", "Base currency")}
                <input
                  value={currency}
                  onChange={(e) => setCurrency(e.target.value)}
                />
              </label>
              <label>
                {tr("现金", "Cash")}
                <input
                  inputMode="decimal"
                  value={cash}
                  onChange={(e) => setCash(e.target.value)}
                />
              </label>
            </div>
            <div className="row">
              <label>
                {tr("优化方法（可选）", "Optimisation (opt.)")}
                <select
                  value={method}
                  onChange={(e) =>
                    setMethod(e.target.value as OptimizationMethod | "")
                  }
                >
                  <option value="">{tr("不优化", "None")}</option>
                  {METHODS.map((m) => (
                    <option key={m} value={m}>
                      {methodLabel(m)}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                {tr(
                  "单只最大权重（可选，小数）",
                  "Max weight (opt., fraction)",
                )}
                <input
                  inputMode="decimal"
                  value={maxWeight}
                  onChange={(e) => setMaxWeight(e.target.value)}
                />
              </label>
            </div>
            <button type="submit" disabled={analysis.kind === "loading"}>
              {tr("分析组合", "Analyse portfolio")}
            </button>
            {formError && (
              <p className="error-text" role="alert">
                {formError}
              </p>
            )}
          </form>
        </Panel>
        <SizingPanel />
      </div>
      {analysis.kind !== "idle" ? (
        <section aria-label={tr("分析结果", "Analysis result")}>
          <h2>{tr("分析结果", "Analysis result")}</h2>
          <ResourceView
            resource={analysis}
            what={tr("组合分析", "portfolio analysis")}
          >
            {(d) => <PortfolioReportView d={d} />}
          </ResourceView>
        </section>
      ) : (
        <section aria-label={tr("已保存的组合", "Stored portfolio")}>
          <h2>{tr("已保存的组合", "Stored portfolio")}</h2>
          <ResourceView
            resource={stored}
            what={tr("已保存的组合", "stored portfolio")}
            onRetry={reloadStored}
          >
            {(d) => <PortfolioReportView d={d} />}
          </ResourceView>
        </section>
      )}
    </div>
  );
}
