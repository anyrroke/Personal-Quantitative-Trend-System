import { api } from "../api/endpoints";
import { CandleChart } from "../components/charts/CandleChart";
import { HintCard } from "../components/HintCard";
import { KeyValues, ObjectView, Panel, RiskView } from "../components/Common";
import { InstrumentPicker } from "../components/InstrumentPicker";
import { OpportunityCard } from "../components/OpportunityCard";
import { ResourceView } from "../components/States";
import { TextStatus } from "../components/StatusBadge";
import { fmtDate, fmtNum, fmtText } from "../format";
import { tr } from "../i18n";
import { href } from "../state/router";
import { useResource } from "../state/useResource";
import { useTopic } from "../state/ws";

export function StockResearchPage({ id }: { id: string | null }) {
  const enabled = id !== null;
  const key = id ?? "";
  const [inst, reloadInst] = useResource(
    (signal) => api.instrument(key, {}, { signal }),
    [key],
    enabled,
  );
  const [bars, reloadBars] = useResource(
    (signal) => api.bars(key, { interval: "1d", limit: 200 }, { signal }),
    [key],
    enabled,
  );
  const [intel, reloadIntel] = useResource(
    (signal) => api.instrumentIntelligence(key, {}, { signal }),
    [key],
    enabled,
  );
  const quote = useTopic(id ? `quotes:${id}` : null);

  return (
    <div className="page">
      <h1>{tr("个股研究", "Stock Research")}</h1>
      <InstrumentPicker page="research" current={id} />
      {!id && (
        <p className="muted">
          {tr(
            "请选择一只股票（或从自选列表打开）。",
            "Choose an instrument (or open one from a watchlist).",
          )}
        </p>
      )}
      {id && (
        <div className="grid">
          <HintCard instrumentRef={id} className="span-2" />
          <Panel title={tr("股票信息", "Instrument")} className="span-2">
            {quote && (
              <p className="small" data-testid="live-quote">
                {tr("实时报价", "Live quote")} {fmtDate(quote.ts)}:{" "}
                {fmtText(quote.data)}
              </p>
            )}
            <ResourceView
              resource={inst}
              what={tr("股票信息", "instrument")}
              onRetry={reloadInst}
            >
              {(d) => (
                <>
                  <KeyValues
                    items={[
                      [tr("代码", "Symbol"), d.symbol],
                      [tr("名称", "Name"), fmtText(d.name)],
                      [tr("资产类型", "Asset type"), fmtText(d.asset_type)],
                      [tr("最新价", "Last"), fmtNum(d.last)],
                      [tr("数据时间", "As of"), fmtDate(d.as_of)],
                    ]}
                  />
                  <p>
                    <a href={href("valuation", String(d.instrument_id))}>
                      {tr("估值（未经验证）", "Valuation (unverified)")}
                    </a>
                  </p>
                  <div className="evidence-cols">
                    <div>
                      <h3>{tr("动量", "Momentum")}</h3>
                      <ObjectView value={d.momentum} />
                    </div>
                    <div>
                      <h3>{tr("买入安全度", "Entry safety")}</h3>
                      <ObjectView value={d.entry_safety} />
                    </div>
                  </div>
                  <h3>{tr("各周期信号", "Period signals")}</h3>
                  {d.periods.length === 0 ? (
                    <p className="muted">
                      {tr("暂无周期信号", "No period signals")}
                    </p>
                  ) : (
                    <div className="table-wrap">
                      <table>
                        <thead>
                          <tr>
                            <th>{tr("周期", "Interval")}</th>
                            <th>{tr("趋势", "Trend")}</th>
                            <th>{tr("状态", "Status")}</th>
                            <th>{tr("标记", "Flags")}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {d.periods.map((p) => (
                            <tr key={p.interval}>
                              <td>{p.interval}</td>
                              <td>{fmtText(p.trend)}</td>
                              <td>
                                <TextStatus value={p.status} />
                              </td>
                              <td>
                                {p.flags.length ? p.flags.join(", ") : "—"}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </>
              )}
            </ResourceView>
          </Panel>
          <Panel title={tr("K 线（日线）", "K-line (1d)")} className="span-2">
            <ResourceView
              resource={bars}
              what={tr("K 线数据", "bars")}
              onRetry={reloadBars}
            >
              {(b) => (
                <CandleChart
                  bars={b}
                  title={tr(`${id} 日 K 线`, `${id} daily K-line`)}
                />
              )}
            </ResourceView>
          </Panel>
          <Panel
            title={tr(
              "信号、风险依据与失效条件",
              "Signals, risk evidence and invalidation",
            )}
            className="span-2"
          >
            <ResourceView
              resource={intel}
              what={tr("研究信号", "intelligence")}
              onRetry={reloadIntel}
            >
              {(d) => (
                <>
                  {d.opportunities.length === 0 ? (
                    <p className="muted">
                      {tr("暂无机会", "No opportunities")}
                    </p>
                  ) : (
                    d.opportunities.map((o, i) => (
                      <OpportunityCard key={`${o.type}-${i}`} o={o} />
                    ))
                  )}
                  <h3>{tr("个股风险", "Stock risk")}</h3>
                  <RiskView risk={d.stock_risk} />
                </>
              )}
            </ResourceView>
          </Panel>
        </div>
      )}
    </div>
  );
}
