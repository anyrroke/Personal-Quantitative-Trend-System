import type { Meta } from "../api/types";
import { fmtDate } from "../format";
import { tr } from "../i18n";
import { FlagList } from "./FlagList";
import { StatusBadge, TrustBadge } from "./StatusBadge";

const CALIBRATION = (): Record<string, string> => ({
  UNVALIDATED: tr("未校准", "Not calibrated"),
  VALIDATED: tr("已校准", "Calibrated"),
  CALIBRATED: tr("已校准", "Calibrated"),
  NOT_APPLICABLE: tr("不适用", "N/A"),
});

/** Provenance strip shown with every server result. */
export function MetaBar({ meta }: { meta: Meta }) {
  return (
    <dl
      className="metabar"
      aria-label={tr("数据来源与状态", "Data provenance")}
    >
      <div>
        <dt>{tr("状态", "Status")}</dt>
        <dd>
          <StatusBadge status={meta.status} />
        </dd>
      </div>
      <div>
        <dt>{tr("可信度", "Trust")}</dt>
        <dd>
          <TrustBadge trust={meta.trust} />
        </dd>
      </div>
      <div>
        <dt>{tr("校准", "Calibration")}</dt>
        <dd>
          <span
            className="badge tone-muted"
            data-calibration={meta.calibration}
            title={meta.calibration}
          >
            {CALIBRATION()[meta.calibration] ?? meta.calibration}
          </span>
        </dd>
      </div>
      <div>
        <dt>{tr("数据来源", "Sources")}</dt>
        <dd data-testid="meta-sources">
          {meta.sources.length > 0 ? meta.sources.join(", ") : "—"}
        </dd>
      </div>
      <div>
        <dt>{tr("数据时间", "As of")}</dt>
        <dd data-testid="meta-as-of">{fmtDate(meta.as_of)}</dd>
      </div>
      <div>
        <dt>{tr("可得时间", "Known at")}</dt>
        <dd data-testid="meta-known-at">{fmtDate(meta.known_at)}</dd>
      </div>
      <div className="metabar-wide">
        <dt>{tr("标记", "Flags")}</dt>
        <dd data-testid="meta-flags">
          <FlagList flags={meta.flags} />
        </dd>
      </div>
      {meta.errors.length > 0 && (
        <div className="metabar-wide">
          <dt>{tr("错误", "Errors")}</dt>
          <dd>{meta.errors.join("; ")}</dd>
        </div>
      )}
    </dl>
  );
}
