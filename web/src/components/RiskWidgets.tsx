// Shared display pieces for the Phase 11 portfolio-risk and strategy-coordination pages.
// Display only: bars, heat cells and lines draw numbers the server computed; nothing here
// computes a risk metric. Missing values render as "—", never 0.
import { useEffect, useRef, type ReactNode } from "react";
import type { Resource } from "../state/useResource";
import { fmtNum, fmtRatio, MISSING } from "../format";
import { pick, tr } from "../i18n";

type N = number | null | undefined;
const finite = (v: unknown): v is number =>
  typeof v === "number" && Number.isFinite(v);

/** Horizontal bar for a fraction (0.25 = 25%); `max` is the full-width value. */
export function Bar({
  value,
  max = 1,
  label,
  tone,
}: {
  value: N;
  max?: number;
  label?: string;
  tone?: "pos" | "neg" | "warn";
}) {
  if (!finite(value)) return <span className="muted">{MISSING}</span>;
  const w = Math.min(100, (Math.abs(value) / (max || 1)) * 100);
  const t = tone ?? (value < 0 ? "neg" : "pos");
  return (
    <span className="pr-bar" title={label}>
      <i className={`pr-bar-fill pr-${t}`} style={{ width: `${w}%` }} />
      <b>{label ?? fmtRatio(value)}</b>
    </span>
  );
}

/** Correlation colour: red for +1, blue for -1, white for 0. */
export function heat(v: N): string {
  if (!finite(v)) return "transparent";
  const a = Math.min(1, Math.abs(v)) * 0.75;
  return v >= 0 ? `rgba(220,38,38,${a})` : `rgba(37,99,235,${a})`;
}

/** P&L colour for a stress / scenario cell (fraction of NAV, `scale` = full colour). */
export function pnlHeat(v: N, scale = 0.1): string {
  if (!finite(v)) return "transparent";
  const a = Math.min(1, Math.abs(v) / scale) * 0.7;
  return v < 0 ? `rgba(220,38,38,${a})` : `rgba(22,163,74,${a})`;
}

/** Small line chart (e.g. a drawdown path); y values are server-computed. */
export function Line({
  points,
  height = 120,
  label,
}: {
  points: { x: string; y: number }[];
  height?: number;
  label: string;
}) {
  if (points.length < 2) return <p className="muted">{MISSING}</p>;
  const W = 600;
  const ys = points.map((p) => p.y);
  const lo = Math.min(...ys, 0);
  const hi = Math.max(...ys, 0);
  const span = hi - lo || 1;
  const xy = points.map((p, i) => [
    (i / (points.length - 1)) * W,
    height - ((p.y - lo) / span) * (height - 10) - 5,
  ]);
  const zero = height - ((0 - lo) / span) * (height - 10) - 5;
  return (
    <figure className="pr-line" aria-label={label}>
      <svg viewBox={`0 0 ${W} ${height}`} role="img" aria-label={label}>
        <line x1={0} x2={W} y1={zero} y2={zero} className="pr-axis" />
        <polyline
          fill="none"
          strokeWidth={1.5}
          className="pr-path"
          points={xy
            .map(([x, y]) => `${x!.toFixed(1)},${y!.toFixed(1)}`)
            .join(" ")}
        />
      </svg>
      <figcaption className="muted small">
        {points[0]!.x} → {points[points.length - 1]!.x} · {tr("最低", "low")}{" "}
        {fmtRatio(lo)}
      </figcaption>
    </figure>
  );
}

export interface Col<T> {
  key: string;
  zh: string;
  en: string;
  num?: boolean;
  render: (row: T) => ReactNode;
}

