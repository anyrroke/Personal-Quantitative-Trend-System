import type { RiskLevel, Status, Trust } from "../api/types";
import { tr } from "../i18n";

const LABELS: Record<Status, [string, string]> = {
  OK: ["正常", "OK"],
  PARTIAL: ["部分数据", "Partial"],
  STALE: ["数据过期", "Stale"],
  INSUFFICIENT_DATA: ["数据不足", "Insufficient data"],
  NOT_COMPARABLE: ["不可比", "Not comparable"],
  INVALID_INPUT: ["输入无效", "Invalid input"],
};
export const statusLabel = (s: Status): string => tr(...LABELS[s]);
/** @deprecated use statusLabel (language aware) */
export const STATUS_LABEL = new Proxy({} as Record<Status, string>, {
  get: (_t, k: string) => (k in LABELS ? statusLabel(k as Status) : undefined),
});

const STATUS_TONE: Record<Status, string> = {
  OK: "good",
  PARTIAL: "warn",
  STALE: "warn",
  INSUFFICIENT_DATA: "muted",
  NOT_COMPARABLE: "muted",
  INVALID_INPUT: "bad",
};

export type BadgeValue = Status | "UNVERIFIED";

export function StatusBadge({ status }: { status: BadgeValue }) {
  if (status === "UNVERIFIED") {
    return (
      <span
        className="badge tone-bad"
        data-status="UNVERIFIED"
        title={tr("输入未经独立复核", "Inputs not independently verified")}
      >
        {tr("未复核", "Unverified")}
      </span>
    );
  }
  return (
    <span className={`badge tone-${STATUS_TONE[status]}`} data-status={status}>
      {statusLabel(status)}
    </span>
  );
}

export function TrustBadge({ trust }: { trust: Trust }) {
  return trust === "UNVERIFIED" ? (
    <StatusBadge status="UNVERIFIED" />
  ) : (
    <span className="badge tone-good" data-trust="VERIFIED">
      {tr("已复核", "Verified")}
    </span>
  );
}

const RISK_TONE: Record<RiskLevel, string> = {
  R0: "good",
  R1: "good",
  R2: "warn",
  R3: "bad",
  R4: "bad",
};

export function RiskBadge({ level }: { level: RiskLevel | null | undefined }) {
  if (!level)
    return (
      <span className="badge tone-muted" data-risk="none">
        —
      </span>
    );
  return (
    <span
      className={`badge tone-${RISK_TONE[level] ?? "muted"}`}
      data-risk={level}
    >
      {level}
    </span>
  );
}

/** Free-text status strings coming from lower layers (e.g. position.status). */
export function TextStatus({ value }: { value: string | null | undefined }) {
  if (!value) return <span className="badge tone-muted">—</span>;
  const tone =
    value === "OK"
      ? "good"
      : /FAIL|BREACH|INVALID|ERROR/.test(value)
        ? "bad"
        : "warn";
  return <span className={`badge tone-${tone}`}>{value}</span>;
}
