import { useState, type FormEvent } from "react";
import { api } from "../api/endpoints";
import type { BacktestRequest } from "../api/types";
import { LineChart } from "../components/charts/LineChart";
import {
  EvidenceList,
  KeyValues,
  ObjectView,
  Panel,
} from "../components/Common";
import { ResourceView, ErrorView } from "../components/States";
import { TextStatus } from "../components/StatusBadge";
import { fmtInt, fmtNum, fmtRatio, fmtText } from "../format";
import { navigate } from "../state/router";
import { useMutation, useResource } from "../state/useResource";
import { tr } from "../i18n";

function parseJsonObject(text: string, field: string): Record<string, unknown> {
  let v: unknown;
  try {
    v = JSON.parse(text);
  } catch {
    throw new Error(
      tr(`${field}不是有效的 JSON`, `${field} is not valid JSON`),
    );
  }
  if (typeof v !== "object" || v === null || Array.isArray(v))
    throw new Error(
      tr(`${field}必须是 JSON 对象`, `${field} must be a JSON object`),
    );
  return v as Record<string, unknown>;
}

export function BacktestPage({ runId }: { runId: string | null }) {
  const [strategy, setStrategy] = useState("{}");
  const [costs, setCosts] = useState("");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const [submitted, submit] = useMutation((body: BacktestRequest) =>
    api.submitBacktest(body),
  );
  const key = runId ?? "";
  const [result, reload] = useResource(
    (signal) => api.backtest(key, { signal }),
    [key],
    runId !== null,
  );

  async function onSubmit(e: FormEvent): Promise<void> {
    e.preventDefault();
    setFormError(null);
    let body: BacktestRequest;
    try {
      body = {
        strategy: parseJsonObject(strategy, tr("策略", "Strategy")),
        start,
        end,
      };
      if (costs.trim())
        body.costs = parseJsonObject(costs, tr("交易成本", "Costs"));
    } catch (err) {
      setFormError(
        err instanceof Error ? err.message : tr("表单填写有误", "Invalid form"),
      );
      return;
    }
    const env = await submit(body);
    const id = env?.data?.run_id;
    if (id) navigate("backtest", id);
  }

  return (
    <div className="page">
      <h1>{tr("回测", "Backtesting")}</h1>
      <div className="grid">
        <Panel title={tr("新建回测", "New backtest")}>
          <form
            className="form"
            onSubmit={onSubmit}
            aria-label={tr("回测表单", "Backtest form")}
          >
            <label>
              {tr("策略（JSON）", "Strategy (JSON)")}
              <textarea
                rows={4}
                value={strategy}
                onChange={(e) => setStrategy(e.target.value)}
              />
            </label>
            <div className="row">
              <label>
                {tr("开始日期", "Start")}
                <input
                  type="date"
                  value={start}
                  onChange={(e) => setStart(e.target.value)}
                  required
                />
              </label>
              <label>
                {tr("结束日期", "End")}
                <input
                  type="date"
                  value={end}
                  onChange={(e) => setEnd(e.target.value)}
                  required
                />
              </label>
            </div>
            <label>
              {tr("交易成本（JSON，可选）", "Costs (JSON, optional)")}
              <textarea
                rows={2}
                value={costs}
                onChange={(e) => setCosts(e.target.value)}
              />
            </label>
            <button type="submit" disabled={submitted.kind === "loading"}>
              {tr("运行回测", "Run backtest")}
            </button>
            {formError && (
              <p className="error-text" role="alert">
                {formError}
              </p>
            )}
            {submitted.kind === "error" && (
              <ErrorView error={submitted.error} />
            )}
            {submitted.kind === "ok" && (
              <p className="small">
                {tr(
                  `已提交：任务 ${fmtText(submitted.envelope.data?.run_id)} · 状态 ${fmtText(submitted.envelope.data?.status)} · 元信息 ${submitted.envelope.meta.status}`,
                  `Submitted: run ${fmtText(submitted.envelope.data?.run_id)} · status ${fmtText(submitted.envelope.data?.status)} · meta ${submitted.envelope.meta.status}`,
                )}
              </p>
            )}
          </form>
        </Panel>
        {runId && (
          <Panel
            title={tr(`回测任务 ${runId}`, `Run ${runId}`)}
            className="span-2"
          >
            <button type="button" onClick={reload}>
              {tr("刷新", "Refresh")}
            </button>
            <ResourceView
              resource={result}
              what={tr("回测结果", "backtest result")}
              onRetry={reload}
            >
              {(d) => (
                <>
                  <div className="grid">
                    <div>
                      <LineChart
                        title={tr("净值", "Equity")}
                        points={d.equity.map((p) => ({
                          label: p.date,
                          value: p.value,
                        }))}
                      />
                    </div>
                    <div>
                      <LineChart
                        title={tr("回撤", "Drawdown")}
                        area
                        tone="bad"
                        valueFormat={(v) => fmtRatio(v)}
                        points={d.drawdown.map((p) => ({
                          label: p.date,
                          value: p.value,
                        }))}
                      />
                    </div>
                  </div>
                  <h3>{tr("指标", "Metrics")}</h3>
                  <KeyValues
                    items={[
                      [
                        tr("年化收益率（CAGR）", "CAGR"),
                        fmtRatio(d.metrics.cagr),
                      ],
                      [
                        tr("波动率", "Volatility"),
                        fmtRatio(d.metrics.volatility),
                      ],
                      [tr("夏普比率", "Sharpe"), fmtNum(d.metrics.sharpe)],
                      [
                        tr("最大回撤", "Max drawdown"),
                        fmtRatio(d.metrics.max_drawdown),
                      ],
                      [tr("胜率", "Win rate"), fmtRatio(d.metrics.win_rate)],
                      [tr("交易次数", "Trades"), fmtInt(d.metrics.trades)],
                    ]}
                  />
                  <h3>{tr("警告", "Warnings")}</h3>
                  <EvidenceList
                    items={d.warnings}
                    empty={tr("没有警告", "No warnings")}
                  />
                  <h3>{tr("样本外检验", "Out-of-sample")}</h3>
                  {d.out_of_sample ? (
                    <ObjectView value={d.out_of_sample} />
                  ) : (
                    <p className="muted">
                      {tr(
                        "没有样本外检验结果",
                        "No out-of-sample evaluation reported",
                      )}
                    </p>
                  )}
                  <h3>{tr("参数", "Parameters")}</h3>
                  <ObjectView value={d.parameters} />
                  <h3>{tr("交易记录", "Trades")}</h3>
                  <TradesTable trades={d.trades} />
                </>
              )}
            </ResourceView>
          </Panel>
        )}
      </div>
    </div>
  );
}

function TradesTable({ trades }: { trades: Record<string, unknown>[] }) {
  if (trades.length === 0)
    return <p className="muted">{tr("没有交易", "No trades")}</p>;
  const cols = [...new Set(trades.flatMap((t) => Object.keys(t)))];
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            {cols.map((c) => (
              <th key={c}>{c}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {trades.map((t, i) => (
            <tr key={i}>
              {cols.map((c) => (
                <td key={c}>
                  {c === "status" ? (
                    <TextStatus value={fmtText(t[c])} />
                  ) : (
                    fmtText(t[c])
                  )}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
