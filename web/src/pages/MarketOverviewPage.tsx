import { api } from "../api/endpoints";
import { Panel, RiskView, KeyValues, EvidenceList } from "../components/Common";
import { ResourceView } from "../components/States";
import { TextStatus } from "../components/StatusBadge";
import { fmtDate, fmtNum, fmtPctUnits, fmtText, signClass } from "../format";
import { tr } from "../i18n";
import { useResource } from "../state/useResource";
import { useTopic } from "../state/ws";

export function MarketOverviewPage() {
  const [res, reload] = useResource(
    (signal) => api.marketOverview({}, { signal }),
    [],
  );
  const alert = useTopic("risk_alerts");
  return (
    <div className="page">
      <h1>{tr("市场概览", "Market Overview")}</h1>
      {alert && (
        <div className="notice notice-warn" data-testid="live-risk-alert">
          {tr("实时风险提醒", "Live risk alert at")} {fmtDate(alert.ts)}:{" "}
          {fmtText(alert.data)}
        </div>
      )}
      <ResourceView
        resource={res}
        what={tr("市场概览", "market overview")}
        onRetry={reload}
      >
        {(d) => (
          <div className="grid">
            <Panel title={tr("指数", "Indices")}>
              {d.indices.length === 0 ? (
                <p className="muted">
                  {tr("暂无指数数据", "No indices reported")}
                </p>
              ) : (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>{tr("代码", "Symbol")}</th>
                        <th className="num">{tr("收盘价", "Close")}</th>
                        <th className="num">{tr("涨跌幅", "Change")}</th>
                        <th>{tr("数据时间", "As of")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {d.indices.map((i) => (
                        <tr key={i.symbol}>
                          <td>{i.symbol}</td>
                          <td className="num">{fmtNum(i.close)}</td>
                          <td className={`num ${signClass(i.change_pct)}`}>
                            {fmtPctUnits(i.change_pct)}
                          </td>
                          <td>{fmtDate(i.as_of)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Panel>
            <Panel title={tr("市场状态", "Regime")}>
              {d.regime ? (
                <>
                  <KeyValues
                    items={[
                      [tr("主要", "Primary"), fmtText(d.regime.primary)],
                      [tr("可信度", "Confidence"), fmtNum(d.regime.confidence)],
                    ]}
                  />
                  <h3>{tr("次要", "Secondary")}</h3>
                  <EvidenceList items={d.regime.secondary} empty="—" />
                </>
              ) : (
                <p className="muted">—</p>
              )}
            </Panel>
            <Panel title={tr("市场风险", "Market risk")}>
              <RiskView risk={d.market_risk} />
            </Panel>
            <Panel title={tr("数据质量", "Data quality")}>
              {d.data_quality.length === 0 ? (
                <p className="muted">
                  {tr("暂无数据质量报告", "No data-quality reports")}
                </p>
              ) : (
                <ul className="plain">
                  {d.data_quality.map((q) => (
                    <li key={q.source}>
                      <TextStatus value={q.status} />{" "}
                      <strong>{q.source}</strong> {q.detail ?? ""}
                    </li>
                  ))}
                </ul>
              )}
            </Panel>
          </div>
        )}
      </ResourceView>
    </div>
  );
}
