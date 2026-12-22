import { Fragment, useEffect } from "react";
import {
  sentimentApi,
  type FearGreed,
  type SentimentOut,
  type VixOut,
} from "../api/sentiment";
import { Panel } from "../components/Common";
import { ResourceView } from "../components/States";
import { useResource } from "../state/useResource";
import { tr } from "../i18n";

const REFRESH_MS = 60_000;

type Labels = Record<string, [string, string]>;

/** Resolve a [zh, en] label for the current language; unknown keys fall back to the raw code. */
function lbl(
  table: Labels,
  key: string | undefined,
  fallback?: string,
): string {
  const e = key === undefined ? undefined : table[key];
  return e ? tr(e[0], e[1]) : (fallback ?? key ?? "");
}

const BAND_LABEL: Labels = {
  EXTREME_FEAR: ["极度恐慌", "Extreme fear"],
  FEAR: ["恐慌", "Fear"],
  NEUTRAL: ["中性", "Neutral"],
  GREED: ["贪婪", "Greed"],
  EXTREME_GREED: ["极度贪婪", "Extreme greed"],
};
export function bandLabel(band: string): string {
  return lbl(BAND_LABEL, band);
}
const VIX_LEVEL: Labels = {
  LOW: ["低", "Low"],
  NORMAL: ["正常", "Normal"],
  ELEVATED: ["偏高", "Elevated"],
  FEAR: ["恐慌", "Fear"],
};
const TERM_LABEL: Labels = {
  STEEP_CONTANGO: ["陡峭正价差（平静）", "Steep contango (calm)"],
  CONTANGO: ["正价差", "Contango"],
  BACKWARDATION: ["倒挂（近期恐慌）", "Backwardation (near-term fear)"],
};
const COMPONENT_LABEL: Labels = {
  momentum: [
    "市场动量（标普 500 vs 125 日均线）",
    "Market momentum (S&P 500 vs 125-day average)",
  ],
  volatility: [
    "市场波动（VIX vs 50 日均线）",
    "Market volatility (VIX vs 50-day average)",
  ],
  put_call: [
    "期权情绪（股票看跌看涨比 5 日均值）",
    "Options sentiment (equity put/call ratio, 5-day average)",
  ],
  junk_bond: [
    "垃圾债需求（高收益 − 投资级利差）",
    "Junk bond demand (high-yield − investment-grade spread)",
  ],
  safe_haven: [
    "避险需求（SPY − IEF 20 日收益）",
    "Safe-haven demand (SPY − IEF 20-day return)",
  ],
  breadth_proxy: [
    "市场宽度（代理：RSP − SPY 20 日收益）",
    "Market breadth (proxy: RSP − SPY 20-day return)",
  ],
};
const STATUS_LABEL: Labels = {
  OK: ["", ""],
  STALE: ["数据过期，未计入", "Data out of date, not counted"],
  INSUFFICIENT_DATA: ["历史不足，未计入", "Not enough history, not counted"],
  NO_DATA: ["取不到数据，未计入", "No data available, not counted"],
};
const INPUT_LABEL: Labels = {
  vix_quote: ["VIX 盘中报价", "VIX intraday quote"],
  cboe_indices: ["Cboe 波动率指数", "Cboe volatility indices"],
  equity_pc: ["Cboe 看跌看涨比", "Cboe put/call ratio"],
  gspc: ["标普 500", "S&P 500"],
  spy: ["SPY", "SPY"],
  ief: ["IEF", "IEF"],
  rsp: ["RSP", "RSP"],
  hy_oas: ["FRED 高收益利差", "FRED high-yield spread"],
  ig_oas: ["FRED 投资级利差", "FRED investment-grade spread"],
};

function n(x: number | null | undefined, digits = 2): string {
  return x === null || x === undefined ? "—" : x.toFixed(digits);
}

export function bandClass(band?: string): string {
  if (band === "EXTREME_FEAR" || band === "FEAR") return "fg-fear";
  if (band === "EXTREME_GREED" || band === "GREED") return "fg-greed";
  return "fg-neutral";
}

function Gauge({ score, band }: { score: number; band?: string }) {
  return (
    <div
      className="fg-gauge"
      aria-label={tr(
        `恐慌贪婪指数 ${score.toFixed(0)}`,
        `Fear & greed index ${score.toFixed(0)}`,
      )}
    >
      <div className="fg-track">
        <span
          className="fg-marker"
          style={{ left: `${Math.max(0, Math.min(100, score))}%` }}
        />
      </div>
      <div className="fg-scale small muted">
        <span>{tr("0 极度恐慌", "0 Extreme fear")}</span>
        <span>25</span>
        <span>45</span>
        <span>55</span>
        <span>75</span>
        <span>{tr("极度贪婪 100", "Extreme greed 100")}</span>
      </div>
      <p className={`fg-score ${bandClass(band)}`}>
        <span className="big-num">{score.toFixed(0)}</span>{" "}
        {band ? bandLabel(band) : ""}
      </p>
    </div>
  );
}

