import type { ReactNode } from "react";
import type { RiskAssessment } from "../api/types";
import { fmtText } from "../format";
import { tr } from "../i18n";
import { RiskBadge } from "./StatusBadge";

export function Panel({
  title,
  children,
  className = "",
}: {
  title: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`panel ${className}`} aria-label={title}>
      <h2>{title}</h2>
      {children}
    </section>
  );
}

export function KeyValues({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="kv">
      {items.map(([k, v]) => (
        <div key={k}>
          <dt>{k}</dt>
          <dd>{v}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Renders a server object as key/value pairs without interpreting it. */
export function ObjectView({
  value,
}: {
  value: Record<string, unknown> | null | undefined;
}) {
  if (!value || Object.keys(value).length === 0)
    return <p className="muted">—</p>;
  return (
    <KeyValues items={Object.entries(value).map(([k, v]) => [k, fmtText(v)])} />
  );
}

export function EvidenceList({
  items,
  empty = tr("暂无", "None reported"),
}: {
  items: unknown[] | null | undefined;
  empty?: string;
}) {
  if (!items || items.length === 0) return <p className="muted">{empty}</p>;
  return (
    <ul className="evidence">
      {items.map((e, i) => (
        <li key={i}>{fmtText(e)}</li>
      ))}
    </ul>
  );
}

export function RiskView({
  risk,
}: {
  risk: RiskAssessment | null | undefined;
}) {
  if (!risk) return <p className="muted">—</p>;
  return (
    <>
      <KeyValues
        items={[
          [tr("风险等级", "Level"), <RiskBadge level={risk.level} />],
          [tr("预判", "Anticipation"), fmtText(risk.anticipation)],
          [tr("确认", "Confirmation"), fmtText(risk.confirmation)],
          [tr("数据覆盖", "Coverage"), fmtText(risk.coverage)],
        ]}
      />
      <h3>{tr("依据", "Evidence")}</h3>
      <EvidenceList items={risk.evidence} />
      <h3>{tr("反面依据", "Counter-evidence")}</h3>
      <EvidenceList items={risk.counter_evidence} />
    </>
  );
}

export function SuggestionLabel() {
  return (
    <p className="suggestion-label" data-testid="suggestion-label">
      {tr(
        "仅为建议，不是交易指令。本页面不会下单、改单或撤单。",
        "Suggestion, not an order. Nothing here places, changes or cancels an order.",
      )}
    </p>
  );
}
