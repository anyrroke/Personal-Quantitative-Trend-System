// Deep OTM scanner (otm-scan-v1, 2026-12-22). Every number comes from the server's deterministic
// engine (pqp.options_edge.otm); this page only filters by sending query parameters and renders.
// Missing values show as "—"; a missing data source is shown as such, never as zero rows.
import { useEffect, useState, type FormEvent } from "react";
import {
  OTM_COLLECTING,
  OTM_SORTS,
  otmApi,
  type OtmClass,
  type OtmDetail,
  type OtmQuery,
  type OtmScanOut,
  type OtmSort,
} from "../api/otmScan";
import { pick, tr } from "../i18n";
import { fmtDate, fmtInt, fmtNum, fmtPctUnits, fmtRatio } from "../format";
import { useResource } from "../state/useResource";
import { Panel } from "./Common";
import { FlagList } from "./FlagList";
import { ResourceView } from "./States";

const QUICK = ["MU", "NVDA", "AMD", "MRVL", "SPY", "QQQ"];
const FILTER_CLASSES: OtmClass[] = [
  "NEAR_ATM",
  "OTM",
  "DEEP_OTM",
  "VERY_DEEP_OTM",
  "EXTREME_OTM",
  "ITM",
];

export function classLabel(c: string): string {
  const t: Record<string, [string, string]> = {
    NEAR_ATM: ["平值附近", "Near ATM"],
    OTM: ["虚值", "OTM"],
    DEEP_OTM: ["深度虚值", "Deep OTM"],
    VERY_DEEP_OTM: ["很深虚值", "Very deep OTM"],
    EXTREME_OTM: ["极深虚值", "Extreme OTM"],
    ITM: ["实值", "ITM"],
    DEEP_ITM: ["深度实值", "Deep ITM"],
    VERY_DEEP_ITM: ["很深实值", "Very deep ITM"],
    EXTREME_ITM: ["极深实值", "Extreme ITM"],
    UNCLASSIFIED: ["无法分类（缺 Delta）", "Unclassified (no delta)"],
    DELTA_UNAVAILABLE: ["缺 Delta", "Delta unavailable"],
  };
  const p = t[c];
  return p ? pick(p[0], p[1]) : c;
}

export function signalLabel(s: string): string {
  const t: Record<string, [string, string]> = {
    LOW_DELTA_LARGE_CALL: [
      "极低 Delta 看涨大额成交",
      "Large low-delta call trading",
    ],
    LOW_DELTA_LARGE_PUT: [
      "极低 Delta 看跌大额成交",
      "Large low-delta put trading",
    ],
    OTM_VOLUME_SURGE: [
      "虚值成交量突增（量/未平仓高）",
      "OTM volume surge (high vol/OI)",
    ],
    VOLUME_ABOVE_HISTORY: ["成交量远超历史均值", "Volume far above history"],
    OI_CHANGE: ["未平仓量明显变化", "Open interest changed sharply"],
    STRIKE_CLUSTER: ["多个执行价集中成交", "Activity clustered across strikes"],
    CONSECUTIVE_STRIKES: [
      "同一到期日连续执行价异动",
      "Consecutive strikes active",
    ],
    IV_JUMP: ["隐含波动率突然上升", "IV jumped"],
    PRICE_AND_VOLUME_SPIKE: [
      "价格和成交量同时异常",
      "Price and volume spike together",
    ],
  };
  const p = t[s];
  return p ? pick(p[0], p[1]) : s;
}

function activityLabel(a: string): string {
  return a === "LARGE"
    ? tr("大额成交", "Large")
    : a === "UNUSUAL"
      ? tr("异常成交", "Unusual")
      : tr("普通成交", "Normal");
}

function directionLabel(d: string): string {
  return d === "BUY"
    ? tr("主动买入", "Buyer-initiated")
    : d === "SELL"
      ? tr("主动卖出", "Seller-initiated")
      : tr("方向无法确认", "Direction unknown");
}