function Spark({
  points,
  lo,
  hi,
}: {
  points: number[];
  lo?: number;
  hi?: number;
}) {
  if (points.length < 2) return null;
  const min = lo ?? Math.min(...points);
  const max = hi ?? Math.max(...points);
  const span = max - min || 1;
  const d = points
    .map(
      (p, i) =>
        `${((i / (points.length - 1)) * 300).toFixed(1)},${(60 - ((p - min) / span) * 60).toFixed(1)}`,
    )
    .join(" ");
  return (
    <svg
      className="spark"
      viewBox="0 0 300 60"
      preserveAspectRatio="none"
      role="img"
      aria-label={tr("走势", "Trend")}
    >
      <polyline
        points={d}
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
      />
    </svg>
  );
}

function VixPanel({ v }: { v: VixOut }) {
  if (v.status !== "OK" || v.value === undefined) {
    return (
      <Panel title={tr("VIX 波动率指数", "VIX volatility index")}>
        <p className="muted">
          {tr(
            `VIX 暂时取不到（${v.flags.join(", ")}）。`,
            `VIX is not available right now (${v.flags.join(", ")}).`,
          )}
        </p>
      </Panel>
    );
  }
  const ts = v.term_structure ?? {};
  const change = v.quote?.prev_close ? v.value - v.quote.prev_close : null;
  return (
    <Panel title={tr("VIX 波动率指数", "VIX volatility index")}>
      <p className="fg-score">
        <span className="big-num">{n(v.value)}</span>{" "}
        {change !== null && (
          <span className={change > 0 ? "neg" : "pos"}>
            {change > 0 ? "+" : ""}
            {n(change)}
          </span>
        )}{" "}
        <span className="badge">{lbl(VIX_LEVEL, v.level)}</span>
      </p>
      <p className="small muted">
        {v.value_source === "quote"
          ? tr(
              `Yahoo 延迟报价（约 15 分钟；休市时即最近收盘），获取于 ${v.quote?.time ? new Date(v.quote.time).toLocaleString() : "—"}`,
              `Yahoo delayed quote (about 15 minutes; the last close when the market is shut), fetched ${v.quote?.time ? new Date(v.quote.time).toLocaleString() : "—"}`,
            )
          : tr(
              `官方收盘 ${v.official_close?.date ?? ""}（盘中报价暂时取不到）`,
              `Official close ${v.official_close?.date ?? ""} (intraday quote not available right now)`,
            )}
      </p>
      <dl className="kv">
        <dt>{tr("过去一年分位", "1-year percentile")}</dt>
        <dd>
          {v.percentile_1y === null || v.percentile_1y === undefined
            ? "—"
            : `${v.percentile_1y.toFixed(0)}%`}
        </dd>
        <dt>{tr("Cboe 官方收盘", "Cboe official close")}</dt>
        <dd>
          {n(v.official_close?.close)} ({v.official_close?.date ?? "—"})
        </dd>
        <dt>VIX ÷ VIX3M</dt>
        <dd>
          {n(ts.vix_vix3m?.ratio, 3)}{" "}
          {ts.vix_vix3m ? lbl(TERM_LABEL, ts.vix_vix3m.state) : ""}
        </dd>
        <dt>VIX9D ÷ VIX</dt>
        <dd>{n(ts.vix9d_vix?.ratio, 3)}</dd>
        {Object.entries(v.related ?? {}).map(([k, r]) => (
          <Fragment key={k}>
            <dt>{k}</dt>
            <dd>
              {n(r.close)} ({r.date})
            </dd>
          </Fragment>
        ))}
      </dl>
      {v.history && v.history.length > 1 && (
        <>
          <p className="small muted">
            {tr("过去一年 VIX 收盘", "VIX closes over the past year")}
          </p>
          <Spark points={v.history.map((h) => h.close)} />
        </>
      )}
    </Panel>
  );
}

