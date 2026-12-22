import type { Bar } from "../../api/types";
import { fmtNum } from "../../format";
import { tr } from "../../i18n";
import { PAD, VIEW_H, VIEW_W, extent, xScale, yScale } from "./scale";

/** Responsive SVG K-line (OHLC candles). Bars with any missing OHLC value are skipped, never zero-filled. */
export function CandleChart({
  bars,
  title = tr("K线图", "K-line"),
}: {
  bars: Bar[];
  title?: string;
}) {
  const ext = extent(bars.flatMap((b) => [b.high, b.low]));
  if (!ext || bars.length === 0)
    return (
      <p className="muted">{tr("没有可绘制的K线数据。", "No bars to draw.")}</p>
    );
  const y = yScale(ext);
  const x = xScale(bars.length);
  const slot = (VIEW_W - PAD.left - PAD.right) / Math.max(bars.length, 1);
  const bodyW = Math.max(1, Math.min(12, slot * 0.6));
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
          y1={y(ext[1])}
          y2={y(ext[1])}
        />
        <line
          className="axis"
          x1={PAD.left}
          x2={VIEW_W - PAD.right}
          y1={y(ext[0])}
          y2={y(ext[0])}
        />
        {bars.map((b, i) => {
          const { open, high, low, close } = b;
          if (open === null || high === null || low === null || close === null)
            return null;
          const up = close >= open;
          const cx = x(i);
          const top = y(Math.max(open, close));
          const bottom = y(Math.min(open, close));
          return (
            <g
              key={b.ts}
              className={`candle ${up ? "up" : "down"}${b.is_final ? "" : " provisional"}`}
              data-testid="candle"
            >
              <line x1={cx} x2={cx} y1={y(high)} y2={y(low)} />
              <rect
                x={cx - bodyW / 2}
                y={top}
                width={bodyW}
                height={Math.max(1, bottom - top)}
              />
            </g>
          );
        })}
        <text className="tick" x={VIEW_W - PAD.right + 4} y={y(ext[1]) + 4}>
          {fmtNum(ext[1])}
        </text>
        <text className="tick" x={VIEW_W - PAD.right + 4} y={y(ext[0]) + 4}>
          {fmtNum(ext[0])}
        </text>
        <text className="tick" x={PAD.left} y={VIEW_H - 6}>
          {bars[0]?.ts.slice(0, 10)}
        </text>
        <text
          className="tick"
          x={VIEW_W - PAD.right}
          y={VIEW_H - 6}
          textAnchor="end"
        >
          {bars[bars.length - 1]?.ts.slice(0, 10)}
        </text>
      </svg>
      <figcaption>
        {title}
        {tr(
          "（空心 = 临时数据，尚未定稿）",
          " (hollow = provisional, not final)",
        )}
      </figcaption>
    </figure>
  );
}