export function Table<T>({
  rows,
  cols,
  testId,
  rowKey,
  onRow,
  empty,
}: {
  rows: T[];
  cols: Col<T>[];
  testId?: string;
  rowKey: (r: T, i: number) => string;
  onRow?: (r: T) => void;
  empty?: string;
}) {
  if (!rows.length)
    return <p className="muted">{empty ?? tr("没有数据", "No data")}</p>;
  return (
    <div className="table-wrap">
      <table data-testid={testId}>
        <thead>
          <tr>
            {cols.map((c) => (
              <th key={c.key} className={c.num ? "num" : undefined}>
                {pick(c.zh, c.en)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr
              key={rowKey(r, i)}
              className={onRow ? "clickable" : undefined}
              onClick={onRow ? () => onRow(r) : undefined}
            >
              {cols.map((c) => (
                <td key={c.key} className={c.num ? "num" : undefined}>
                  {c.render(r)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Tabs<K extends string>({
  tabs,
  tab,
  setTab,
  prefix,
  label,
}: {
  tabs: readonly (readonly [K, string, string])[];
  tab: K;
  setTab: (k: K) => void;
  prefix: string;
  label: string;
}) {
  return (
    <div className="model-tabs" role="tablist" aria-label={label}>
      {tabs.map(([k, zh, en]) => (
        <button
          key={k}
          type="button"
          role="tab"
          aria-selected={tab === k}
          className={tab === k ? "tab active" : "tab"}
          onClick={() => setTab(k)}
          data-testid={`${prefix}-tab-${k}`}
        >
          {pick(zh, en)}
        </button>
      ))}
    </div>
  );
}

const STATUS: Record<string, [string, string, string]> = {
  OK: ["正常", "OK", "pos"],
  PARTIAL: ["部分", "Partial", "warn"],
  INSUFFICIENT_DATA: ["数据不足", "Insufficient data", "warn"],
  BREACH: ["超限", "Breach", "neg"],
  NEAR: ["接近上限", "Near limit", "warn"],
  WITHIN: ["预算内", "Within", "pos"],
  UNKNOWN: ["未知", "Unknown", "warn"],
  INFEASIBLE: ["无可行解", "Infeasible", "neg"],
  NOT_CONVERGED: ["未收敛", "Not converged", "warn"],
  APPLIED: ["已应用", "Applied", "pos"],
  REJECTED: ["被拒绝", "Rejected", "neg"],
  STALE: ["过期", "Stale", "warn"],
  VALID: ["有效", "Valid", "pos"],
  HIGH: ["高", "High", "neg"],
  MEDIUM: ["中", "Medium", "warn"],
  LOW: ["低", "Low", ""],
  STABLE: ["稳定", "Stable", "pos"],
  UNSTABLE: ["不稳定", "Unstable", "warn"],
};

/** Status chip; unknown codes are shown as they are. */
export function Status({ s }: { s: string | null | undefined }) {
  if (!s) return <span className="muted">{MISSING}</span>;
  const t = STATUS[s];
  return (
    <span className={`pr-chip ${t ? t[2] : ""}`} title={s}>
      {t ? pick(t[0], t[1]) : s}
    </span>
  );
}

export function pct(v: N, d = 2): string {
  return fmtRatio(v, d);
}

export function money(v: N): string {
  return finite(v) ? fmtNum(v, 0) : MISSING;
}

/** Entries of a {name: number} map, largest absolute value first. */
export function ranked(m: Record<string, number | null> | null | undefined) {
  return Object.entries(m ?? {}).sort(
    ([, a], [, b]) => Math.abs(b ?? 0) - Math.abs(a ?? 0),
  );
}

/** The server's placeholder while the first price / signal fetch runs (the page polls). */
export function Collecting({ data }: { data: unknown }) {
  const d = (data ?? {}) as Record<string, unknown>;
  // `collecting` is a list (portfolio risk) or {cta: [...], options: [...]} (coordination)
  const flat = (v: unknown): string[] =>
    Array.isArray(v)
      ? v.filter((x): x is string => typeof x === "string")
      : v && typeof v === "object"
        ? Object.values(v).flatMap(flat)
        : [];
  const pending = [
    ...new Set([...flat(d["collecting"]), ...flat(d["collecting_prices"])]),
  ];
  return (
    <div
      className="state state-loading"
      role="status"
      data-testid="pr-collecting"
    >
      {tr(
        "正在拉取行情，首次可能需要几十秒，页面会自动刷新。",
        "Fetching prices; the first load can take a few tens of seconds and the page refreshes itself.",
      )}
      {pending.length > 0 && (
        <p className="muted small">
          {tr("等待：", "Waiting for: ")}
          {pending.slice(0, 20).join(", ")}
        </p>
      )}
    </div>
  );
}

/** Polls while the server answers COLLECTING, and retries a few times after a TIMEOUT (a cold
 * start can briefly exceed the API's 10 s budget); then the error and its Retry button stay. */
export function usePollRetry<T>(
  res: Resource<T>,
  reload: () => void,
  collectingFlag: string,
  maxRetries = 4,
): void {
  const tries = useRef(0);
  const busy =
    res.kind === "ok" && res.envelope.meta.flags.includes(collectingFlag);
  const timedOut =
    res.kind === "error" &&
    res.error.code === "TIMEOUT" &&
    tries.current < maxRetries;
  useEffect(() => {
    if (res.kind === "ok" && !busy) tries.current = 0;
    if (!busy && !timedOut) return;
    const t = setTimeout(() => {
      if (timedOut) tries.current += 1;
      reload();
    }, 3000);
    return () => clearTimeout(t);
  }, [busy, timedOut, reload, res]);
}
