// Pixel scaling helpers for SVG charts (drawing only — no financial computation).
export const VIEW_W = 640;
export const VIEW_H = 220;
export const PAD = { top: 10, right: 52, bottom: 22, left: 8 };

export function extent(
  values: (number | null | undefined)[],
): [number, number] | null {
  let lo = Infinity;
  let hi = -Infinity;
  for (const v of values) {
    if (typeof v === "number" && Number.isFinite(v)) {
      if (v < lo) lo = v;
      if (v > hi) hi = v;
    }
  }
  if (lo === Infinity) return null;
  if (lo === hi) return [lo - 1, hi + 1];
  return [lo, hi];
}

export function yScale([lo, hi]: [number, number]): (v: number) => number {
  const h = VIEW_H - PAD.top - PAD.bottom;
  return (v) => PAD.top + h - ((v - lo) / (hi - lo)) * h;
}

export function xScale(n: number): (i: number) => number {
  const w = VIEW_W - PAD.left - PAD.right;
  return (i) => PAD.left + (n <= 1 ? w / 2 : (i / (n - 1)) * w);
}
