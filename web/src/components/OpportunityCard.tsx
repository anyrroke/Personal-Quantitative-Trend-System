import type { Opportunity } from "../api/types";
import { fmtDate, fmtNum } from "../format";
import { tr } from "../i18n";
import { EvidenceList, KeyValues } from "./Common";
import { TextStatus } from "./StatusBadge";

export function OpportunityCard({ o }: { o: Opportunity }) {
  const expired =
    o.expires_at !== null && Date.parse(o.expires_at) < Date.now();
  return (
    <article className="card" data-testid="opportunity">
      <header>
        <strong>
          {o.symbol ? `${o.symbol} · ` : ""}
          {o.type}
        </strong>{" "}
        <TextStatus value={o.status} />
        {expired && (
          <span className="badge tone-muted">{tr("已过期", "Expired")}</span>
        )}
      </header>
      <KeyValues
        items={[
          [tr("信号时间", "Signal time"), fmtDate(o.generated_at)],
          [tr("过期时间", "Expires"), fmtDate(o.expires_at)],
          [tr("动量评分", "Momentum score"), fmtNum(o.momentum_score)],
          [
            tr("买入安全度评分", "Entry safety score"),
            fmtNum(o.entry_safety_score),
          ],
          [
            tr("观察价格区间", "Watch zone"),
            o.watch_zone
              ? `${fmtNum(o.watch_zone[0])} – ${fmtNum(o.watch_zone[1])}`
              : "—",
          ],
        ]}
      />
      <div className="evidence-cols">
        <div>
          <h3>{tr("看多依据", "Bull evidence")}</h3>
          <EvidenceList items={o.bull_evidence} />
        </div>
        <div>
          <h3>{tr("风险 / 反面依据", "Risk / counter-evidence")}</h3>
          <EvidenceList items={o.risk_evidence} />
        </div>
        <div>
          <h3>{tr("失效条件", "Invalidation conditions")}</h3>
          <EvidenceList items={o.invalidation} />
        </div>
      </div>
    </article>
  );
}
