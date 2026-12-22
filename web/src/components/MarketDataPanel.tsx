import {
  brokerApi,
  type Attempt,
  type BrokerOverview,
  type Section,
} from "../api/brokerData";
import { useResource } from "../state/useResource";
import { CandlePanel } from "./CandleChart";
import { Panel } from "./Common";
import { tr } from "../i18n";

/** Display labels as [zh, en] pairs, resolved with tr at render time. */
type Pair = [string, string];
const label = (table: Record<string, Pair>, k: string): string | undefined => {
  const p = table[k];
  return p ? tr(p[0], p[1]) : undefined;
};
const SOURCE: Record<string, Pair> = {
  longbridge: ["长桥", "Longbridge"],
  ibkr: ["盈透", "IBKR"],
  yahoo: ["Yahoo", "Yahoo"],
};
const FEED: Record<string, Pair> = {
  REALTIME: ["实时", "Real-time"],
  DELAYED: ["延迟（约 15 分钟）", "Delayed (about 15 min)"],
  DELAYED_FROZEN: ["延迟（休市冻结）", "Delayed (frozen, market closed)"],
  FROZEN: ["休市冻结", "Frozen (market closed)"],
  UNKNOWN: ["实时性未知", "Freshness unknown"],
};
const STATUS: Record<string, Pair> = {
  NO_DATA: ["没有数据", "no data"],
  ERROR: ["出错", "error"],
  TIMEOUT: ["超时", "timed out"],
};
const SECTION: Record<string, Pair> = {
  quote: ["报价", "Quote"],
  bars_1d: ["日线", "Daily bars"],
  bars_1h: ["1 小时线", "1-hour bars"],
  options: ["期权到期日", "Option expiries"],
};

const src = (s: string | null): string => (s ? (label(SOURCE, s) ?? s) : "—");
const num = (v: number | null | undefined, d = 2): string =>
  v === null || v === undefined ? "—" : v.toFixed(d);

/** Why a section is empty, or which sources were skipped before the one that answered. */
export function Attempts({ name, s }: { name: string; s: Section<unknown> }) {
  const skipped: Attempt[] = s.attempts.filter((a) => a.status !== "OK");
  if (s.source && skipped.length === 0) return null;
  if (!s.source && s.attempts.length === 0) {
    const why =
      s.reason === "NO_SOURCE_FOR_THIS_KIND"
        ? tr(
            "没有能提供这类数据的数据源",
            "no data source can provide this kind of data",
          )
        : tr(
            `未完成（${s.reason ?? "未知原因"}）`,
            `not finished (${s.reason ?? "unknown reason"})`,
          );
    return (
      <li data-testid={`why-${name}`}>
        {label(SECTION, name)}
        {tr("：", ": ")}
        {why}
      </li>
    );
  }
  return (
    <li data-testid={`why-${name}`}>
      {label(SECTION, name)}
      {tr("：", ": ")}
      {s.source
        ? tr(`由${src(s.source)}提供；`, `from ${src(s.source)}; `)
        : tr("所有数据源都没给出数据；", "no data source returned data; ")}
      {skipped
        .map((a) => {
          const st = label(STATUS, a.status) ?? a.status;
          return tr(
            `${src(a.source)}${st}${a.detail ? `（${a.detail}）` : ""}`,
            `${src(a.source)} ${st}${a.detail ? ` (${a.detail})` : ""}`,
          );
        })
        .join(tr("；", "; "))}
    </li>
  );
}

