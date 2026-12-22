import { hintsApi, type HintCode, type HintOut } from "../api/hints";
import { fmtDate } from "../format";
import { useResource } from "../state/useResource";
import { Panel } from "./Common";
import { ResourceView } from "./States";
import { pick, tr } from "../i18n";

const TONE: Record<HintCode, string> = {
  BUY_WATCH: "good",
  LEAN_BUY: "good",
  NEUTRAL: "muted",
  LEAN_SELL: "bad",
  SELL_WATCH: "bad",
  INSUFFICIENT_DATA: "muted",
};
const componentLabels = (): Record<string, string> =>
  pick<Record<string, string>>(
    { V: "估值", M: "价格动量", O: "期权情绪", N: "新闻", R: "个股风险" },
    {
      V: "Valuation",
      M: "Price momentum",
      O: "Options sentiment",
      N: "News",
      R: "Stock risk",
    },
  );

function pct(x: number): string {
  return `${Math.round(x * 100)}%`;
}

export function HintBody({ d }: { d: HintOut }) {
  return (
    <div className="hint" data-testid="research-hint">
      <div className={`hint-head tone-${TONE[d.hint]}`}>
        <span className="hint-label">{d.hint_label}</span>
        <span className="hint-score">
          {d.score === null
            ? "—"
            : `${d.score > 0 ? "+" : ""}${d.score.toFixed(1)}`}
          <small>
            {tr(
              ` / 数据覆盖 ${pct(d.coverage)}`,
              ` / data coverage ${pct(d.coverage)}`,
            )}
          </small>
        </span>
      </div>
      <p className="hint-warning" role="note">
        {tr(
          `研究提示，未经回测验证（${d.status}），不是投资建议；平台不会下单。`,
          `Research hint, not verified by backtest (${d.status}); not investment advice. The platform never places orders.`,
        )}
      </p>

      {d.reasons.length > 0 && (
        <>
          <h3>{tr("主要原因", "Main reasons")}</h3>
          <ul>
            {d.reasons.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </>
      )}
      {d.blocked_by.length > 0 && (
        <>
          <h3>{tr("门槛", "Blocked by")}</h3>
          <ul>
            {d.blocked_by.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </>
      )}

      <h3>{tr("各项分量", "Components")}</h3>
      <table className="hint-table">
        <thead>
          <tr>
            <th>{tr("分量", "Component")}</th>
            <th>{tr("方向 x", "Direction x")}</th>
            <th>{tr("置信度", "Confidence")}</th>
            <th>{tr("权重", "Weight")}</th>
            <th>{tr("来源 / 时间", "Source / time")}</th>
          </tr>
        </thead>
        <tbody>
          {d.components.map((c) => (
            <tr key={c.name}>
              <td>{c.label}</td>
              <td className={c.x > 0 ? "pos" : c.x < 0 ? "neg" : ""}>
                {c.x.toFixed(2)}
              </td>
              <td>{c.confidence.toFixed(2)}</td>
              <td>{pct(c.weight)}</td>
              <td className="small">
                {c.source}
                {c.as_of ? ` · ${fmtDate(c.as_of)}` : ""}
              </td>
            </tr>
          ))}
          {d.missing_components.map((m) => (
            <tr key={`missing-${m}`} className="muted">
              <td>{componentLabels()[m] ?? m}</td>
              <td colSpan={4}>
                {tr("缺失", "Missing")}
                {m === "V"
                  ? tr(
                      "（Phase 6 复审通过前，估值不参与提示）",
                      " (valuation is left out of the hint until the Phase 6 review passes)",
                    )
                  : ""}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      {d.invalidation.length > 0 && (
        <>
          <h3>{tr("提示失效条件", "When this hint no longer holds")}</h3>
          <ul>
            {d.invalidation.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </>
      )}
      <p className="small muted">
        {tr("规则", "Rule")} {d.rule_version}
      </p>
    </div>
  );
}

/** Research hint for a seed id ("7") or an ad-hoc stock ("adhoc:AAPL"). */
export function HintCard({
  instrumentRef,
  className = "",
}: {
  instrumentRef: string;
  className?: string;
}) {
  const [res, reload] = useResource(
    (signal) => hintsApi.hint(instrumentRef, { signal }),
    [instrumentRef],
  );
  return (
    <Panel
      title={tr("买卖研究提示", "Buy/sell research hint")}
      className={className}
    >
      <ResourceView
        resource={res}
        what={tr("研究提示", "research hint")}
        onRetry={reload}
      >
        {(d) => <HintBody d={d} />}
      </ResourceView>
    </Panel>
  );
}
