import { useMemo, useState } from "react";
import type { BrokerBar } from "../api/brokerData";
import { tr } from "../i18n";

/** A plain-SVG candlestick (K-line) chart with volume and a hover read-out. Red = up,
 * green = down (A-share / HK convention). No interpolation: bars with a missing O/H/L/C are
 * left out and counted. */
export interface Candle {
  t: string;
  o: number;
  h: number;
  l: number;
  c: number;
  v: number | null;
}

export function toCandles(bars: BrokerBar[]): {
  candles: Candle[];
  dropped: number;
} {
  const candles: Candle[] = [];
  let dropped = 0;
  for (const b of bars) {
    if (
      b.t === null ||
      b.o === null ||
      b.h === null ||
      b.l === null ||
      b.c === null
    ) {
      dropped += 1;
      continue;
    }
    candles.push({ t: b.t, o: b.o, h: b.h, l: b.l, c: b.c, v: b.v });
  }
  return { candles, dropped };
}

const W = 720;
const PRICE_H = 210;
const VOL_H = 50;
const GAP = 8;
const H = PRICE_H + GAP + VOL_H + 18;
const LEFT = 4;
const RIGHT = 56;
const UP = "#d93025";
const DOWN = "#1e8e3e";

const label = (t: string, intraday: boolean): string =>
  intraday ? t.slice(5, 16).replace("T", " ") : t.slice(0, 10);

export function CandleChart({
  bars,
  intraday = false,
  title,
}: {
  bars: BrokerBar[];
  intraday?: boolean;
  title: string;
}) {
  const { candles, dropped } = useMemo(() => toCandles(bars), [bars]);
  const [hover, setHover] = useState<number | null>(null);
  if (candles.length < 2) {
    return (
      <p className="muted small">
        {tr(
          `K 线数据不足（${candles.length} 根）`,
          `Not enough bars for a chart (${candles.length})`,
        )}
      </p>
    );
  }
  const lo = Math.min(...candles.map((k) => k.l));
  const hi = Math.max(...candles.map((k) => k.h));
  const span = hi - lo || 1;
  const vmax = Math.max(...candles.map((k) => k.v ?? 0)) || 1;
  const plotW = W - LEFT - RIGHT;
  const step = plotW / candles.length;
  const bw = Math.max(1, Math.min(10, step * 0.7));
  const y = (p: number) => 6 + (PRICE_H - 12) * (1 - (p - lo) / span);
  const x = (i: number) => LEFT + step * (i + 0.5);
  const sel = hover !== null ? candles[hover] : candles[candles.length - 1];
  const prev = hover !== null && hover > 0 ? candles[hover - 1] : null;
  const ticks = [hi, lo + span / 2, lo];
  const onMove = (e: React.MouseEvent<SVGSVGElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    const px = ((e.clientX - r.left) / r.width) * W;
    const i = Math.floor((px - LEFT) / step);
    setHover(i >= 0 && i < candles.length ? i : null);
  };
  return (
    <figure className="candle" data-testid="candle-chart">
      <figcaption className="small">
        {title} · {tr(`${candles.length} 根`, `${candles.length} bars`)}
        {dropped > 0 &&
          tr(
            `（${dropped} 根缺开高低收，未画）`,
            ` (${dropped} bars missing open/high/low/close, not drawn)`,
          )}
      </figcaption>
      {sel && (
        <p className="small" data-testid="candle-readout">
          {label(sel.t, intraday)} {tr("开", "O")} {sel.o.toFixed(2)}{" "}
          {tr("高", "H")} {sel.h.toFixed(2)} {tr("低", "L")} {sel.l.toFixed(2)}{" "}
          {tr("收", "C")}{" "}
          <b style={{ color: sel.c >= sel.o ? UP : DOWN }}>
            {sel.c.toFixed(2)}
          </b>
          {prev &&
            ` ${tr("涨跌", "Chg")} ${(((sel.c - prev.c) / prev.c) * 100).toFixed(2)}%`}
          {sel.v !== null &&
            ` ${tr("量", "Vol")} ${Math.round(sel.v).toLocaleString()}`}
        </p>
      )}
      <svg
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={tr(`${title} K 线图`, `${title} candlestick chart`)}
        onMouseMove={onMove}
        onMouseLeave={() => setHover(null)}
      >
        {ticks.map((p) => (
          <g key={p}>
            <line
              x1={LEFT}
              x2={W - RIGHT}
              y1={y(p)}
              y2={y(p)}
              stroke="#e5e7eb"
            />
            <text x={W - RIGHT + 4} y={y(p) + 4} fontSize="11" fill="#6b7280">
              {p.toFixed(2)}
            </text>
          </g>
        ))}
        {candles.map((k, i) => {
          const color = k.c >= k.o ? UP : DOWN;
          const top = y(Math.max(k.o, k.c));
          const h = Math.max(1, Math.abs(y(k.o) - y(k.c)));
          const vh = ((k.v ?? 0) / vmax) * VOL_H;
          return (
            <g key={k.t} data-testid="candle">
              <line
                x1={x(i)}
                x2={x(i)}
                y1={y(k.h)}
                y2={y(k.l)}
                stroke={color}
              />
              <rect
                x={x(i) - bw / 2}
                y={top}
                width={bw}
                height={h}
                fill={color}
              />
              <rect
                x={x(i) - bw / 2}
                y={PRICE_H + GAP + VOL_H - vh}
                width={bw}
                height={vh}
                fill={color}
                opacity={0.45}
              />
            </g>
          );
        })}
        {hover !== null && (
          <line
            x1={x(hover)}
            x2={x(hover)}
            y1={0}
            y2={PRICE_H + GAP + VOL_H}
            stroke="#9ca3af"
            strokeDasharray="3 3"
          />
        )}
        {[0, Math.floor(candles.length / 2), candles.length - 1].map((i) => (
          <text
            key={i}
            x={Math.min(Math.max(x(i), 40), W - RIGHT - 40)}
            y={H - 4}
            fontSize="11"
            fill="#6b7280"
            textAnchor="middle"
          >
            {label(candles[i]!.t, intraday)}
          </text>
        ))}
      </svg>
    </figure>
  );
}

