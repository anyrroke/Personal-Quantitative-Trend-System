import { useState } from "react";
import type { Bar, TechnicalRow } from "../api/types";
import { api } from "../api/endpoints";
import { CandleChart } from "../components/charts/CandleChart";
import { LineChart } from "../components/charts/LineChart";
import { KeyValues, Panel } from "../components/Common";
import { InstrumentPicker } from "../components/InstrumentPicker";
import { ResourceView } from "../components/States";
import { fmtDate, fmtNum } from "../format";
import { tr } from "../i18n";
import { useResource } from "../state/useResource";

export const TIMEFRAMES = ["15m", "1h", "4h", "1d", "1w"] as const;

function n(r: TechnicalRow, k: string): number | null {
  const v = r[k];
  return typeof v === "number" ? v : null;
}

function line(rows: TechnicalRow[], k: string) {
  return rows.map((r) => ({ label: r.ts, value: n(r, k) }));
}

/** R9-5 Technical Research: indicators on FINAL bars of one timeframe (4h derived from 1h). */
export function TechnicalPage({ id }: { id: string | null }) {
  const [tf, setTf] = useState<string>("1d");
  const enabled = id !== null;
  const key = id ?? "";
  const [res, reload] = useResource(
    (signal) => api.technical(key, { timeframe: tf, limit: 200 }, { signal }),
    [key, tf],
    enabled,
  );
  return (
    <div className="page">
      <h1>{tr("技术分析", "Technical Research")}</h1>
      <InstrumentPicker page="technical" current={id} />
      <div
        className="tabs"
        role="tablist"
        aria-label={tr("时间周期", "Timeframe")}
      >
        {TIMEFRAMES.map((t) => (
          <button
            key={t}
            role="tab"
            aria-selected={t === tf}
            className={t === tf ? "tab active" : "tab"}
            onClick={() => setTf(t)}
          >
            {t}
          </button>
        ))}
      </div>
      {!id && (
        <p className="muted">
          {tr(
            "请选择股票编号（初始数据顺序：1 = MU，2 = NVDA，14 = SPX，21 = SPY）。",
            "Choose an instrument id (seed order: 1 = MU, 2 = NVDA, 14 = SPX, 21 = SPY).",
          )}
        </p>
      )}
      {id && (
        <ResourceView
          resource={res}
          what={tr("技术指标", "technical indicators")}
          onRetry={reload}
        >
          {(d) => {
            const last = d.latest;
            const bars: Bar[] = d.rows.map((r) => ({
              ts: r.ts,
              open: n(r, "open"),
              high: n(r, "high"),
              low: n(r, "low"),
              close: n(r, "close"),
              volume: n(r, "volume"),
              is_final: true,
            }));
            return (
              <div className="grid" data-testid="technical-panels">
                <Panel
                  title={tr(
                    `${d.symbol} · ${d.timeframe} · 最新已收盘 K 线`,
                    `${d.symbol} · ${d.timeframe} · latest final bar`,
                  )}
                  className="span-2"
                >
                  <KeyValues
                    items={[
                      [tr("K 线开始时间", "Bar start"), fmtDate(last.ts)],
                      [tr("收盘价", "Close"), fmtNum(n(last, "close"))],
                      [
                        tr("均线 MA5 / 20 / 50 / 200", "MA5 / 20 / 50 / 200"),
                        [5, 20, 50, 200]
                          .map((w) => fmtNum(n(last, `ma${w}`)))
                          .join(" / "),
                      ],
                      [
                        tr(
                          "布林带（20, 2σ）下轨 / 中轨 / 上轨",
                          "Bollinger (20, 2σ) lower / mid / upper",
                        ),
                        ["bb_lower", "bb_mid", "bb_upper"]
                          .map((k) => fmtNum(n(last, k)))
                          .join(" / "),
                      ],
                      [
                        tr("%B / 带宽", "%B / width"),
                        `${fmtNum(n(last, "bb_pct_b"))} / ${fmtNum(n(last, "bb_width"))}`,
                      ],
                      ["RSI(14)", fmtNum(n(last, "rsi14"))],
                      [
                        tr("威廉指标 %R(14)", "Williams %R(14)"),
                        fmtNum(n(last, "wr14")),
                      ],
                      [
                        tr("动量 MTM(12) / MA-MTM(6)", "MTM(12) / MA-MTM(6)"),
                        `${fmtNum(n(last, "mtm12"))} / ${fmtNum(n(last, "ma_mtm6"))}`,
                      ],
                      [
                        tr("MACD / 信号线 / 柱", "MACD / signal / hist"),
                        ["macd", "macd_signal", "macd_hist"]
                          .map((k) => fmtNum(n(last, k)))
                          .join(" / "),
                      ],
                      ["ATR(14)", fmtNum(n(last, "atr14"))],
                      [
                        tr("成交量 / MA20", "Volume / MA20"),
                        `${fmtNum(n(last, "volume"))} / ${fmtNum(n(last, "volume_ma20"))}`,
                      ],
                      [
                        tr(
                          `相对 ${d.benchmark ?? "基准"} 的强度（起点 = 100）/ 20 根 K 线变化`,
                          `RS vs ${d.benchmark ?? "benchmark"} (=100 at start) / 20-bar change`,
                        ),
                        `${fmtNum(n(last, "rs"))} / ${fmtNum(n(last, "rs_change_20"))}`,
                      ],
                      ...(d.benchmarks ?? [])
                        .slice(1)
                        .map((b): [string, string] => [
                          tr(
                            `相对 ${b} 的强度 / 20 根 K 线变化`,
                            `RS vs ${b} / 20-bar change`,
                          ),
                          `${fmtNum(n(last, `rs_${b}`))} / ${fmtNum(n(last, `rs_change_20_${b}`))}`,
                        ]),
                      [
                        tr("使用的已收盘 K 线数", "Final bars used"),
                        String(d.bars_used),
                      ],
                      [
                        tr("未收盘 K 线（已排除）", "Forming bar (excluded)"),
                        d.forming_bar ? fmtDate(d.forming_bar.ts) : "—",
                      ],
                    ]}
                  />
                  <p className="small muted">
                    {tr(
                      "指标参数只是显示默认值（未经验证，不是交易信号）。数据：供应商的延时 / 收盘后 K 线，不是实时行情。",
                      "Indicator parameters are display defaults (UNVALIDATED, not signals). Data: delayed / end-of-day vendor bars — never real-time.",
                    )}
                  </p>
                </Panel>
                <Panel title={tr("K 线", "K-line")} className="span-2">
                  <CandleChart
                    bars={bars}
                    title={`${d.symbol} ${d.timeframe}`}
                  />
                </Panel>
                <Panel title="RSI(14)">
                  <LineChart points={line(d.rows, "rsi14")} title="RSI 14" />
                </Panel>
                <Panel title={tr("威廉指标 %R(14)", "Williams %R(14)")}>
                  <LineChart
                    points={line(d.rows, "wr14")}
                    title={tr("威廉指标 %R", "Williams %R")}
                  />
                </Panel>
                <Panel title={tr("MACD 柱状图", "MACD histogram")}>
                  <LineChart
                    points={line(d.rows, "macd_hist")}
                    title={tr("MACD 柱状图", "MACD histogram")}
                    area
                  />
                </Panel>
                <Panel title={tr("动量 MTM(12)", "MTM(12)")}>
                  <LineChart
                    points={line(d.rows, "mtm12")}
                    title={tr("动量 12", "Momentum 12")}
                  />
                </Panel>
                <Panel title="ATR(14)">
                  <LineChart points={line(d.rows, "atr14")} title="ATR 14" />
                </Panel>
                <Panel
                  title={tr(
                    `相对 ${d.benchmark ?? "—"} 的强度`,
                    `Relative strength vs ${d.benchmark ?? "—"}`,
                  )}
                >
                  <LineChart
                    points={line(d.rows, "rs")}
                    title={tr("相对强度", "Relative strength")}
                  />
                </Panel>
              </div>
            );
          }}
        </ResourceView>
      )}
    </div>
  );
}