function typeLabel(t: string): string {
  return t === "CALL" ? tr("看涨", "Call") : tr("看跌", "Put");
}

function num(v: string): number | undefined {
  if (v.trim() === "") return undefined;
  const n = Number(v);
  return Number.isFinite(n) ? n : undefined;
}

function usd(v: number | null | undefined): string {
  return v === null || v === undefined || !Number.isFinite(v)
    ? "—"
    : `$${fmtInt(v)}`;
}

interface Draft {
  symbol: string;
  type: "" | "CALL" | "PUT";
  classes: OtmClass[];
  deltaMin: string;
  deltaMax: string;
  dteMin: string;
  dteMax: string;
  ivMin: string;
  ivMax: string;
  minPremium: string;
  minVolOi: string;
  signalsOnly: boolean;
  sort: OtmSort;
  ascending: boolean;
}

const EMPTY: Draft = {
  symbol: "",
  type: "",
  classes: ["DEEP_OTM", "VERY_DEEP_OTM", "EXTREME_OTM"],
  deltaMin: "",
  deltaMax: "",
  dteMin: "",
  dteMax: "",
  ivMin: "",
  ivMax: "",
  minPremium: "",
  minVolOi: "",
  signalsOnly: false,
  sort: "premium",
  ascending: false,
};

function toQuery(d: Draft): OtmQuery {
  const ivMin = num(d.ivMin);
  const ivMax = num(d.ivMax);
  return {
    ...(d.type ? { option_type: d.type } : {}),
    classes: d.classes,
    delta_min: num(d.deltaMin),
    delta_max: num(d.deltaMax),
    dte_min: num(d.dteMin),
    dte_max: num(d.dteMax),
    iv_min: ivMin === undefined ? undefined : ivMin / 100, // the form takes IV in percent
    iv_max: ivMax === undefined ? undefined : ivMax / 100,
    min_premium: num(d.minPremium),
    min_vol_oi: num(d.minVolOi),
    signals_only: d.signalsOnly,
    sort: d.sort,
    ascending: d.ascending,
    limit: 200,
  };
}

function sortLabel(s: OtmSort): string {
  const t: Record<OtmSort, [string, string]> = {
    premium: ["权利金", "Premium"],
    delta: ["Delta", "Delta"],
    volume: ["成交量", "Volume"],
    otm: ["虚值幅度 OTM%", "OTM%"],
    iv: ["隐含波动率", "IV"],
    dte: ["剩余天数", "DTE"],
    vol_oi: ["成交量/未平仓", "Volume / OI"],
  };
  return pick(t[s][0], t[s][1]);
}

