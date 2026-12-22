import { fmtNum } from "../../format";
import { tr } from "../../i18n";
import { PAD, VIEW_H, VIEW_W, extent, xScale, yScale } from "./scale";

export interface LinePoint {
  label: string;
  value: number | null;
}

/** Responsive SVG line/area chart. Null values break the line (no interpolation). */
export function LineChart({
  points,
  title,
  area = false,
  tone = "accent",
  valueFormat = (v: number) => fmtNum(v),
}: {
  points: LinePoint[];
  title: string;
  area?: boolean;
  tone?: "accent" | "bad";
  valueFormat?: (v: number) => string;
}) {
  const ext = extent(points.map((p) => p.value));
  if (!ext || points.length === 0) {
    return (
      <p className="muted">
        {tr(
          `没有可绘制的${title}数据。`,
          `No ${title.toLowerCase()} points to draw.`,
        )}
      </p>
    );
  }
  const lo = area ? Math.min(ext[0], 0) : ext[0];
  const hi = area ? Math.max(ext[1], 0) : ext[1];
  const y = yScale([lo, hi]);
  const x = xScale(points.length);
  const segments: string[] = [];
  let current = "";
  points.forEach((p, i) => {
    if (p.value === null || !Number.isFinite(p.value)) {
      if (current) segments.push(current);
      current = "";
      return;
    }
    current += `${current ? "L" : "M"}${x(i).toFixed(1)},${y(p.value).toFixed(1)}`;
  });
  if (current) segments.push(current);
  const base = y(0);
  const first = points[0]?.label ?? "";
  const last = points[points.length - 1]?.label ?? "";
  return (
    <figure className="chart">
      <svg
        viewBox={`0 0 ${VIEW_W} ${VIEW_H}`}
        width="100%"
        role="img"
        aria-label={title}
        preserveAspectRatio="none"
      >
        <line
          className="axis"
          x1={PAD.left}
          x2={VIEW_W - PAD.right}
          y1={y(hi)}
          y2={y(hi)}
        />
        <line
          className="axis"
          x1={PAD.left}
          x2={VIEW_W - PAD.right}
          y1={y(lo)}
          y2={y(lo)}
        />
        {segments.map((d, i) =>
          area ? (
            <path
              key={`a${i}`}
              className={`area tone-${tone}`}
              d={`${d}V${base}H${d.slice(1).split(",")[0]}Z`}
            />
          ) : null,
        )}
        {segments.map((d, i) => (
          <path key={i} className={`line tone-${tone}`} d={d} />
        ))}
        <text className="tick" x={VIEW_W - PAD.right + 4} y={y(hi) + 4}>
          {valueFormat(hi)}
        </text>
        <text className="tick" x={VIEW_W - PAD.right + 4} y={y(lo) + 4}>
          {valueFormat(lo)}
        </text>
        <text className="tick" x={PAD.left} y={VIEW_H - 6}>
          {first}
        </text>
        <text
          className="tick"
          x={VIEW_W - PAD.right}
          y={VIEW_H - 6}
          textAnchor="end"
        >
          {last}
        </text>
      </svg>
      <figcaption>{title}</figcaption>
    </figure>
  );
}
