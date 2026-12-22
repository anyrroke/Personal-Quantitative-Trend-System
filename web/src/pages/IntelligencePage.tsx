import { useEffect, useState } from "react";
import { api } from "../api/endpoints";
import type { WsEvent } from "../api/ws";
import {
  EvidenceList,
  ObjectView,
  Panel,
  RiskView,
} from "../components/Common";
import { InstrumentPicker } from "../components/InstrumentPicker";
import { OpportunityCard } from "../components/OpportunityCard";
import { ResourceView } from "../components/States";
import { fmtDate, fmtText } from "../format";
import { tr } from "../i18n";
import { useResource } from "../state/useResource";
import { useTopic } from "../state/ws";

const MAX_LIVE = 20;

function AlertCard({ alert }: { alert: Record<string, unknown> }) {
  const { title, message, level, generated_at, expires_at, ...rest } = alert;
  return (
    <article className="card" data-testid="alert">
      <header>
        <strong>{fmtText(title ?? message ?? tr("提醒", "Alert"))}</strong>{" "}
        {level !== undefined && (
          <span className="badge tone-warn">{fmtText(level)}</span>
        )}
      </header>
      <p className="small">
        {tr("信号时间", "Signal time")}{" "}
        {fmtDate(typeof generated_at === "string" ? generated_at : null)} ·{" "}
        {tr("失效时间", "expires")}{" "}
        {fmtDate(typeof expires_at === "string" ? expires_at : null)}
      </p>
      {title !== undefined && message !== undefined && (
        <p>{fmtText(message)}</p>
      )}
      {Object.keys(rest).length > 0 && <ObjectView value={rest} />}
    </article>
  );
}

export function IntelligencePage({ id }: { id: string | null }) {
  const [feed, reloadFeed] = useResource(
    (signal) => api.intelligenceFeed({}, { signal }),
    [],
  );
  const key = id ?? "";
  const [inst, reloadInst] = useResource(
    (signal) => api.instrumentIntelligence(key, {}, { signal }),
    [key],
    id !== null,
  );
  const live = useTopic("risk_alerts");
  const [liveAlerts, setLiveAlerts] = useState<WsEvent[]>([]);
  useEffect(() => {
    if (live) setLiveAlerts((prev) => [live, ...prev].slice(0, MAX_LIVE));
  }, [live]);

  return (
    <div className="page">
      <h1>{tr("情报中心", "Intelligence Center")}</h1>
      <div className="grid">
        <Panel title={tr("实时风险提醒", "Live risk alerts")}>
          {liveAlerts.length === 0 ? (
            <p className="muted">
              {tr(
                "本次会话尚未收到实时提醒。",
                "No live alerts received this session.",
              )}
            </p>
          ) : (
            <ul className="plain">
              {liveAlerts.map((a, i) => (
                <li key={`${a.ts}-${i}`}>
                  <span className="small">{fmtDate(a.ts)}</span>{" "}
                  {fmtText(a.data)}
                </li>
              ))}
            </ul>
          )}
        </Panel>
        <Panel
          title={tr("提醒与机会", "Alerts & opportunities")}
          className="span-2"
        >
          <ResourceView
            resource={feed}
            what={tr("情报流", "intelligence feed")}
            onRetry={reloadFeed}
          >
            {(d) => (
              <>
                <h3>{tr("提醒", "Alerts")}</h3>
                {d.alerts.length === 0 ? (
                  <p className="muted">{tr("暂无提醒", "No alerts")}</p>
                ) : (
                  d.alerts.map((a, i) => <AlertCard key={i} alert={a} />)
                )}
                <h3>{tr("机会", "Opportunities")}</h3>
                {d.opportunities.length === 0 ? (
                  <p className="muted">{tr("暂无机会", "No opportunities")}</p>
                ) : (
                  d.opportunities.map((o, i) => (
                    <OpportunityCard key={i} o={o} />
                  ))
                )}
              </>
            )}
          </ResourceView>
        </Panel>
        <Panel
          title={tr("个股新闻与反向证据", "Instrument news & counter-evidence")}
          className="span-2"
        >
          <InstrumentPicker page="intelligence" current={id} />
          <ResourceView
            resource={inst}
            what={tr("个股情报", "instrument intelligence")}
            onRetry={reloadInst}
          >
            {(d) => (
              <>
                <h3>{tr("反向证据", "Counter-evidence")}</h3>
                <EvidenceList
                  items={d.opportunities.flatMap((o) => o.risk_evidence)}
                  empty={tr(
                    "机会中没有反向证据",
                    "No counter-evidence in opportunities",
                  )}
                />
                <h3>{tr("个股风险", "Stock risk")}</h3>
                <RiskView risk={d.stock_risk} />
                <h3>{tr("新闻", "News")}</h3>
                {d.news.length === 0 ? (
                  <p className="muted">{tr("暂无新闻", "No news")}</p>
                ) : (
                  <ul className="plain">
                    {d.news.map((n, i) => (
                      <li key={i}>
                        <span className="small">{fmtDate(n.published_at)}</span>{" "}
                        {n.title}{" "}
                        <span className="badge tone-muted">
                          {fmtText(n.classification)}
                        </span>{" "}
                        <span className="badge tone-muted">
                          {fmtText(n.direction)}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </>
            )}
          </ResourceView>
        </Panel>
      </div>
    </div>
  );
}
