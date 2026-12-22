// Live real-provider data pages (Phase 3C-R2 / 3E). Every value shows its source, event time,
// receipt time and quality; nothing is invented when a source is missing (INSUFFICIENT_DATA).
import { useState } from "react";
import { api } from "../api/endpoints";
import type {
  Bar,
  CuratedRow,
  FilingRow,
  GatewayProbe,
  LiveQuote,
  MacroSeriesOut,
  NewsItem,
  StatementRow,
} from "../api/types";
import { Panel } from "../components/Common";
import { CandleChart } from "../components/charts/CandleChart";
import { ResourceView } from "../components/States";
import { TextStatus } from "../components/StatusBadge";
import { fmtDate, fmtInt, fmtNum, fmtText } from "../format";
import { tr } from "../i18n";
import { useAutoRefresh, useResource } from "../state/useResource";

const CATEGORIES = [
  "",
  "EARNINGS",
  "SEC_FILINGS",
  "ANALYST_RATINGS",
  "M_AND_A",
  "PRODUCT_TECHNOLOGY",
  "SEMICONDUCTOR_AI",
  "MACRO_FED",
  "MARKET_WIDE",
  "GEOPOLITICAL_POLICY",
  "COMPANY_NEWS",
];

function age(seconds: number | null): string {
  if (seconds === null) return tr("未知", "unknown");
  if (seconds < 3600)
    return tr(
      `${Math.max(0, Math.round(seconds / 60))} 分钟`,
      `${Math.max(0, Math.round(seconds / 60))} min`,
    );
  if (seconds < 86400)
    return tr(
      `${Math.round(seconds / 3600)} 小时`,
      `${Math.round(seconds / 3600)} h`,
    );
  return tr(
    `${Math.round(seconds / 86400)} 天`,
    `${Math.round(seconds / 86400)} d`,
  );
}

function unknownTime(basis: string): string {
  return tr(`未知（${basis}）`, `unknown (${basis})`);
}

