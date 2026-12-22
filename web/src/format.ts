import { tr } from "./i18n";

// Display formatting only. Nothing here computes a financial metric:
// values come from the server and are only rendered. Missing values render as "—", never 0.
export const MISSING = "—";

type Num = number | null | undefined;

function finite(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

export function fmtNum(v: Num, digits = 2): string {
  if (!finite(v)) return MISSING;
  return v.toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

export function fmtInt(v: Num): string {
  if (!finite(v)) return MISSING;
  return v.toLocaleString("en-US", { maximumFractionDigits: 0 });
}

/** A ratio the server reports as a fraction (0.123) shown as a percentage (12.30%). */
export function fmtRatio(v: Num, digits = 2): string {
  if (!finite(v)) return MISSING;
  return `${(v * 100).toFixed(digits)}%`;
}

/** A value the server already reports in percent units (`*_pct` fields). */
export function fmtPctUnits(v: Num, digits = 2): string {
  if (!finite(v)) return MISSING;
  const sign = v > 0 ? "+" : "";
  return `${sign}${v.toFixed(digits)}%`;
}

export function fmtDate(v: string | null | undefined): string {
  if (!v) return MISSING;
  const t = Date.parse(v);
  if (Number.isNaN(t)) return v;
  return new Date(t)
    .toISOString()
    .replace("T", " ")
    .replace(/\.\d{3}Z$/, "Z");
}

export function fmtText(v: unknown): string {
  if (v === null || v === undefined || v === "") return MISSING;
  if (typeof v === "number") return finite(v) ? String(v) : MISSING;
  if (typeof v === "boolean") return v ? tr("是", "yes") : tr("否", "no");
  if (typeof v === "string") return v;
  return JSON.stringify(v);
}

export function signClass(v: Num): string {
  if (!finite(v) || v === 0) return "";
  return v > 0 ? "pos" : "neg";
}