export function DeepOtmScanner({
  initialSymbol = "",
}: {
  initialSymbol?: string;
}) {
  const [draft, setDraft] = useState<Draft>({
    ...EMPTY,
    symbol: initialSymbol,
  });
  const [run, setRun] = useState<{ symbol: string; q: OtmQuery } | null>(
    initialSymbol
      ? { symbol: initialSymbol.toUpperCase(), q: toQuery(EMPTY) }
      : null,
  );
  const [picked, setPicked] = useState<string | null>(null);
  const [res, reload] = useResource(
    (signal) => otmApi.scan(run?.symbol ?? "", run?.q ?? {}, { signal }),
    [run],
    run !== null,
  );
  const collecting =
    res.kind === "ok" && res.envelope.meta.flags.includes(OTM_COLLECTING);
  useEffect(() => {
    if (!collecting) return;
    const t = setTimeout(reload, 3000);
    return () => clearTimeout(t);
  }, [collecting, reload, res]);

  const set = <K extends keyof Draft>(k: K, v: Draft[K]) =>
    setDraft((d) => ({ ...d, [k]: v }));
  const submit = (e?: FormEvent, symbol?: string) => {
    e?.preventDefault();
    const s = (symbol ?? draft.symbol).trim().toUpperCase();
    if (!s) return;
    if (symbol) set("symbol", symbol);
    setPicked(null);
    setRun({ symbol: s, q: toQuery({ ...draft, symbol: s }) });
  };
  const toggleClass = (c: OtmClass) =>
    set(
      "classes",
      draft.classes.includes(c)
        ? draft.classes.filter((x) => x !== c)
        : [...draft.classes, c],
    );

  return (
    <div className="otm-scanner" data-testid="otm-scanner">
      <p className="notice notice-warn" data-testid="otm-disclaimer">
        {tr(
          '深度虚值扫描器：分类和风险由服务器按固定规则计算（otm-scan-v1，未经校准）。Delta 不是盈利概率；没有逐笔成交数据时，买卖方向一律标为"无法确认"；看涨成交多不等于机构看涨。仅供研究，不构成投资建议，平台不会下单。',
          'Deep OTM scanner: classes and risk are computed by the server with fixed rules (otm-scan-v1, uncalibrated). Delta is not a probability of profit; without trade-level data the flow direction is always "unknown"; heavy call volume does not mean institutions are bullish. Research only, not investment advice; the platform never places orders.',
        )}
      </p>
      <form
        className="otm-form"
        onSubmit={submit}
        aria-label={tr("扫描条件", "Scan filters")}
      >
        <div className="otm-form-row">
          <label>
            {tr("股票代码", "Symbol")}
            <input
              data-testid="otm-symbol"
              value={draft.symbol}
              placeholder="MU / NVDA / AMD / MRVL"
              onChange={(e) => set("symbol", e.target.value)}
            />
          </label>
          <button type="submit" data-testid="otm-run">
            {tr("扫描", "Scan")}
          </button>
          <span className="otm-quick">
            {QUICK.map((s) => (
              <button
                type="button"
                key={s}
                className="link-btn"
                onClick={() => submit(undefined, s)}
              >
                {s}
              </button>
            ))}
          </span>
        </div>
        <div className="otm-form-row">
          <label>
            {tr("类型", "Type")}
            <select
              data-testid="otm-type"
              value={draft.type}
              onChange={(e) => set("type", e.target.value as Draft["type"])}
            >
              <option value="">{tr("看涨+看跌", "Calls + puts")}</option>
              <option value="CALL">{tr("看涨 Call", "Call")}</option>
              <option value="PUT">{tr("看跌 Put", "Put")}</option>
            </select>
          </label>
          <fieldset className="otm-classes">
            <legend>{tr("分类", "Classification")}</legend>
            {FILTER_CLASSES.map((c) => (
              <label key={c}>
                <input
                  type="checkbox"
                  checked={draft.classes.includes(c)}
                  onChange={() => toggleClass(c)}
                />
                {classLabel(c)}
              </label>
            ))}
          </fieldset>
        </div>
        <div className="otm-form-row">
          <Range
            label={tr("|Delta| 范围", "|Delta| range")}
            lo={draft.deltaMin}
            hi={draft.deltaMax}
            onLo={(v) => set("deltaMin", v)}
            onHi={(v) => set("deltaMax", v)}
            hint="0–1"
          />
          <Range
            label={tr("剩余天数 DTE", "DTE")}
            lo={draft.dteMin}
            hi={draft.dteMax}
            onLo={(v) => set("dteMin", v)}
            onHi={(v) => set("dteMax", v)}
            hint={tr("天", "days")}
          />
          <Range
            label={tr("隐含波动率 IV（%）", "IV (%)")}
            lo={draft.ivMin}
            hi={draft.ivMax}
            onLo={(v) => set("ivMin", v)}
            onHi={(v) => set("ivMax", v)}
            hint="%"
          />
          <label>
            {tr("最低全日权利金（美元）", "Min day premium (USD)")}
            <input
              inputMode="decimal"
              value={draft.minPremium}
              onChange={(e) => set("minPremium", e.target.value)}
            />
          </label>
          <label>
            {tr("最低 成交量/未平仓", "Min volume / OI")}
            <input
              inputMode="decimal"
              value={draft.minVolOi}
              onChange={(e) => set("minVolOi", e.target.value)}
            />
          </label>
        </div>
        <div className="otm-form-row">
          <label>
            {tr("排序", "Sort by")}
            <select
              data-testid="otm-sort"
              value={draft.sort}
              onChange={(e) => set("sort", e.target.value as OtmSort)}
            >
              {OTM_SORTS.map((s) => (
                <option key={s} value={s}>
                  {sortLabel(s)}
                </option>
              ))}
            </select>
          </label>
          <label className="inline">
            <input
              type="checkbox"
              checked={draft.ascending}
              onChange={(e) => set("ascending", e.target.checked)}
            />
            {tr("从小到大", "Ascending")}
          </label>
          <label className="inline">
            <input
              type="checkbox"
              checked={draft.signalsOnly}
              onChange={(e) => set("signalsOnly", e.target.checked)}
            />
            {tr("只看有异动信号的合约", "Only contracts with signals")}
          </label>
        </div>
      </form>
      {run === null ? (
        <p className="muted" data-testid="otm-idle">
          {tr('输入股票代码后点"扫描"。', "Enter a symbol and press Scan.")}
        </p>
      ) : (
        <ResourceView
          resource={res}
          what={tr("期权扫描结果", "scan results")}
          onRetry={reload}
        >
          {(d: OtmScanOut) => (
            <ScanResult
              data={d}
              picked={picked}
              onPick={setPicked}
              symbol={run.symbol}
            />
          )}
        </ResourceView>
      )}
    </div>
  );
}