export function MarketDataBody({ d }: { d: BrokerOverview }) {
  const q = d.quote.data;
  const change =
    q && q.last !== null && q.prev_close
      ? ((q.last - q.prev_close) / q.prev_close) * 100
      : null;
  const daily = d.bars_1d.data ?? [];
  const hourly = d.bars_1h.data ?? [];
  const exp = d.options.data ?? [];
  return (
    <>
      {q ? (
        <div className="kv" data-testid="md-quote">
          <div>
            <span className="muted small">{tr("最新价", "Last")}</span>
            <strong>{num(q.last)}</strong>
            {change !== null && (
              <span className={change >= 0 ? "pos" : "neg"}>
                {" "}
                {change >= 0 ? "+" : ""}
                {change.toFixed(2)}%
              </span>
            )}
          </div>
          <div>
            <span className="muted small">{tr("前收盘", "Prev. close")}</span>{" "}
            {num(q.prev_close)}
          </div>
          <div>
            <span className="muted small">{tr("买 / 卖", "Bid / ask")}</span>{" "}
            {num(q.bid)} / {num(q.ask)}
          </div>
          <div>
            <span className="muted small">{tr("成交量", "Volume")}</span>{" "}
            {q.volume ? Math.round(q.volume).toLocaleString() : "—"}
          </div>
          <div>
            <span className="tag">{src(d.quote.source)}</span>{" "}
            <span className="tag">
              {label(FEED, q.feed ?? "UNKNOWN") ?? q.feed}
            </span>
          </div>
          <div className="small muted">
            {tr("时间", "Time")} {q.timestamp ?? "—"}
            {q.timestamp_basis === "RECEIVED" &&
              tr(
                "（数据源没给成交时间，这是收到的时间）",
                " (the source gave no trade time; this is when we received it)",
              )}
          </div>
        </div>
      ) : (
        <p className="state-error" data-testid="md-no-quote">
          {tr(
            "报价暂时取不到，原因见下方。",
            "No quote right now; see the reasons below.",
          )}
        </p>
      )}
      <CandlePanel
        daily={daily}
        hourly={hourly}
        dailySource={src(d.bars_1d.source)}
        hourlySource={src(d.bars_1h.source)}
      />
      <p className="small">
        {tr(
          `期权到期日（${src(d.options.source)}）：`,
          `Option expiries (${src(d.options.source)}): `,
        )}
        {exp.length
          ? tr(
              `${exp.length} 个，最近 ${exp.slice(0, 6).join("、")}`,
              `${exp.length}, nearest ${exp.slice(0, 6).join(", ")}`,
            )
          : tr("没有取到", "none received")}
      </p>
      <ul className="small muted">
        {(["quote", "bars_1d", "bars_1h", "options"] as const).map((k) => (
          <Attempts key={k} name={k} s={d[k] as Section<unknown>} />
        ))}
      </ul>
    </>
  );
}

/** Quote, bars and option expiries for any US symbol, with the source and why others failed. */
export function MarketDataPanel({
  symbol,
  className,
}: {
  symbol: string;
  className?: string;
}) {
  const [res, reload] = useResource(
    (signal) => brokerApi.instrument(symbol, { signal }),
    [symbol],
  );
  return (
    <Panel
      title={tr(
        "行情（长桥 → 盈透 → Yahoo，按需获取）",
        "Market data (Longbridge → IBKR → Yahoo, on demand)",
      )}
      {...(className ? { className } : {})}
    >
      {res.kind === "loading" && (
        <p className="muted">
          {tr(
            `正在向数据源取 ${symbol} 的行情…`,
            `Fetching market data for ${symbol}…`,
          )}
        </p>
      )}
      {res.kind === "error" && (
        <p className="state-error">
          {tr(
            `行情请求失败（${res.error.message}）`,
            `Market data request failed (${res.error.message})`,
          )}
          {res.error.httpStatus === 504
            ? tr(
                "：首次连接数据源较慢，",
                ": the first connection to a data source is slow; ",
              )
            : tr("，", "; ")}
          <button type="button" className="link" onClick={reload}>
            {tr("重试", "Retry")}
          </button>
        </p>
      )}
      {res.kind === "ok" &&
        (res.envelope.data === null ? (
          <p className="state-error" data-testid="md-not-configured">
            {tr(
              `服务器没有启用按需行情数据源：请在 PQP_DATA_SOURCES 里加入 longbridge、ibkr 或 yahoo 后重启服务（${res.envelope.meta.flags.join(", ")}）。`,
              `The server has no on-demand market data source enabled: add longbridge, ibkr or yahoo to PQP_DATA_SOURCES and restart the service (${res.envelope.meta.flags.join(", ")}).`,
            )}
          </p>
        ) : (
          <MarketDataBody d={res.envelope.data} />
        ))}
    </Panel>
  );
}
