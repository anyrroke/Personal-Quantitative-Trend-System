import { useState } from "react";
import { api } from "../api/endpoints";
import { Panel } from "../components/Common";
import { ResourceView } from "../components/States";
import { TextStatus } from "../components/StatusBadge";
import { fmtDate, fmtInt, fmtText } from "../format";
import { tr } from "../i18n";
import { useAutoRefresh, useResource } from "../state/useResource";

/** R9-10 Provider Monitor: every configured source's status as this server process sees it,
 * plus the free official data sets (Treasury / CFTC / World Bank / ECB / BLS / GDELT). */
export function ProviderMonitorPage() {
  const [src, reloadSrc] = useResource(
    (signal) => api.dataSources({ signal }),
    [],
  );
  const [off, reloadOff] = useResource(
    (signal) => api.officialData({ signal }),
    [],
  );
  const [health, reloadHealth] = useResource(
    (signal) => api.dataHealth({ signal }),
    [],
  );
  const [open, setOpen] = useState<string | null>(null);
  useAutoRefresh(reloadHealth, 60_000);
  useAutoRefresh(reloadSrc, 60_000);
  useAutoRefresh(reloadOff, 60_000);
  return (
    <div className="page">
      <h1>{tr("数据源监控", "Provider Monitor")}</h1>
      <Panel
        title={tr(
          "数据健康度（对照纽交所交易日历的缺失 K 线、数据新鲜度、主 / 备数据源）",
          "Data health (missing bars vs the NYSE calendar, freshness, primary / backup)",
        )}
      >
        <ResourceView
          resource={health}
          what={tr("数据健康度", "data health")}
          onRetry={reloadHealth}
        >
          {(h) =>
            !h ? null : (
              <>
                <p className="small" data-testid="failover">
                  {tr("日线主数据源：", "Daily bars primary: ")}
                  <strong>{h.failover?.primary ?? tr("无", "none")}</strong> (
                  {h.failover?.basis ?? "—"});
                  {tr(" 已跳过：", " skipped: ")}
                  {(h.failover?.skipped ?? [])
                    .map((x) => x.join(" "))
                    .join("; ") || "—"}
                  ;{tr(" 标记：", " flags: ")}
                  {(h.failover?.flags ?? []).join(", ") || "—"} ·{" "}
                  {tr("存储：", "store: ")}
                  {fmtText(h.market_store["mode"])}
                </p>
                <div className="table-wrap">
                  <table aria-label={tr("数据健康度", "Data health")}>
                    <thead>
                      <tr>
                        <th>{tr("代码", "Symbol")}</th>
                        <th>{tr("周期", "Interval")}</th>
                        <th>{tr("来源", "Source")}</th>
                        <th className="num">{tr("K 线数", "Bars")}</th>
                        <th className="num">{tr("缺失 %", "Missing %")}</th>
                        <th>{tr("最新 K 线", "Last bar")}</th>
                        <th className="num">
                          {tr("距今（分钟）", "Age (min)")}
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {h.series.map((r) => (
                        <tr key={`${r.symbol}-${r.interval}`}>
                          <td>{r.symbol}</td>
                          <td>{r.interval}</td>
                          <td>
                            {r.source} ({r.basis})
                          </td>
                          <td className="num">{fmtInt(r.bars)}</td>
                          <td className="num">
                            {r.missing_ratio === null
                              ? "—"
                              : (r.missing_ratio * 100).toFixed(1)}
                          </td>
                          <td>{fmtDate(r.last_bar_start)}</td>
                          <td className="num">
                            {r.age_s === null
                              ? "—"
                              : fmtInt(Math.round(r.age_s / 60))}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <p className="small muted">{h.quota_note}</p>
              </>
            )
          }
        </ResourceView>
      </Panel>
      <Panel
        title={tr(
          "所有已配置的数据源（逐个显示状态，从不合并）",
          "All configured sources (status per provider, never merged)",
        )}
      >
        <ResourceView
          resource={src}
          what={tr("数据源", "data sources")}
          onRetry={reloadSrc}
        >
          {(d) => (
            <div className="table-wrap">
              <table aria-label={tr("数据源状态", "Provider status")}>
                <thead>
                  <tr>
                    <th>{tr("数据源", "Provider")}</th>
                    <th>{tr("状态", "Status")}</th>
                    <th>{tr("健康度", "Health")}</th>
                    <th>{tr("采集", "Collection")}</th>
                    <th>{tr("详情", "Detail")}</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(d.sources)
                    .sort(([a], [b]) => a.localeCompare(b))
                    .map(([k, v]) => (
                      <tr key={k}>
                        <td>{k}</td>
                        <td>
                          <TextStatus value={v.status ?? "—"} />
                        </td>
                        <td>{fmtText(v.health)}</td>
                        <td>{fmtText(v.collection)}</td>
                        <td className="small">{fmtText(v.detail)}</td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
          )}
        </ResourceView>
      </Panel>
      <Panel title={tr("官方免费数据集", "Official free data sets")}>
        <ResourceView
          resource={off}
          what={tr("官方数据", "official data")}
          onRetry={reloadOff}
        >
          {(d) =>
            !d ? null : (
              <>
                <div className="table-wrap">
                  <table
                    aria-label={tr("官方数据状态", "Official data status")}
                  >
                    <thead>
                      <tr>
                        <th>{tr("数据源", "Provider")}</th>
                        <th>{tr("状态", "Status")}</th>
                        <th className="num">{tr("行数", "Rows")}</th>
                        <th>{tr("最近成功", "Last success")}</th>
                        <th className="num">
                          {tr("耗时（毫秒）", "Latency ms")}
                        </th>
                        <th className="num">{tr("连续失败", "Failures")}</th>
                        <th>{tr("过期", "Stale")}</th>
                        <th>{tr("详情", "Detail")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {Object.entries(d.providers).map(([k, s]) => (
                        <tr key={k}>
                          <td>
                            <button
                              className="linklike"
                              onClick={() => setOpen(open === k ? null : k)}
                            >
                              {k}
                            </button>
                          </td>
                          <td>
                            <TextStatus value={s.status} />
                          </td>
                          <td className="num">{fmtInt(s.rows)}</td>
                          <td>{fmtDate(s.last_success)}</td>
                          <td className="num">{fmtInt(s.latency_ms)}</td>
                          <td className="num">
                            {fmtInt(s.consecutive_failures)}
                          </td>
                          <td>{s.stale ? "STALE" : "—"}</td>
                          <td className="small">{s.detail || "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {open && (d.data[open]?.length ?? 0) > 0 && (
                  <div className="table-wrap" data-testid="official-rows">
                    <h3>
                      {tr(
                        `${open}：最新数据行（数值与数据源返回的完全一致）`,
                        `${open}: latest rows (values exactly as the provider returned them)`,
                      )}
                    </h3>
                    <table>
                      <thead>
                        <tr>
                          {Object.keys(d.data[open]![0]!).map((c) => (
                            <th key={c}>{c}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {d.data[open]!.slice(0, 30).map((r, i) => (
                          <tr key={i}>
                            {Object.values(r).map((v, j) => (
                              <td key={j} className="small">
                                {typeof v === "object" && v !== null
                                  ? JSON.stringify(v)
                                  : fmtText(v)}
                              </td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
                <p className="small muted">
                  {tr(
                    "这些返回结果中不含官方发布时间：日期是观测日 / 持仓日（例如 CFTC 报告日期对应周二的持仓，实际发布更晚）。",
                    "Official release times are not part of these responses: dates are observation / position dates (e.g. CFTC report date = Tuesday positions, published later).",
                  )}
                </p>
              </>
            )
          }
        </ResourceView>
      </Panel>
    </div>
  );
}
