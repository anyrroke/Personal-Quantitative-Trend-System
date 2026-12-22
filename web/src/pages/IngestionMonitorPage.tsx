import { api } from "../api/endpoints";
import type { IngestionMonitoring, IngestionProviderRow } from "../api/types";
import { Panel } from "../components/Common";
import { ResourceView } from "../components/States";
import { TextStatus } from "../components/StatusBadge";
import { fmtDate, fmtInt, fmtNum, fmtText } from "../format";
import { tr } from "../i18n";
import { useAutoRefresh, useResource } from "../state/useResource";
import { DataSourcesPanel } from "./LiveDataPages";

/** Every condition the server can report, kept apart on screen (never merged into "error").
 * Each entry is [Chinese, English], resolved with tr() at render time. */
export const CONDITION_LABEL: Record<string, [string, string]> = {
  NO_SOURCE: ["未配置数据源", "No data source configured"],
  NEVER_FETCHED: ["从未获取过数据", "Never fetched"],
  UNAUTHORIZED: [
    "未授权（凭证 / 数据权限）",
    "Not authorized (credentials / entitlement)",
  ],
  CONNECTION_FAILED: ["连接失败", "Connection failed"],
  RATE_LIMITED: ["请求频率受限", "Rate limited"],
  DATA_FORMAT_ERROR: ["数据格式异常", "Unexpected data format"],
  NO_DATA_RETURNED: ["未返回数据", "No data returned"],
  DELAYED: ["延迟行情", "Delayed quotes"],
  FROZEN: ["冻结行情", "Frozen quotes"],
  FEED_UNKNOWN: ["行情类型未知（非实时）", "Feed type unknown (not real time)"],
  EVENT_TIME_UNKNOWN: ["事件时间未知", "Event time unknown"],
  STALE_DATA: ["数据过期", "Stale data"],
  BAD_QUALITY: ["数据质量检查未通过", "Data quality failed"],
  HIGH_LATENCY: ["数据延迟过高", "High data latency"],
  INCOMPLETE: [
    "不完整（部分品种获取失败）",
    "Incomplete (some instruments failed)",
  ],
};

export function conditionLabel(c: string): string {
  const l = CONDITION_LABEL[c];
  return l ? tr(l[0], l[1]) : c;
}

function ProviderTable({ rows }: { rows: IngestionProviderRow[] }) {
  return (
    <div className="table-wrap">
      <table aria-label={tr("数据源", "Providers")}>
        <thead>
          <tr>
            <th>{tr("数据源", "Provider")}</th>
            <th>{tr("状态", "Status")}</th>
            <th>{tr("行情类型", "Feed")}</th>
            <th>{tr("最近成功", "Last success")}</th>
            <th>{tr("最近事件", "Last event")}</th>
            <th className="num">{tr("延迟（秒）", "Latency (s)")}</th>
            <th className="num">{tr("连续失败", "Failures")}</th>
            <th>{tr("最近错误", "Last error")}</th>
            <th>{tr("任务", "Task")}</th>
            <th>{tr("质量", "Quality")}</th>
            <th>{tr("状况", "Conditions")}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.provider} data-testid={`provider-${r.provider}`}>
              <td>{r.provider}</td>
              <td>
                <TextStatus value={r.status} />
              </td>
              <td>{fmtText(r.feed_type)}</td>
              <td>{fmtDate(r.last_success)}</td>
              <td>{fmtDate(r.last_event_time)}</td>
              <td className="num">{fmtNum(r.data_latency_s, 1)}</td>
              <td className="num">{fmtInt(r.consecutive_failures)}</td>
              <td>{fmtText(r.last_error)}</td>
              <td>{fmtText(r.task_state)}</td>
              <td>{fmtText(r.data_quality)}</td>
              <td>
                {r.conditions.length === 0 ? (
                  "—"
                ) : (
                  <ul className="conditions">
                    {r.conditions.map((c) => (
                      <li key={c} data-condition={c}>
                        {conditionLabel(c)}
                      </li>
                    ))}
                  </ul>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function IngestionView({ d }: { d: IngestionMonitoring }) {
  if (!d.configured || d.providers.length === 0) {
    return (
      <div className="notice notice-info" data-testid="no-source">
        {tr(
          `INSUFFICIENT_DATA（数据不足）— ${conditionLabel("NO_SOURCE")}。目前不采集任何行情数据，也不会把任何数据源显示为正常。`,
          `INSUFFICIENT_DATA — ${conditionLabel("NO_SOURCE")}. No market data is collected and no provider status is shown as healthy.`,
        )}
      </div>
    );
  }
  return (
    <>
      {d.synthetic && (
        <div className="notice notice-warn" data-testid="fake-feed">
          {tr(
            "模拟测试数据源 — 不是真实行情数据。",
            "Fake test providers — not real market data.",
          )}
        </div>
      )}
      <Panel
        title={tr(
          `数据源（总体状态 ${d.overall}）`,
          `Providers (overall ${d.overall})`,
        )}
      >
        <ProviderTable rows={d.providers} />
      </Panel>
      <p className="muted">
        {tr(
          `状态只保存在内存中（${d.durability}），服务重启后会丢失。`,
          `State is held in memory (${d.durability}); it is lost on restart.`,
        )}
      </p>
    </>
  );
}

export function IngestionMonitorPage() {
  const [res, reload] = useResource(
    (signal) => api.ingestionMonitoring({ signal }),
    [],
  );
  useAutoRefresh(reload, 30_000);
  return (
    <div className="page">
      <h1>{tr("数据采集", "Data Ingestion")}</h1>
      <ResourceView
        resource={res}
        what={tr("采集监控", "ingestion monitoring")}
        onRetry={reload}
      >
        {(d) => <IngestionView d={d} />}
      </ResourceView>
      <DataSourcesPanel />
    </div>
  );
}