/** [zh, en, bars]; labels resolved with tr at render time. */
const RANGES: [string, string, number][] = [
  ["3 个月", "3M", 63],
  ["6 个月", "6M", 126],
  ["1 年", "1Y", 260],
];

/** Daily / 1-hour switch over the bars the market-data endpoint returned. */
export function CandlePanel({
  daily,
  hourly,
  dailySource,
  hourlySource,
}: {
  daily: BrokerBar[];
  hourly: BrokerBar[];
  dailySource: string;
  hourlySource: string;
}) {
  const [tab, setTab] = useState<"1d" | "1h">("1d");
  const [n, setN] = useState(126);
  return (
    <div data-testid="candle-panel">
      <div className="small">
        <button
          type="button"
          className={tab === "1d" ? "tag active" : "tag"}
          onClick={() => setTab("1d")}
        >
          {tr("日线", "Daily")}
        </button>{" "}
        <button
          type="button"
          className={tab === "1h" ? "tag active" : "tag"}
          onClick={() => setTab("1h")}
        >
          {tr("1 小时线", "1 hour")}
        </button>
        {tab === "1d" &&
          RANGES.map(([zh, en, len]) => (
            <button
              key={len}
              type="button"
              className={n === len ? "link active" : "link"}
              onClick={() => setN(len)}
            >
              {" "}
              {tr(zh, en)}
            </button>
          ))}
        <span className="muted">
          {tr(" · 红涨绿跌", " · red = up, green = down")}
        </span>
      </div>
      {tab === "1d" ? (
        <CandleChart
          bars={daily.slice(-n)}
          title={tr(`日线（${dailySource}）`, `Daily (${dailySource})`)}
        />
      ) : (
        <CandleChart
          bars={hourly}
          intraday
          title={tr(
            `1 小时线（近 10 天，${hourlySource}）`,
            `1 hour (last 10 days, ${hourlySource})`,
          )}
        />
      )}
    </div>
  );
}