function Range(props: {
  label: string;
  lo: string;
  hi: string;
  hint: string;
  onLo: (v: string) => void;
  onHi: (v: string) => void;
}) {
  return (
    <label className="otm-range">
      {props.label}
      <span>
        <input
          inputMode="decimal"
          aria-label={`${props.label} min`}
          value={props.lo}
          placeholder={tr("最小", "min")}
          onChange={(e) => props.onLo(e.target.value)}
        />
        –
        <input
          inputMode="decimal"
          aria-label={`${props.label} max`}
          value={props.hi}
          placeholder={tr("最大", "max")}
          onChange={(e) => props.onHi(e.target.value)}
        />
        <small>{props.hint}</small>
      </span>
    </label>
  );
}

function ScanResult({
  data,
  picked,
  onPick,
  symbol,
}: {
  data: OtmScanOut;
  picked: string | null;
  onPick: (c: string | null) => void;
  symbol: string;
}) {
  if (data.collecting) {
    return (
      <div className="state state-loading" data-testid="otm-collecting">
        {tr(
          "正在首次拉取期权链（几秒钟），完成后自动显示…",
          "Fetching the option chain for the first time (a few seconds); it will show automatically…",
        )}
      </div>
    );
  }
  if (data.error === "DATA_SOURCE_UNAVAILABLE") {
    return (
      <div className="state state-error" data-testid="otm-no-source">
        <strong>
          DATA_SOURCE_UNAVAILABLE —{" "}
          {tr("期权数据源不可用", "option data source unavailable")}
        </strong>
        <p>
          {tr(
            "Cboe 延迟行情和备用的 Yahoo 都没有返回这只股票的期权链，所以没有任何结果。不会用估算或虚构的数据代替。",
            "Neither Cboe's delayed feed nor the Yahoo fallback returned an option chain for this symbol, so nothing is shown. No estimated or invented data is used instead.",
          )}
        </p>
        {data.detail ? <pre className="small">{data.detail}</pre> : null}
      </div>
    );
  }
  if (data.error === "NO_DATA") {
    return (
      <div className="state state-empty" data-testid="otm-no-data">
        <strong>
          NO_DATA — {tr("没有可用的期权合约", "no usable option contracts")}
        </strong>
      </div>
    );
  }
  const c = data.counts;
  return (
    <>
      <Panel
        title={tr(`${data.symbol} 期权链概况`, `${data.symbol} option chain`)}
      >
        <dl className="otm-summary" data-testid="otm-summary">
          <dt>{tr("数据源", "Source")}</dt>
          <dd>
            {data.provider === "cboe"
              ? tr(
                  "Cboe 延迟行情（约 15 分钟，非官方接口）",
                  "Cboe delayed quotes (~15 min, unofficial feed)",
                )
              : data.provider}
          </dd>
          <dt>{tr("标的现价", "Spot")}</dt>
          <dd>
            {fmtNum(data.spot ?? null)}
            {tr("（", " (")}
            {fmtDate(data.spot_at ?? null)}
            {tr("）", ")")}
          </dd>
          <dt>{tr("期权最新成交", "Newest option trade")}</dt>
          <dd>{fmtDate(data.newest_trade_at ?? null)}</dd>
          <dt>{tr("合约数", "Contracts")}</dt>
          <dd>
            {tr(
              `${fmtInt(c?.contracts)} 个（已到期排除 ${fmtInt(c?.expired_excluded)}，报价无效 ${fmtInt(c?.invalid)}，有异动信号 ${fmtInt(c?.with_signals)}）`,
              `${fmtInt(c?.contracts)} (expired excluded ${fmtInt(c?.expired_excluded)}, invalid quotes ${fmtInt(c?.invalid)}, with signals ${fmtInt(c?.with_signals)})`,
            )}
          </dd>
          <dt>{tr("按分类", "By class")}</dt>
          <dd className="otm-classes-count">
            {Object.entries(c?.by_class ?? {}).map(([k, v]) => (
              <span key={k}>
                {classLabel(k)} {fmtInt(v)}
              </span>
            ))}
          </dd>
          <dt>{tr("历史对比", "History")}</dt>
          <dd>
            {data.history_rules === "EVALUATED"
              ? tr(
                  `已用之前 ${data.history_sessions} 个交易日的快照`,
                  `${data.history_sessions} earlier sessions used`,
                )
              : tr(
                  "还没有之前交易日的快照：成交量历史、未平仓变化、IV 突升三条规则暂不评估",
                  "No earlier sessions yet: volume history, OI change and IV jump rules are not evaluated",
                )}
          </dd>
        </dl>
        <FlagList flags={data.flags ?? []} />
      </Panel>
      {data.clusters && data.clusters.length > 0 ? (
        <Panel title={tr("集中成交", "Clustered activity")}>
          <ul data-testid="otm-clusters">
            {data.clusters.slice(0, 12).map((k, i) => (
              <li key={i}>
                {signalLabel(k.kind)} · {typeLabel(k.type)}
                {k.expiration ? ` · ${k.expiration}` : ""} ·{" "}
                {tr("执行价", "strikes")} {k.strikes.slice(0, 10).join(", ")}
                {k.strikes.length > 10 ? " …" : ""}
              </li>
            ))}
          </ul>
        </Panel>
      ) : null}
      <Panel
        title={tr(
          `符合条件的合约：${fmtInt(data.total)} 个（最多显示 ${data.rows.length} 个）`,
          `Matching contracts: ${fmtInt(data.total)} (showing ${data.rows.length})`,
        )}
      >
        {data.rows.length === 0 ? (
          <p className="muted" data-testid="otm-none">
            {tr(
              "没有合约符合当前条件，可以放宽筛选。",
              "No contract matches; try wider filters.",
            )}
          </p>
        ) : (
          <div className="table-wrap">
            <table
              aria-label={tr("深度虚值扫描结果", "Deep OTM scan results")}
              data-testid="otm-table"
            >
              <thead>
                <tr>
                  <th>{tr("代码", "Symbol")}</th>
                  <th>{tr("类型", "Type")}</th>
                  <th>{tr("执行价", "Strike")}</th>
                  <th>{tr("到期日", "Expiration")}</th>
                  <th>{tr("现价", "Spot")}</th>
                  <th>OTM%</th>
                  <th>Delta</th>
                  <th>IV</th>
                  <th>DTE</th>
                  <th>{tr("成交量", "Volume")}</th>
                  <th>{tr("未平仓", "OI")}</th>
                  <th>{tr("全日权利金", "Premium")}</th>
                  <th>{tr("分类", "Classification")}</th>
                  <th>{tr("异动", "Activity")}</th>
                </tr>
              </thead>
              <tbody>
                {data.rows.map((r) => (
                  <tr
                    key={r.contract}
                    className={
                      picked === r.contract ? "selected clickable" : "clickable"
                    }
                    onClick={() =>
                      onPick(picked === r.contract ? null : r.contract)
                    }
                    data-testid="otm-row"
                  >
                    <td>{r.symbol}</td>
                    <td>{typeLabel(r.option_type)}</td>
                    <td>{fmtNum(r.strike)}</td>
                    <td>{r.expiration}</td>
                    <td>{fmtNum(r.spot)}</td>
                    <td>{fmtNum(r.otm_pct)}%</td>
                    <td>
                      {fmtNum(r.delta, 3)}
                      {r.greeks_basis === "MODEL_COMPUTED" ? "*" : ""}
                    </td>
                    <td>{fmtRatio(r.iv, 1)}</td>
                    <td>{r.dte}</td>
                    <td>{fmtInt(r.volume)}</td>
                    <td>{fmtInt(r.open_interest)}</td>
                    <td>{usd(r.day_premium)}</td>
                    <td>{classLabel(r.classification)}</td>
                    <td title={r.signals.map(signalLabel).join(tr("；", "; "))}>
                      {activityLabel(r.activity)}
                      {r.signals.length ? ` · ${r.signals.length}` : ""}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <p className="small muted">
          {tr(
            "点一行查看详情。* = Delta 由隐含波动率用 Black-Scholes 算出（模型计算），不是数据商给的。全日权利金 = 成交量 × 最新成交价 × 合约乘数（近似值，数据源不提供全天成交均价）。",
            "Click a row for details. * = delta computed with Black-Scholes from the IV (model), not delivered by the vendor. Day premium = volume × last trade price × multiplier (an approximation: the day's average trade price is not delivered).",
          )}
        </p>
      </Panel>
      {picked ? (
        <ContractDetail
          symbol={symbol}
          contract={picked}
          onClose={() => onPick(null)}
        />
      ) : null}
    </>
  );
}

function ContractDetail({
  symbol,
  contract,
  onClose,
}: {
  symbol: string;
  contract: string;
  onClose: () => void;
}) {
  const [res, reload] = useResource(
    (signal) => otmApi.contract(symbol, contract, { signal }),
    [symbol, contract],
  );
  return (
    <Panel
      title={tr(`合约详情：${contract}`, `Contract detail: ${contract}`)}
      className="otm-detail"
    >
      <button type="button" className="link-btn" onClick={onClose}>
        {tr("关闭", "Close")}
      </button>
      <ResourceView
        resource={res}
        what={tr("合约详情", "contract detail")}
        onRetry={reload}
      >
        {(d: OtmDetail) => <DetailBody d={d} />}
      </ResourceView>
    </Panel>
  );
}

function DetailBody({ d }: { d: OtmDetail }) {
  const r = d.risk;
  const liq: Record<string, string> = {
    LOW: tr("低", "Low"),
    MEDIUM: tr("中", "Medium"),
    HIGH: tr("高", "High"),
  };
  const conf: Record<string, string> = {
    HIGH: tr("高", "high"),
    MEDIUM: tr("中", "medium"),
    LOW: tr("低", "low"),
  };
  return (
    <div className="otm-detail-grid" data-testid="otm-detail">
      <section>
        <h3>{tr("合约基本信息", "Contract")}</h3>
        <dl>
          <dt>{tr("标的", "Underlying")}</dt>
          <dd>{d.symbol}</dd>
          <dt>{tr("类型", "Type")}</dt>
          <dd>{typeLabel(d.option_type)}</dd>
          <dt>{tr("执行价 / 到期日", "Strike / expiry")}</dt>
          <dd>
            {fmtNum(d.strike)} / {d.expiration}
            {tr("（", " (")}DTE {d.dte}
            {tr("，", ", ")}
            {d.dte_bucket} {tr("天档", "day bucket")}
            {tr("）", ")")}
          </dd>
          <dt>{tr("合约乘数", "Multiplier")}</dt>
          <dd>{fmtInt(d.multiplier)}</dd>
        </dl>
      </section>
      <section>
        <h3>{tr("虚值深度", "OTM depth")}</h3>
        <dl>
          <dt>{tr("按价格", "By price")}</dt>
          <dd>
            {d.price_state} · OTM% {fmtNum(d.otm_pct)}% ·{" "}
            {tr("价值度", "moneyness")} {fmtNum(d.moneyness, 4)}
          </dd>
          <dt>{tr("按 Delta", "By delta")}</dt>
          <dd>{classLabel(d.delta_class)}</dd>
          <dt>{tr("最终分类", "Classification")}</dt>
          <dd>
            <strong>{classLabel(d.classification)}</strong>
            {tr("（", " (")}
            {tr("可信度", "confidence")} {conf[d.classification_confidence]}
            {tr("）", ")")}
          </dd>
        </dl>
      </section>
      <section>
        <h3>{tr("Delta 与 Gamma", "Delta and gamma")}</h3>
        <dl>
          <dt>Delta</dt>
          <dd>
            {fmtNum(d.delta, 4)}
            {tr("（", " (")}
            {d.greeks_basis === "VENDOR"
              ? tr("数据商提供", "vendor")
              : tr("模型计算", "model computed")}
            {tr("）", ")")}
          </dd>
          <dt>
            {tr("按当前现价的模型 Delta", "Model delta at the current spot")}
          </dt>
          <dd>{fmtNum(d.model_delta, 4)}</dd>
          <dt>Gamma / Theta / Vega</dt>
          <dd>
            {fmtNum(d.gamma, 4)} / {fmtNum(d.theta, 4)} / {fmtNum(d.vega, 4)}
          </dd>
        </dl>
      </section>
      <section>
        <h3>{tr("隐含波动率", "Implied volatility")}</h3>
        <dl>
          <dt>{tr("当前 IV", "Current IV")}</dt>
          <dd>{fmtRatio(d.iv, 1)}</dd>
          <dt>{tr("历史 IV", "IV history")}</dt>
          <dd data-testid="otm-iv-history">
            {d.iv_history.length === 0
              ? tr(
                  "暂无（之前的交易日还没有记录这个合约）",
                  "None yet (no earlier session recorded this contract)",
                )
              : d.iv_history
                  .map((h) => `${h.session}: ${fmtRatio(h.iv, 1)}`)
                  .join(tr("；", "; "))}
          </dd>
        </dl>
      </section>
      <section>
        <h3>{tr("成交量与未平仓", "Volume and open interest")}</h3>
        <dl>
          <dt>{tr("成交量 / 未平仓", "Volume / OI")}</dt>
          <dd>
            {fmtInt(d.volume)} / {fmtInt(d.open_interest)}
            {tr("（", " (")}
            {fmtNum(d.volume_oi)}
            {tr("）", ")")}
          </dd>
          <dt>{tr("全日权利金", "Day premium")}</dt>
          <dd>{usd(d.day_premium)}</dd>
          <dt>{tr("单笔权利金", "Single-trade premium")}</dt>
          <dd>
            {tr(
              "数据源没有逐笔成交，无法计算",
              "Not available: no trade-level data",
            )}
          </dd>
          <dt>{tr("成交性质", "Activity")}</dt>
          <dd>
            {activityLabel(d.activity)} · {directionLabel(d.direction)}
            {d.tags.includes("POSSIBLE_MULTI_LEG")
              ? ` · ${tr("疑似多腿组合", "possible multi-leg")}`
              : ""}
          </dd>
          <dt>{tr("异动信号", "Signals")}</dt>
          <dd>
            {d.signals.length
              ? d.signals.map(signalLabel).join(tr("；", "; "))
              : "—"}
          </dd>
          <dt>{tr("未评估的规则", "Rules not evaluated")}</dt>
          <dd>
            {d.not_evaluated.length
              ? d.not_evaluated.map(signalLabel).join(tr("；", "; "))
              : "—"}
          </dd>
        </dl>
      </section>
      <section>
        <h3>{tr("成交价与买卖报价", "Prices and quote")}</h3>
        <dl>
          <dt>{tr("买价 / 卖价 / 中间价", "Bid / ask / mid")}</dt>
          <dd>
            {fmtNum(d.bid)} / {fmtNum(d.ask)} / {fmtNum(d.mid)}
          </dd>
          <dt>{tr("最新成交 / 昨收", "Last / previous close")}</dt>
          <dd>
            {fmtNum(d.last)} / {fmtNum(d.prev_close)}
          </dd>
          <dt>{tr("买卖价差", "Bid/ask spread")}</dt>
          <dd>{r.spread_pct === null ? "—" : `${fmtNum(r.spread_pct)}%`}</dd>
        </dl>
      </section>
      <section>
        <h3>{tr("买方风险（买入 1 张）", "Buyer risk (one contract)")}</h3>
        <dl data-testid="otm-risk">
          <dt>{tr("最大可能损失", "Maximum loss")}</dt>
          <dd>
            {usd(r.max_loss_per_contract)}
            {tr("（", " (")}
            {tr("即全部权利金", "the whole premium")}
            {tr("）", ")")}
          </dd>
          <dt>{tr("盈亏平衡价", "Breakeven")}</dt>
          <dd>
            {fmtNum(r.breakeven)}
            {tr("（", " (")}
            {tr("距现价", "from spot")} {fmtPctUnits(r.breakeven_distance_pct)}
            {tr("）", ")")}
          </dd>
          <dt>
            {tr("到期变实值需要的涨跌", "Move needed to finish in the money")}
          </dt>
          <dd>{fmtPctUnits(r.move_to_itm_pct)}</dd>
          <dt>{tr("流动性风险", "Liquidity risk")}</dt>
          <dd>
            {liq[r.liquidity_risk]}
            {r.liquidity_reasons.length
              ? `（${r.liquidity_reasons.join(", ")}）`
              : ""}
          </dd>
        </dl>
        <p className="notice notice-warn small">
          {tr(
            "Delta 不是盈利概率；买方最多可能亏掉全部权利金。",
            "Delta is not the probability of profit; a buyer can lose the whole premium.",
          )}
        </p>
      </section>
      <section>
        <h3>{tr("数据来源与时间", "Source and time")}</h3>
        <dl>
          <dt>{tr("数据源", "Source")}</dt>
          <dd>
            {d.provider}
            {tr("（", " (")}
            {d.version}
            {tr("）", ")")}
          </dd>
          <dt>{tr("现价来源 / 时间", "Spot source / time")}</dt>
          <dd>
            {d.spot_source} / {fmtDate(d.spot_at)}
          </dd>
          <dt>{tr("期权最后成交时间", "Option last trade")}</dt>
          <dd>{fmtDate(d.data_timestamp)}</dd>
          <dt>{tr("报价快照时间", "Quote snapshot")}</dt>
          <dd>{fmtDate(d.quote_timestamp)}</dd>
          <dt>{tr("数据质量", "Data quality")}</dt>
          <dd>{d.quality}</dd>
        </dl>
        <FlagList flags={d.flags} />
      </section>
    </div>
  );
}