function FearGreedPanel({ fg }: { fg: FearGreed }) {
  return (
    <Panel title={tr("恐慌贪婪指数（自建）", "Fear & greed index (own build)")}>
      {fg.status === "OK" && fg.score !== null ? (
        <Gauge score={fg.score} band={fg.band} />
      ) : (
        <p className="muted">
          {tr(
            "有效分项不足 4 个，暂不出指数。",
            "Fewer than 4 usable components, so no index for now.",
          )}
        </p>
      )}
      <p className="small muted">
        {tr(
          `数据截至 ${fg.as_of ?? "—"}，计入 ${fg.components_used ?? 0} / ${fg.components.length} 项`,
          `Data as of ${fg.as_of ?? "—"}, ${fg.components_used ?? 0} / ${fg.components.length} components counted`,
        )}
      </p>
      {fg.history.length > 1 && (
        <>
          <p className="small muted">
            {tr("近 60 个交易日", "Last 60 trading days")}
          </p>
          <Spark points={fg.history.map((h) => h.score)} lo={0} hi={100} />
        </>
      )}
    </Panel>
  );
}

export function SentimentBody({ d }: { d: SentimentOut }) {
  const fg = d.fear_greed;
  return (
    <div className="factor-risk" data-testid="market-sentiment">
      <p className="hint-warning" role="note">
        {tr(
          `研究参考（${fg.rule_version}），参数未经验证，不是投资建议；平台不会下单。恐慌贪婪指数按 CNN 公开的方法自建，数值和 CNN 官方的不会一样。`,
          `Research reference (${fg.rule_version}); the parameters are not validated and this is not investment advice; the platform places no orders. The fear & greed index is built by us with CNN's published method, so its value will differ from CNN's own.`,
        )}
      </p>
      {d.unavailable.length > 0 && (
        <p className="hint-warning small" role="status">
          {tr(
            `暂时取不到：${d.unavailable.map((k) => lbl(INPUT_LABEL, k)).join("、")}（未用其他数据代替）`,
            `Not available right now: ${d.unavailable.map((k) => lbl(INPUT_LABEL, k)).join(", ")} (no other data used in its place)`,
          )}
        </p>
      )}
      <div className="grid">
        <VixPanel v={d.vix} />
        <FearGreedPanel fg={fg} />
      </div>
      <Panel title={tr("恐慌贪婪分项", "Fear & greed components")}>
        <table className="hint-table">
          <thead>
            <tr>
              <th>{tr("分项", "Component")}</th>
              <th>{tr("最新原始值", "Latest raw value")}</th>
              <th>{tr("一年分位", "1-year percentile")}</th>
              <th>{tr("得分", "Score")}</th>
              <th>{tr("日期", "Date")}</th>
              <th>{tr("来源", "Source")}</th>
            </tr>
          </thead>
          <tbody>
            {fg.components.map((c) => (
              <tr key={c.key}>
                <td>
                  {lbl(COMPONENT_LABEL, c.key, c.label)}
                  {c.status !== "OK" && (
                    <div className="small muted">
                      {lbl(STATUS_LABEL, c.status)}
                    </div>
                  )}
                </td>
                <td>{n(c.value, 4)}</td>
                <td>
                  {c.percentile === undefined
                    ? "—"
                    : `${c.percentile.toFixed(0)}%`}
                </td>
                <td>{c.score === null ? "—" : c.score.toFixed(0)}</td>
                <td>{c.as_of ?? "—"}</td>
                <td className="small">{c.source}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="small muted">
          {tr(
            "每项按过去一年的百分位换算成 0–100 分（越高越贪婪），再取平均。全市场新高新低、成交量宽度两项没有免费数据，用等权标普（RSP）相对 SPY 的表现作代理。",
            "Each component is turned into a 0–100 score from its percentile over the past year (higher = greedier), then averaged. There is no free data for market-wide new highs/lows or volume breadth, so equal-weight S&P (RSP) performance relative to SPY is used as a proxy.",
          )}
        </p>
      </Panel>
    </div>
  );
}

export function MarketSentimentPage() {
  const [res, reload] = useResource(
    (signal) => sentimentApi.get({ signal }),
    [],
  );
  useEffect(() => {
    const id = window.setInterval(reload, REFRESH_MS);
    return () => window.clearInterval(id);
  }, [reload]);
  return (
    <div className="page">
      <h1>
        {tr(
          "市场情绪（VIX 与恐慌贪婪指数）",
          "Market sentiment (VIX and fear & greed index)",
        )}
      </h1>
      <p className="small muted">
        {tr(
          "每 60 秒自动刷新；首次打开要拉取一年以上的历史，可能需要十几秒。",
          "Refreshes every 60 seconds; the first load fetches over a year of history and may take 10–20 seconds.",
        )}
      </p>
      <ResourceView
        resource={res}
        what={tr("市场情绪", "market sentiment")}
        onRetry={reload}
      >
        {(d) => <SentimentBody d={d} />}
      </ResourceView>
    </div>
  );
}
