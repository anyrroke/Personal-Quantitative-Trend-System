import { api } from "../api/endpoints";
import { Panel } from "../components/Common";
import { ResourceView } from "../components/States";
import { fmtDate, fmtNum } from "../format";
import { tr } from "../i18n";
import { useAutoRefresh, useResource } from "../state/useResource";

/** MI-5B Pre-News Monitor: observable anomalies per event cluster. Never a claim that news is
 * known, leaked, confirmed or imminent (the disclaimer is always shown). */
export function PreNewsPage() {
  const [res, reload] = useResource((signal) => api.prenews({ signal }), []);
  useAutoRefresh(reload, 60_000);
  return (
    <div className="page">
      <h1>{tr("消息前异动监控", "Pre-News Monitor")}</h1>
      <ResourceView
        resource={res}
        what={tr("消息前异动监控", "pre-news monitor")}
        onRetry={reload}
      >
        {(v) =>
          !v ? null : (
            <>
              <div
                className="notice notice-warn"
                data-testid="prenews-disclaimer"
              >
                {v.disclaimer}
              </div>
              <p className="small muted">
                {tr(
                  `规则 ${v.rule_version} · 评估时间 ${fmtDate(v.as_of)} · 轮询间隔（秒）：`,
                  `rule ${v.rule_version} · evaluated ${fmtDate(v.as_of)} · polling (s): `,
                )}
                {Object.entries(v.monitoring_interval_s)
                  .map(([k, s]) => `${k} ${s}`)
                  .join(", ")}
              </p>
              {v.clusters.map((c) => (
                <Panel
                  key={c.event_key}
                  title={`${c.event_key} — ${c.level_text}`}
                >
                  <p data-testid="prenews-level">
                    {tr(
                      `证据分 ${fmtNum(c.evidence)} · 信号类别 ${c.families.join(", ") || "—"}`,
                      `Evidence ${fmtNum(c.evidence)} · families ${c.families.join(", ") || "—"}`,
                    )}
                  </p>
                  <ul>
                    {c.reasons.map((r) => (
                      <li key={r}>{r}</li>
                    ))}
                  </ul>
                  {c.alert && (
                    <pre className="small" data-testid="prenews-alert">
                      {c.alert.text}
                    </pre>
                  )}
                  {c.groups.length > 0 && (
                    <div className="table-wrap">
                      <table aria-label={tr("信号", "Signals")}>
                        <thead>
                          <tr>
                            <th>{tr("类别", "Family")}</th>
                            <th>{tr("信号", "Signal")}</th>
                            <th className="num">{tr("证据分", "Evidence")}</th>
                            <th>{tr("来源", "Source")}</th>
                            <th>{tr("观测时间", "Observed")}</th>
                            <th>{tr("获知时间", "Known")}</th>
                            <th>{tr("标记", "Flags")}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {c.groups.map((g) => (
                            <tr key={g.group}>
                              <td>{g.family}</td>
                              <td className="small">{g.text}</td>
                              <td className="num">{fmtNum(g.evidence)}</td>
                              <td>{g.source}</td>
                              <td>{fmtDate(g.observed_at)}</td>
                              <td>{fmtDate(g.known_at)}</td>
                              <td className="small">
                                {g.flags.join(", ") || "—"}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                  <h3>
                    {tr(
                      "Kalshi（价格隐含概率，不是预测）",
                      "Kalshi (price-implied, not forecasts)",
                    )}
                  </h3>
                  <div className="table-wrap">
                    <table aria-label={tr("Kalshi 市场", "Kalshi markets")}>
                      <thead>
                        <tr>
                          <th>{tr("市场", "Market")}</th>
                          <th>{tr("结果", "Outcome")}</th>
                          <th className="num">{tr("中间价", "Mid")}</th>
                          <th className="num">
                            {tr("1 小时变化", "1h change")}
                          </th>
                          <th>{tr("截至", "As of")}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {c.kalshi.map((k) => (
                          <tr key={k.ticker}>
                            <td className="small">{k.ticker}</td>
                            <td>{k.outcome ?? "—"}</td>
                            <td className="num">{fmtNum(k.mid)}</td>
                            <td className="num">
                              {k.change_1h === null ? "—" : fmtNum(k.change_1h)}
                            </td>
                            <td>{fmtDate(k.as_of)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <h3>{tr("局限性", "Limitations")}</h3>
                  <ul className="small">
                    {c.notes.map((n) => (
                      <li key={n}>{n}</li>
                    ))}
                  </ul>
                </Panel>
              ))}
            </>
          )
        }
      </ResourceView>
    </div>
  );
}