export function LiveMarketPage() {
  const [res, reload] = useResource((signal) => api.liveQuotes({ signal }), []);
  useAutoRefresh(reload, 30_000);
  const [symbol, setSymbol] = useState<string | null>(null);
  return (
    <div className="page">
      <h1>{tr("实时行情", "Live Market")}</h1>
      <ResourceView
        resource={res}
        what={tr("实时报价", "live quotes")}
        onRetry={reload}
      >
        {(rows: LiveQuote[]) => (
          <>
            <Panel
              title={tr(
                "报价（真实数据源，不落库保存）",
                "Quotes (real provider data, not persisted)",
              )}
            >
              <div className="table-wrap">
                <table aria-label={tr("实时报价", "Live quotes")}>
                  <thead>
                    <tr>
                      <th>{tr("代码", "Symbol")}</th>
                      <th className="num">{tr("最新价", "Last")}</th>
                      <th className="num">{tr("昨收", "Prev close")}</th>
                      <th>{tr("来源", "Source")}</th>
                      <th>{tr("行情类型", "Feed")}</th>
                      <th>{tr("事件时间", "Event time")}</th>
                      <th>{tr("接收时间", "Received")}</th>
                      <th>{tr("质量", "Quality")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((q) => (
                      <tr key={`${q.source}:${q.symbol}`}>
                        <td>
                          <button
                            type="button"
                            className="link"
                            onClick={() => setSymbol(q.symbol)}
                          >
                            {q.symbol}
                          </button>
                        </td>
                        <td className="num">{fmtNum(q.last)}</td>
                        <td className="num">{fmtNum(q.prev_close)}</td>
                        <td>{q.source}</td>
                        <td data-testid="feed">{q.feed}</td>
                        <td>
                          {q.event_time
                            ? fmtDate(q.event_time)
                            : unknownTime(q.timestamp_basis)}
                        </td>
                        <td>{fmtDate(q.received_at)}</td>
                        <td>
                          <TextStatus value={q.quality} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Panel>
            <CuratedPanel />
            {symbol && <LiveBarsPanel symbol={symbol} />}
          </>
        )}
      </ResourceView>
    </div>
  );
}

function pct(v: number | null): string {
  return v === null ? "—" : `${v > 0 ? "+" : ""}${fmtNum(v, 3)}%`;
}

export function CuratedPanel() {
  const [res, reload] = useResource((signal) => api.curated({ signal }), []);
  useAutoRefresh(reload, 30_000);
  return (
    <ResourceView
      resource={res}
      what={tr("精选报价", "curated quotes")}
      onRetry={reload}
    >
      {(c) =>
        !c ? null : (
          <Panel
            title={tr(
              `精选报价（${c.rule_version ?? "-"}；数据源：${c.providers.join(", ")}）`,
              `Curated quotes (${c.rule_version ?? "-"}; providers: ${c.providers.join(", ")})`,
            )}
          >
            <div className="table-wrap">
              <table aria-label={tr("精选报价", "Curated quotes")}>
                <thead>
                  <tr>
                    <th>{tr("代码", "Symbol")}</th>
                    <th className="num">{tr("精选价", "Curated")}</th>
                    <th>{tr("选用的数据源", "Selected provider")}</th>
                    <th>{tr("行情类型", "Feed")}</th>
                    <th>{tr("事件时间", "Event time")}</th>
                    <th>{tr("选择理由", "Selection reason")}</th>
                    <th>{tr("备选", "Alternatives")}</th>
                  </tr>
                </thead>
                <tbody>
                  {c.quotes.map((r: CuratedRow) => (
                    <tr key={r.instrument_id} data-testid="curated-row">
                      <td>{r.symbol}</td>
                      <td className="num">
                        {r.selected ? fmtNum(r.selected.last) : "—"}
                      </td>
                      <td data-testid="selected-provider">
                        {r.selected ? (
                          r.selected.provider
                        ) : (
                          <TextStatus value={r.status} />
                        )}
                      </td>
                      <td>{r.selected?.feed ?? "—"}</td>
                      <td>
                        {r.selected
                          ? r.selected.event_time
                            ? fmtDate(r.selected.event_time)
                            : unknownTime(r.selected.timestamp_basis)
                          : "—"}
                      </td>
                      <td>
                        {r.selection_reason}
                        {r.findings.length > 0 && (
                          <div className="notice notice-warn">
                            {r.findings.join("; ")}
                          </div>
                        )}
                      </td>
                      <td>
                        {r.alternatives.length === 0
                          ? tr("无", "none")
                          : r.alternatives.map((a) => (
                              <div key={a.provider} data-testid="alternative">
                                {a.provider} {fmtNum(a.last)} ({a.feed},{" "}
                                {pct(a.difference_pct)}): {a.reason}
                              </div>
                            ))}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>
        )
      }
    </ResourceView>
  );
}

export function GatewayPanel({
  name,
  entry,
}: {
  name: string;
  entry: {
    status?: string;
    gateway?: GatewayProbe;
    api_state?: string;
    last_success?: string | null;
    consecutive_failures?: number;
    last_error?: string | null;
  };
}) {
  const g = entry.gateway;
  if (!g) return null;
  return (
    <div className="gateway" data-testid={`gateway-${name}`}>
      <h3>{tr("盈透 IBKR / IB Gateway", "IBKR / IB Gateway")}</h3>
      <dl className="kv">
        <dt>{tr("网关状态", "Gateway state")}</dt>
        <dd data-testid="gateway-state">{g.state}</dd>
        <dt>{tr("已安装", "Installed")}</dt>
        <dd>
          {g.installed
            ? `${tr("是", "yes")}${g.version ? ` (${g.version})` : ""}`
            : tr("否", "no")}
        </dd>
        <dt>{tr("进程", "Process")}</dt>
        <dd>{g.process ?? tr("未运行", "not running")}</dd>
        <dt>{tr("API 端口", "API port")}</dt>
        <dd>
          {g.host}:{g.port}{" "}
          {g.port_open === null
            ? tr("（未检查）", "(not checked)")
            : g.port_open
              ? tr("有响应", "answers")
              : tr("无响应", "no answer")}
        </dd>
        <dt>{tr("API 连接", "API connection")}</dt>
        <dd>{entry.api_state ?? tr("未连接", "not connected")}</dd>
        <dt>{tr("环境", "Environment")}</dt>
        <dd>{g.environment}</dd>
        <dt>{tr("只读", "Read-only")}</dt>
        <dd>
          {tr(
            `客户端以只读方式连接；网关设置为 ${g.read_only}`,
            `client connects read-only; gateway setting ${g.read_only}`,
          )}
        </dd>
        <dt>{tr("最近一次成功调用", "Last successful call")}</dt>
        <dd>
          {entry.last_success
            ? fmtDate(entry.last_success)
            : tr("从未", "never")}
        </dd>
        <dt>{tr("连续失败次数", "Consecutive failures")}</dt>
        <dd>{entry.consecutive_failures ?? 0}</dd>
      </dl>
      {g.guide && (
        <p className="notice notice-warn" data-testid="gateway-guide">
          {g.guide}
        </p>
      )}
      {!g.installed && (
        <p>
          <a
            href={g.official_download}
            target="_blank"
            rel="noopener noreferrer"
          >
            {tr(
              "IB Gateway 官方下载（盈透证券 Interactive Brokers）",
              "Official IB Gateway download (Interactive Brokers)",
            )}
          </a>
        </p>
      )}
    </div>
  );
}

function LiveBarsPanel({ symbol }: { symbol: string }) {
  const [res, reload] = useResource(
    (signal) => api.liveBars(symbol, { signal }),
    [symbol],
  );
  return (
    <ResourceView
      resource={res}
      what={tr(`${symbol} 历史数据`, `${symbol} history`)}
      onRetry={reload}
    >
      {(b) => {
        if (!b)
          return (
            <p className="muted">
              {tr(
                `尚未采集 ${symbol} 的历史数据。`,
                `No history collected for ${symbol}.`,
              )}
            </p>
          );
        const today = new Date(new Date().toISOString().slice(0, 10));
        const bars: Bar[] = b.bars.map((x) => ({
          ...x,
          is_final: new Date(x.ts) < today,
        }));
        return (
          <Panel
            title={tr(
              `${symbol} 日 K 线（${b.source}，${b.adjustment}）`,
              `${symbol} daily bars (${b.source}, ${b.adjustment})`,
            )}
          >
            <CandleChart
              bars={bars.slice(-120)}
              title={`${symbol} ${b.interval}`}
            />
            <p className="muted">
              {tr(
                `${b.bars.length} 根 K 线；时间规则：${b.bar_time_rule}；行情类型 ${b.feed}。`,
                `${b.bars.length} bars; time rule: ${b.bar_time_rule}; feed ${b.feed}.`,
              )}
            </p>
          </Panel>
        );
      }}
    </ResourceView>
  );
}

export function NewsPage() {
  const [symbol, setSymbol] = useState("");
  const [category, setCategory] = useState("");
  const [provider, setProvider] = useState("");
  const [res, reload] = useResource(
    (signal) =>
      api.news(
        { symbol: symbol || null, category: category || null, limit: 100 },
        { signal },
      ),
    [symbol, category],
  );
  useAutoRefresh(reload, 60_000);
  return (
    <div className="page">
      <h1>{tr("新闻", "News")}</h1>
      <div className="filters">
        <label>
          {tr("代码", "Symbol")}{" "}
          <input
            value={symbol}
            maxLength={16}
            onChange={(e) => setSymbol(e.target.value.toUpperCase())}
          />
        </label>
        <label>
          {tr("类别", "Category")}{" "}
          <select
            value={category}
            onChange={(e) => setCategory(e.target.value)}
          >
            {CATEGORIES.map((c) => (
              <option key={c} value={c}>
                {c || tr("全部", "All")}
              </option>
            ))}
          </select>
        </label>
        <label>
          {tr("数据源", "Provider")}{" "}
          <input
            value={provider}
            maxLength={32}
            onChange={(e) => setProvider(e.target.value.toLowerCase())}
          />
        </label>
      </div>
      <ResourceView resource={res} what={tr("新闻", "news")} onRetry={reload}>
        {(items: NewsItem[], env) => (
          <>
            <NewsModeNotice flags={env.meta.flags} />
            <ul className="news-list" aria-label={tr("新闻", "News")}>
              {items
                .filter((n) => !provider || n.provider.includes(provider))
                .map((n) => (
                  <li key={n.id} data-testid="news-item">
                    <a
                      href={n.url ?? undefined}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      {n.headline}
                    </a>
                    <div className="muted">
                      {fmtText(n.source_name)} {tr("经由", "via")} {n.provider}{" "}
                      · {tr("发布于", "published")}{" "}
                      {n.published_at
                        ? fmtDate(n.published_at)
                        : tr("时间未知", "time unknown")}{" "}
                      (
                      {tr(
                        `${age(n.age_seconds)}前`,
                        `${age(n.age_seconds)} ago`,
                      )}
                      ) · {tr("获取于", "fetched")} {fmtDate(n.fetched_at)} ·{" "}
                      <TextStatus value={n.quality} />
                    </div>
                    <div className="muted">
                      {Object.entries(n.symbols)
                        .map(
                          ([s, basis]) =>
                            `${s}${basis === "TEXT_MATCH" ? "?" : ""}`,
                        )
                        .join(" ")}
                      {" · "}
                      {n.categories.join(", ")} ({n.category_basis}) ·{" "}
                      {tr("情绪：", "sentiment:")}{" "}
                      {n.sentiment_provider
                        ? `${n.sentiment_label} (${n.sentiment_provider})`
                        : "NOT_AVAILABLE"}
                    </div>
                    {n.other_sources && n.other_sources.length > 0 && (
                      <div className="muted" data-testid="other-sources">
                        {tr("其他报道来源：", "Also reported by:")}{" "}
                        {n.other_sources.map((o, i) => (
                          <span key={i}>
                            {i > 0 && ", "}
                            {o.url ? (
                              <a
                                href={o.url}
                                target="_blank"
                                rel="noopener noreferrer"
                              >
                                {fmtText(o.source_name)} {tr("经由", "via")}{" "}
                                {o.provider}
                              </a>
                            ) : (
                              `${fmtText(o.source_name)} ${tr("经由", "via")} ${o.provider}`
                            )}
                          </span>
                        ))}
                      </div>
                    )}
                  </li>
                ))}
            </ul>
          </>
        )}
      </ResourceView>
    </div>
  );
}

export function OptionsPage() {
  const [symbol, setSymbol] = useState("SPY");
  const [res, reload] = useResource(
    (signal) => api.options(symbol, { signal }),
    [symbol],
  );
  return (
    <div className="page">
      <h1>{tr("期权", "Options")}</h1>
      <label>
        {tr("标的", "Underlying")}{" "}
        <select value={symbol} onChange={(e) => setSymbol(e.target.value)}>
          {["SPY", "QQQ", "NVDA"].map((s) => (
            <option key={s}>{s}</option>
          ))}
        </select>
      </label>
      <ResourceView
        resource={res}
        what={tr("期权链", "option chain")}
        onRetry={reload}
      >
        {(ch) =>
          !ch ? (
            <p className="muted">
              {tr(
                `尚未采集 ${symbol} 的期权链。`,
                `No chain collected for ${symbol}.`,
              )}
            </p>
          ) : (
            <Panel
              title={tr(
                `${ch.underlying} ${ch.expiry}（${ch.source}，接收于 ${fmtDate(ch.received_at)}）`,
                `${ch.underlying} ${ch.expiry} (${ch.source}, received ${fmtDate(ch.received_at)})`,
              )}
            >
              <div className="table-wrap">
                <table aria-label={tr("期权链", "Option chain")}>
                  <thead>
                    <tr>
                      <th>{tr("类型", "Right")}</th>
                      <th className="num">{tr("行权价", "Strike")}</th>
                      <th className="num">{tr("买价", "Bid")}</th>
                      <th className="num">{tr("卖价", "Ask")}</th>
                      <th className="num">{tr("最新价", "Last")}</th>
                      <th className="num">{tr("隐含波动率", "IV")}</th>
                      <th className="num">{tr("未平仓量", "Open int.")}</th>
                      <th>{tr("最近成交", "Last trade")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {ch.contracts.map((c) => (
                      <tr key={c.contract}>
                        <td>{c.right}</td>
                        <td className="num">{fmtNum(c.strike)}</td>
                        <td className="num">{fmtNum(c.bid)}</td>
                        <td className="num">{fmtNum(c.ask)}</td>
                        <td className="num">{fmtNum(c.last)}</td>
                        <td className="num">
                          {fmtNum(c.implied_volatility, 3)}
                        </td>
                        <td className="num">{fmtInt(c.open_interest)}</td>
                        <td>{fmtDate(c.last_trade_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Panel>
          )
        }
      </ResourceView>
    </div>
  );
}

export function PredictionMarketsPage() {
  const [res, reload] = useResource(
    (signal) => api.predictionMarkets({ signal }),
    [],
  );
  useAutoRefresh(reload, 60_000);
  return (
    <div className="page">
      <h1>{tr("预测市场", "Prediction Markets")}</h1>
      <ResourceView
        resource={res}
        what={tr("预测市场", "prediction markets")}
        onRetry={reload}
      >
        {(pm) =>
          !pm ? null : (
            <Panel
              title={tr(
                `Kalshi（接收于 ${fmtDate(pm.received_at)}）`,
                `Kalshi (received ${fmtDate(pm.received_at)})`,
              )}
            >
              <p className="notice notice-warn" data-testid="not-forecast">
                {pm.note}
              </p>
              <div className="table-wrap">
                <table aria-label={tr("预测市场", "Prediction markets")}>
                  <thead>
                    <tr>
                      <th>{tr("市场", "Market")}</th>
                      <th>{tr("结果", "Outcome")}</th>
                      <th className="num">{tr("YES 买价", "YES bid")}</th>
                      <th className="num">{tr("YES 卖价", "YES ask")}</th>
                      <th className="num">
                        {tr("价格隐含概率", "Price-implied")}
                      </th>
                      <th>{tr("更新时间", "Updated")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pm.markets.map((m) => (
                      <tr key={m.ticker}>
                        <td>{fmtText(m.title)}</td>
                        <td>{fmtText(m.outcome)}</td>
                        <td className="num">{fmtNum(m.yes_bid)}</td>
                        <td className="num">{fmtNum(m.yes_ask)}</td>
                        <td className="num">
                          {m.implied_probability === null
                            ? "—"
                            : `${fmtNum(m.implied_probability * 100, 1)}%`}
                        </td>
                        <td>{fmtDate(m.updated_time)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Panel>
          )
        }
      </ResourceView>
    </div>
  );
}

export function DataSourcesPanel() {
  const [res, reload] = useResource(
    (signal) => api.dataSources({ signal }),
    [],
  );
  return (
    <ResourceView
      resource={res}
      what={tr("数据源", "data sources")}
      onRetry={reload}
    >
      {(d) => (
        <Panel title={tr("数据源", "Data sources")}>
          <div className="table-wrap">
            <table aria-label={tr("数据源", "Data sources")}>
              <thead>
                <tr>
                  <th>{tr("数据源", "Provider")}</th>
                  <th>{tr("状态", "Status")}</th>
                  <th>{tr("健康度", "Health")}</th>
                  <th>{tr("详情", "Detail")}</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(d.sources).map(([name, s]) => (
                  <tr key={name} data-testid={`source-${name}`}>
                    <td>{name}</td>
                    <td>
                      <TextStatus value={s.status ?? s.collection ?? null} />
                    </td>
                    <td>{fmtText(s.health)}</td>
                    <td>{fmtText(s.detail)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {Object.entries(d.sources).map(([name, s]) =>
            s.gateway ? (
              <GatewayPanel key={name} name={name} entry={s} />
            ) : null,
          )}
          {d.watchlist_basis && (
            <p className="muted">
              {tr("自选列表：", "Watch list: ")}
              {d.watchlist_basis}
            </p>
          )}
        </Panel>
      )}
    </ResourceView>
  );
}

export function NewsModeNotice({ flags }: { flags: string[] }) {
  if (flags.includes("SINGLE_PROVIDER_MODE"))
    return (
      <p className="notice notice-warn" data-testid="news-mode">
        {tr(
          "SINGLE_PROVIDER_MODE：只配置了一个新闻数据源，没有备用来源。",
          "SINGLE_PROVIDER_MODE: only one news provider is configured; there is no backup source.",
        )}
      </p>
    );
  if (flags.includes("FAILOVER_NOT_VERIFIED"))
    return (
      <p className="notice notice-warn" data-testid="news-mode">
        {tr(
          "FAILOVER_NOT_VERIFIED：配置了多个新闻数据源，但它们之间的自动切换尚未用真实数据源验证过。",
          "FAILOVER_NOT_VERIFIED: several news providers are configured; switching between them has not been verified with real providers.",
        )}
      </p>
    );
  return null;
}

function Sparkline({ values }: { values: (number | null)[] }) {
  const pts = values
    .map((v, i) => [i, v] as const)
    .filter((p): p is readonly [number, number] => p[1] !== null);
  if (pts.length < 2) return null;
  const ys = pts.map((p) => p[1]);
  const lo = Math.min(...ys),
    hi = Math.max(...ys),
    span = hi - lo || 1,
    n = values.length - 1 || 1;
  const d = pts
    .map(
      ([i, v], k) =>
        `${k ? "L" : "M"}${((i / n) * 100).toFixed(1)},${(28 - ((v - lo) / span) * 26).toFixed(1)}`,
    )
    .join(" ");
  return (
    <svg
      viewBox="0 0 100 30"
      className="sparkline"
      role="img"
      aria-label={tr("历史走势", "history")}
    >
      <path d={d} fill="none" stroke="currentColor" />
    </svg>
  );
}

export function MacroPage() {
  const [res, reload] = useResource((signal) => api.macro({ signal }), []);
  return (
    <div className="page">
      <h1>{tr("宏观", "Macro")}</h1>
      <ResourceView
        resource={res}
        what={tr("宏观数据序列", "macro series")}
        onRetry={reload}
      >
        {(m) =>
          !m ? null : (
            <Panel
              title={tr(
                `FRED 数据序列（已采集 ${m.collected} 个）- ${m.note}`,
                `FRED series (${m.collected} collected) - ${m.note}`,
              )}
            >
              <div className="table-wrap">
                <table aria-label={tr("宏观数据序列", "Macro series")}>
                  <thead>
                    <tr>
                      <th>{tr("序列", "Series")}</th>
                      <th>{tr("单位", "Units")}</th>
                      <th className="num">{tr("最新值", "Latest")}</th>
                      <th>{tr("观测期", "Observation")}</th>
                      <th>{tr("版本（发布日）", "Vintage (released)")}</th>
                      <th>{tr("接收时间", "Received")}</th>
                      <th>{tr("历史走势", "History")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {m.series.map((x: MacroSeriesOut) => (
                      <tr
                        key={x.series_id}
                        data-testid={`macro-${x.series_id}`}
                      >
                        <td>
                          {x.series_id}{" "}
                          <span className="muted">
                            {x.name} ({x.frequency}, {x.seasonal_adjustment})
                          </span>
                        </td>
                        <td>{x.units}</td>
                        <td className="num">
                          {x.latest ? fmtNum(x.latest.value, 3) : "—"}
                        </td>
                        <td>
                          {x.latest?.date ?? tr("未采集", "not collected")}
                        </td>
                        <td>{x.latest?.vintage_date ?? "—"}</td>
                        <td>{fmtDate(x.received_at)}</td>
                        <td>
                          <Sparkline
                            values={x.observations.map((o) => o.value)}
                          />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="muted">
                {tr(
                  "观测期 = 该数值描述的时间段；版本 = FRED 发布该数值的日期；接收时间 = 本服务获取它的时间。",
                  "Observation date = the period the value describes; vintage = when FRED published that value; received = when this server fetched it.",
                )}
              </p>
            </Panel>
          )
        }
      </ResourceView>
    </div>
  );
}

export function FilingsPage() {
  const [symbol, setSymbol] = useState("");
  const [form, setForm] = useState("");
  const [res, reload] = useResource(
    (signal) => api.filings(symbol || null, { signal }),
    [symbol],
  );
  return (
    <div className="page">
      <h1>{tr("SEC 公告文件", "SEC Filings")}</h1>
      <div className="filters">
        <label>
          {tr("代码", "Symbol")}{" "}
          <input
            value={symbol}
            maxLength={16}
            onChange={(e) => setSymbol(e.target.value.toUpperCase())}
          />
        </label>
        <label>
          {tr("表格类型", "Form")}{" "}
          <select value={form} onChange={(e) => setForm(e.target.value)}>
            {["", "10-K", "10-Q", "8-K", "DEF 14A", "S-1", "20-F", "6-K"].map(
              (f) => (
                <option key={f} value={f}>
                  {f || tr("全部", "All")}
                </option>
              ),
            )}
          </select>
        </label>
      </div>
      <ResourceView
        resource={res}
        what={tr("公告文件", "filings")}
        onRetry={reload}
      >
        {(f) =>
          !f ? null : (
            <Panel
              title={tr(
                `EDGAR 公告文件（${f.source ?? "无来源"}）`,
                `EDGAR filings (${f.source ?? "no source"})`,
              )}
            >
              <div className="table-wrap">
                <table aria-label={tr("SEC 公告文件", "SEC filings")}>
                  <thead>
                    <tr>
                      <th>{tr("代码", "Symbol")}</th>
                      <th>{tr("表格类型", "Form")}</th>
                      <th>{tr("报告期", "Period")}</th>
                      <th>{tr("提交时间", "Filed")}</th>
                      <th>{tr("公开时间", "Public from")}</th>
                      <th>{tr("事项", "Items")}</th>
                      <th>{tr("文件编号", "Accession")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {f.filings
                      .filter(
                        (r: FilingRow) =>
                          !form || r.form.replace("/A", "") === form,
                      )
                      .map((r: FilingRow) => (
                        <tr key={r.accession_no} data-testid="filing">
                          <td>{r.symbol}</td>
                          <td>
                            {r.form}
                            {r.is_amendment
                              ? tr("（修订）", " (amendment)")
                              : ""}
                          </td>
                          <td>{r.period_of_report ?? "—"}</td>
                          <td>{fmtDate(r.filed_at)}</td>
                          <td>{fmtDate(r.published_at)}</td>
                          <td>{fmtText(r.items)}</td>
                          <td>
                            {r.url ? (
                              <a
                                href={r.url}
                                target="_blank"
                                rel="noopener noreferrer"
                              >
                                {r.accession_no}
                              </a>
                            ) : (
                              r.accession_no
                            )}
                          </td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>
              <p className="muted">
                {tr(
                  `${f.time_rule}。CIK 来自种子文件（每行的核验情况见 API）。`,
                  `${f.time_rule}. CIKs come from the seed file (verification shown per row in the API).`,
                )}
              </p>
            </Panel>
          )
        }
      </ResourceView>
    </div>
  );
}

const KEY_LINES: Record<string, string[]> = {
  income: [
    "revenue",
    "grossProfit",
    "operatingIncome",
    "netIncome",
    "eps",
    "epsDiluted",
  ],
  balance: [
    "totalAssets",
    "totalLiabilities",
    "totalStockholdersEquity",
    "cashAndCashEquivalents",
    "totalDebt",
  ],
  cashflow: [
    "operatingCashFlow",
    "capitalExpenditure",
    "freeCashFlow",
    "commonDividendsPaid",
  ],
};

/** Display name of a statement kind (the key itself stays the server's). */
function statementTitle(kind: string): string {
  const zh: Record<string, string> = {
    income: "利润表",
    balance: "资产负债表",
    cashflow: "现金流量表",
  };
  return tr(
    `${zh[kind] ?? kind}（年度，按原始披露）`,
    `${kind} statement (annual, as reported)`,
  );
}

export function FinancialsPage() {
  const [symbol, setSymbol] = useState("NVDA");
  const [input, setInput] = useState("NVDA");
  const [res, reload] = useResource(
    (signal) => api.financials(symbol, { signal }),
    [symbol],
  );
  return (
    <div className="page">
      <h1>{tr("公司财务", "Company Financials")}</h1>
      <form
        className="filters"
        onSubmit={(e) => {
          e.preventDefault();
          setSymbol(input);
        }}
      >
        <label>
          {tr("代码", "Symbol")}{" "}
          <input
            value={input}
            maxLength={16}
            onChange={(e) => setInput(e.target.value.toUpperCase())}
          />
        </label>
        <button type="submit">{tr("查看", "Show")}</button>
      </form>
      <ResourceView
        resource={res}
        what={tr(`${symbol} 财务数据`, `${symbol} financials`)}
        onRetry={reload}
      >
        {(f) =>
          !f ? null : (
            <>
              {f.profile && (
                <Panel
                  title={tr(
                    `${fmtText(f.profile.name)}（${f.source}，接收于 ${fmtDate(f.received_at)}）`,
                    `${fmtText(f.profile.name)} (${f.source}, received ${fmtDate(f.received_at)})`,
                  )}
                >
                  <p>
                    {fmtText(f.profile.sector)} · {fmtText(f.profile.industry)}{" "}
                    · {fmtText(f.profile.exchange)} ·{" "}
                    {fmtText(f.profile.currency)}
                  </p>
                </Panel>
              )}
              {Object.entries(f.statements).map(([kind, rows]) => (
                <Panel key={kind} title={statementTitle(kind)}>
                  <div className="table-wrap">
                    <table aria-label={tr(`${kind} 报表`, `${kind} statement`)}>
                      <thead>
                        <tr>
                          <th>{tr("项目", "Line")}</th>
                          {rows.map((r: StatementRow) => (
                            <th
                              key={r.period_end ?? r.fiscal_year ?? ""}
                              className="num"
                            >
                              {r.fiscal_year ?? r.period_end}
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {(KEY_LINES[kind] ?? []).map((line) => (
                          <tr key={line}>
                            <td>{line}</td>
                            {rows.map((r: StatementRow) => (
                              <td key={r.period_end ?? ""} className="num">
                                {fmtNum(r.values[line] ?? null, 0)}
                              </td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <p className="muted">
                    {tr(
                      `提交日期 ${rows.map((r: StatementRow) => r.filing_date ?? "?").join(", ")}；受理时间按数据商原样保留（数据商未注明时区）。`,
                      `Filed ${rows.map((r: StatementRow) => r.filing_date ?? "?").join(", ")}; acceptance times kept as delivered (zone not specified by the vendor).`,
                    )}
                  </p>
                </Panel>
              ))}
            </>
          )
        }
      </ResourceView>
    </div>
  );
}

function CountList({ counts }: { counts: Record<string, number> }) {
  const entries = Object.entries(counts);
  return (
    <>
      {entries.length ? entries.map(([k, v]) => `${k} ${v}`).join(" · ") : "—"}
    </>
  );
}

export function DataQualityPage() {
  const [res, reload] = useResource(
    (signal) => api.dataQuality({ signal }),
    [],
  );
  useAutoRefresh(reload, 60_000);
  return (
    <div className="page">
      <h1>{tr("数据质量", "Data Quality")}</h1>
      <ResourceView
        resource={res}
        what={tr("数据质量", "data quality")}
        onRetry={reload}
      >
        {(q) =>
          !q ? null : (
            <>
              <Panel
                title={tr(
                  "汇总（本服务进程）",
                  "Summary (this server process)",
                )}
              >
                <div className="table-wrap">
                  <table aria-label={tr("质量汇总", "Quality summary")}>
                    <thead>
                      <tr>
                        <th>{tr("数据集", "Data set")}</th>
                        <th className="num">{tr("条数", "Items")}</th>
                        <th>{tr("质量", "Quality")}</th>
                        <th>{tr("其他", "Other")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr>
                        <td>{tr("报价", "Quotes")}</td>
                        <td className="num">{q.quotes.total}</td>
                        <td>
                          <CountList counts={q.quotes.by_quality} />
                        </td>
                        <td>
                          {tr("行情类型：", "feed: ")}
                          <CountList counts={q.quotes.by_feed} />
                          {tr("；时间：", "; time: ")}
                          <CountList counts={q.quotes.by_timestamp_basis} />
                        </td>
                      </tr>
                      <tr>
                        <td>{tr("日 K 线", "Daily bars")}</td>
                        <td className="num">{q.bars.series}</td>
                        <td>
                          <CountList counts={q.bars.by_quality} />
                        </td>
                        <td>{tr("序列", "series")}</td>
                      </tr>
                      <tr>
                        <td>{tr("新闻", "News")}</td>
                        <td className="num">{q.news.stories}</td>
                        <td>
                          <CountList counts={q.news.by_quality} />
                        </td>
                        <td>
                          {tr("时间：", "time: ")}
                          <CountList counts={q.news.by_time_basis} />
                          {tr("；标记：", "; flags: ")}
                          <CountList counts={q.news.flags} />
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </Panel>
              <Panel title={tr("数据源健康度", "Provider health")}>
                <ul>
                  {q.providers.map((p) => (
                    <li key={p.provider}>
                      {p.provider}: <TextStatus value={p.status} />{" "}
                      {p.conditions.join(", ")}
                    </li>
                  ))}
                </ul>
                {Object.keys(q.job_errors).length > 0 && (
                  <div className="notice notice-warn">
                    {tr("任务错误：", "Job errors: ")}
                    {Object.entries(q.job_errors)
                      .map(([k, v]) => `${k}: ${v}`)
                      .join("; ")}
                  </div>
                )}
              </Panel>
              {q.news_failover_events.length > 0 && (
                <Panel title={tr("新闻数据源切换记录", "News failover events")}>
                  <ul>
                    {q.news_failover_events.map((e, i) => (
                      <li key={i}>
                        {fmtDate(e.at)} {e.kind} {e.from ?? "—"} → {e.to ?? "—"}
                        : {e.reason}
                      </li>
                    ))}
                  </ul>
                </Panel>
              )}
              <Panel title={tr("各代码的日 K 线", "Daily bars by symbol")}>
                <div className="table-wrap">
                  <table aria-label={tr("K 线质量", "Bar quality")}>
                    <thead>
                      <tr>
                        <th>{tr("代码", "Symbol")}</th>
                        <th>{tr("质量", "Quality")}</th>
                        <th>{tr("最新 K 线", "Last bar")}</th>
                        <th>{tr("接收时间", "Received")}</th>
                        <th>{tr("行情类型", "Feed")}</th>
                        <th className="num">{tr("新增", "New")}</th>
                        <th className="num">{tr("重复", "Dup.")}</th>
                        <th>{tr("错误", "Error")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {q.bars.rows.map((r) => (
                        <tr key={r.symbol}>
                          <td>{r.symbol}</td>
                          <td>
                            <TextStatus value={r.quality} />
                          </td>
                          <td>{fmtDate(r.event_time)}</td>
                          <td>{fmtDate(r.received_at)}</td>
                          <td>{fmtText(r.feed)}</td>
                          <td className="num">{r.new}</td>
                          <td className="num">{r.duplicates}</td>
                          <td>{fmtText(r.error)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Panel>
            </>
          )
        }
      </ResourceView>
    </div>
  );
}
