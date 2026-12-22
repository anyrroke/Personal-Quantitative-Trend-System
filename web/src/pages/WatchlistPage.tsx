import { useState } from "react";
import { api } from "../api/endpoints";
import { Panel } from "../components/Common";
import { ResourceView } from "../components/States";
import { RiskBadge, TextStatus } from "../components/StatusBadge";
import { fmtDate, fmtNum, fmtPctUnits, signClass } from "../format";
import { tr } from "../i18n";
import { href, navigate } from "../state/router";
import { useResource } from "../state/useResource";
import { useTopic } from "../state/ws";

export function WatchlistPage({ id }: { id: string | null }) {
  const [lists, reloadLists] = useResource(
    (signal) => api.watchlists({}, { signal }),
    [],
  );
  const firstId =
    lists.kind === "ok" ? (lists.envelope.data?.[0]?.id ?? null) : null;
  const activeId = id ?? firstId;
  const [cursor, setCursor] = useState<string | null>(null);
  const [detail, reloadDetail] = useResource(
    (signal) => api.watchlist(activeId ?? "", { cursor }, { signal }),
    [activeId, cursor],
    activeId !== null,
  );
  const live = useTopic(activeId ? `watchlist:${activeId}` : null);

  return (
    <div className="page">
      <h1>{tr("自选列表", "Watchlist")}</h1>
      <ResourceView
        resource={lists}
        what={tr("自选列表", "watchlists")}
        onRetry={reloadLists}
      >
        {(ls) => (
          <div
            className="chips"
            role="tablist"
            aria-label={tr("自选列表", "Watchlists")}
          >
            {ls.map((w) => (
              <button
                key={w.id}
                type="button"
                role="tab"
                aria-selected={w.id === activeId}
                className={w.id === activeId ? "chip active" : "chip"}
                onClick={() => {
                  setCursor(null);
                  navigate("watchlist", w.id);
                }}
              >
                {w.name} <span className="muted">({w.size ?? "—"})</span>
              </button>
            ))}
          </div>
        )}
      </ResourceView>
      {activeId && (
        <Panel title={tr("股票", "Instruments")}>
          {live && (
            <p className="small muted" data-testid="watchlist-live">
              {tr(
                `收到实时更新 ${fmtDate(live.ts)}，刷新页面可查看服务器最新数据。`,
                `Live update received ${fmtDate(live.ts)} — reload to see server values.`,
              )}
            </p>
          )}
          <ResourceView
            resource={detail}
            what={tr("自选股票", "watchlist rows")}
            onRetry={reloadDetail}
          >
            {(d, env) => (
              <>
                {d.rows.length === 0 ? (
                  <p className="muted">
                    {tr(
                      "这个自选列表还没有股票。",
                      "This watchlist has no rows.",
                    )}
                  </p>
                ) : (
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>{tr("代码", "Symbol")}</th>
                          <th className="num">{tr("最新价", "Last")}</th>
                          <th className="num">{tr("涨跌幅", "Change")}</th>
                          <th className="num">{tr("动量", "Momentum")}</th>
                          <th className="num">
                            {tr("买入安全度", "Entry safety")}
                          </th>
                          <th>{tr("风险", "Risk")}</th>
                          <th>{tr("状态", "Status")}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {d.rows.map((r) => (
                          <tr key={r.instrument_id}>
                            <td>
                              <a
                                href={href("research", String(r.instrument_id))}
                              >
                                {r.symbol}
                              </a>
                            </td>
                            <td className="num">{fmtNum(r.last)}</td>
                            <td className={`num ${signClass(r.change_pct)}`}>
                              {fmtPctUnits(r.change_pct)}
                            </td>
                            <td className="num">{fmtNum(r.momentum)}</td>
                            <td className="num">{fmtNum(r.entry_safety)}</td>
                            <td>
                              <RiskBadge level={r.risk_level} />
                            </td>
                            <td>
                              <TextStatus value={r.status} />
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
                {env.page?.next_cursor && (
                  <button
                    type="button"
                    onClick={() => setCursor(env.page?.next_cursor ?? null)}
                  >
                    {tr("下一页", "Next page")}
                  </button>
                )}
              </>
            )}
          </ResourceView>
        </Panel>
      )}
    </div>
  );
}
