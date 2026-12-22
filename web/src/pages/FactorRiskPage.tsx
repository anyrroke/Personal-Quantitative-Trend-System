import { useState } from "react";
import {
  riskApi,
  type CrossCheck,
  type FactorRiskOut,
  type ModelComparison,
  type PcaInfo,
  type RiskModelKind,
} from "../api/riskmodel";
import { Panel } from "../components/Common";
import { ResourceView } from "../components/States";
import { useResource } from "../state/useResource";
import { tr } from "../i18n";

type Labels = Record<string, [string, string]>;

/** Resolve a [zh, en] label for the current language; unknown keys fall back to the raw code. */
function lbl(table: Labels, key: string): string {
  const e = table[key];
  return e ? tr(e[0], e[1]) : key;
}

const GROUP_LABEL: Labels = {
  MARKET: ["大盘", "Market"],
  SECTOR: ["行业", "Sector"],
  STYLE: ["风格", "Style"],
  STATISTICAL: ["统计", "Statistical"],
};

function pct(x: number | null | undefined, digits = 1): string {
  return x === null || x === undefined ? "—" : `${(x * 100).toFixed(digits)}%`;
}

function signed(x: number | null | undefined): string {
  return x === null || x === undefined
    ? "—"
    : `${x > 0 ? "+" : ""}${(x * 100).toFixed(1)}%`;
}

function ShareBar({ label, value }: { label: string; value: number | null }) {
  const w = Math.max(0, Math.min(100, (value ?? 0) * 100));
  return (
    <div className="share-row">
      <span className="share-label">{label}</span>
      <span className="share-track">
        <span className="share-fill" style={{ width: `${w}%` }} />
      </span>
      <span className="share-value">{pct(value)}</span>
    </div>
  );
}

const VERDICT: Labels = {
  AGREE: ["方向一致", "Same direction"],
  DISAGREE: ["方向相反", "Opposite direction"],
  NOT_SIGNIFICANT: ["暴露太小，不比较", "Exposure too small to compare"],
  NOT_AVAILABLE: ["无数据", "No data"],
};

function num(x: number | null | undefined, digits = 2): string {
  return x === null || x === undefined ? "—" : x.toFixed(digits);
}

export function CrossCheckPanel({ c }: { c: CrossCheck }) {
  if (c.status !== "OK" || !c.predicted_vol || !c.market_beta) {
    return (
      <Panel
        title={tr("与 ETF 模型交叉核对", "Cross-check against the ETF model")}
      >
        <p className="muted">
          {tr(
            "ETF 模型这次没有结果，无法核对。",
            "The ETF model has no result this time, so there is nothing to check against.",
          )}
        </p>
      </Panel>
    );
  }
  const ok = c.flags.length === 0;
  return (
    <Panel
      title={tr("与 ETF 模型交叉核对", "Cross-check against the ETF model")}
    >
      <p className={ok ? "pos" : "neg"}>
        {ok
          ? tr("两个模型结论基本一致", "The two models broadly agree")
          : tr(
              `有差异：${c.flags.join(", ")}`,
              `Differences: ${c.flags.join(", ")}`,
            )}
      </p>
      <table className="hint-table">
        <thead>
          <tr>
            <th>{tr("项目", "Item")}</th>
            <th>{tr("ETF 模型", "ETF model")}</th>
            <th>Fama-French</th>
            <th>{tr("差异", "Difference")}</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td>{tr("预测年化波动", "Predicted annual volatility")}</td>
            <td>{pct(c.predicted_vol.etf)}</td>
            <td>{pct(c.predicted_vol.ff)}</td>
            <td>{signed(c.predicted_vol.relative_gap)}</td>
          </tr>
          <tr>
            <td>{tr("大盘 beta", "Market beta")}</td>
            <td>{num(c.market_beta.etf)}</td>
            <td>{num(c.market_beta.ff)}</td>
            <td>{num(c.market_beta.gap)}</td>
          </tr>
          {(c.styles ?? []).map((s) => (
            <tr key={s.ff}>
              <td>
                {tr(
                  `风格方向 ${s.ff} vs ${s.etf}`,
                  `Style direction ${s.ff} vs ${s.etf}`,
                )}
              </td>
              <td>{num(s.etf_exposure)}</td>
              <td>{num(s.ff_exposure)}</td>
              <td>{lbl(VERDICT, s.verdict)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="small muted">
        {tr(
          `估计窗口：ETF ${c.windows?.etf?.join(" → ") ?? "—"}，FF ${c.windows?.ff?.join(" → ") ?? "—"}。两边因子定义不同（FF 是多空组合，ETF 是相对 SPY 的超额），风格只比方向；核对只说明是否互相印证，不说明哪个更对。`,
          `Estimation windows: ETF ${c.windows?.etf?.join(" → ") ?? "—"}, FF ${c.windows?.ff?.join(" → ") ?? "—"}. The two define factors differently (FF uses long-short portfolios, ETF uses returns in excess of SPY), so styles are compared by direction only; the check shows whether the models back each other up, not which one is more right.`,
        )}
      </p>
    </Panel>
  );
}

const MODEL_NAME: Labels = {
  etf: ["ETF 因子模型", "ETF factor model"],
  ff: ["Fama-French", "Fama-French"],
  pca: ["统计因子 PCA", "Statistical factors (PCA)"],
};

export function PcaPanel({ p }: { p: PcaInfo }) {
  return (
    <Panel
      title={tr(
        "主成分（统计因子）",
        "Principal components (statistical factors)",
      )}
    >
      <p className="small muted">
        {tr(
          `样本 ${p.series} 个序列（${p.universe_etfs.length} 只 ETF + ${p.universe_stocks.length} 只个股）× ${p.observations} 天。超过随机噪声上界 λ₊ = ${p.lambda_plus.toFixed(2)} 的主成分共 ${p.k} 个，合计解释 ${pct(p.explained_by_k)} 的共同波动。`,
          `Sample: ${p.series} series (${p.universe_etfs.length} ETFs + ${p.universe_stocks.length} stocks) × ${p.observations} days. ${p.k} components are above the random-noise ceiling λ₊ = ${p.lambda_plus.toFixed(2)}; together they explain ${pct(p.explained_by_k)} of the shared movement.`,
        )}
      </p>
      <table className="hint-table">
        <thead>
          <tr>
            <th>{tr("主成分", "Component")}</th>
            <th>{tr("解释比例", "Share explained")}</th>
            <th>{tr("与 SPY 相关", "Correlation with SPY")}</th>
            <th>{tr("最接近的 ETF", "Closest ETF")}</th>
            <th>{tr("载荷最大的序列", "Largest loadings")}</th>
          </tr>
        </thead>
        <tbody>
          {p.components.map((c) => (
            <tr key={c.key}>
              <td>
                {c.key}
                {!c.spanned_by_etfs && (
                  <div className="small neg">
                    {tr("ETF 模型未覆盖", "Not covered by the ETF model")}
                  </div>
                )}
              </td>
              <td>{pct(c.explained)}</td>
              <td>{num(c.spy_corr)}</td>
              <td>
                {c.best_etf} {num(c.best_etf_corr)}
              </td>
              <td className="small">
                {c.top_loadings
                  .map(
                    (l) =>
                      `${l.series} ${l.loading > 0 ? "+" : ""}${l.loading.toFixed(2)}`,
                  )
                  .join(tr("，", ", "))}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="small muted">
        {tr(
          '主成分是从数据里找出的"一起涨跌的部分"，系统不给它们起名字：请结合最接近的 ETF 和载荷最大的序列自行判断。 标为"ETF 模型未覆盖"的主成分，与 17 只 ETF 的相关都低于 0.5，说明存在 ETF 模型没有覆盖的共同风险。',
          'Principal components are the "parts that move together" found in the data; the system does not name them, so judge them from the closest ETF and the largest loadings. A component marked "Not covered by the ETF model" has a correlation below 0.5 with all 17 ETFs, which means there is shared risk the ETF model does not cover.',
        )}
      </p>
    </Panel>
  );
}

export function ComparisonPanel({ c }: { c: ModelComparison }) {
  return (
    <Panel
      title={tr(
        "三个模型对比（同一组合、同一套价格）",
        "Three models compared (same portfolio, same prices)",
      )}
    >
      <table className="hint-table">
        <thead>
          <tr>
            <th>{tr("模型", "Model")}</th>
            <th>{tr("估计窗口", "Estimation window")}</th>
            <th>{tr("预测年化波动", "Predicted annual volatility")}</th>
            <th>{tr("同期实际", "Actual, same period")}</th>
            <th>{tr("因子 / 特有", "Factor / specific")}</th>
          </tr>
        </thead>
        <tbody>
          {c.models.map((m) => (
            <tr key={m.model}>
              <td>{lbl(MODEL_NAME, m.model)}</td>
              <td className="small">
                {m.window ? `${m.window[0]} → ${m.window[1]}` : "—"}
              </td>
              <td>{pct(m.predicted_vol)}</td>
              <td>{pct(m.realized_vol)}</td>
              <td>
                {pct(m.factor_share)} / {pct(m.specific_share)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className={c.flags.length ? "small neg" : "small muted"}>
        {c.flags.length
          ? tr(
              `PCA 与 ETF 模型的预测波动相差 ${signed(c.pca_vs_etf_vol_gap)}，超过 25%。`,
              `PCA and the ETF model differ by ${signed(c.pca_vs_etf_vol_gap)} in predicted volatility, more than 25%.`,
            )
          : tr(
              `PCA 与 ETF 模型的预测波动相差 ${signed(c.pca_vs_etf_vol_gap)}，在 25% 以内。`,
              `PCA and the ETF model differ by ${signed(c.pca_vs_etf_vol_gap)} in predicted volatility, within 25%.`,
            )}
        {c.models.every((m) => m.model !== "ff") &&
          tr(
            " Fama-French 数据这次没有取到，未参与对比。",
            " Fama-French data could not be fetched this time, so it is not in the comparison.",
          )}
      </p>
    </Panel>
  );
}

export function FactorRiskBody({ d }: { d: FactorRiskOut }) {
  const r = d.risk;
  const isFF = d.rule_version === "factor-risk-ff-v1";
  const isPCA = d.rule_version === "factor-risk-pca-v1";
  if (!r) {
    return (
      <div className="state state-empty">
        <strong>
          {tr("数据不足，无法估计", "Not enough data to estimate")}
        </strong>
        <p>
          {d.missing_etfs?.length
            ? tr(
                `缺少因子 ETF 数据：${d.missing_etfs.join(", ")}。`,
                `Missing factor ETF data: ${d.missing_etfs.join(", ")}. `,
              )
            : ""}
          {tr(`标记：${d.flags.join(", ")}`, `Flags: ${d.flags.join(", ")}`)}
        </p>
      </div>
    );
  }
  const factors = [...r.factors].sort(
    (a, b) => Math.abs(b.share ?? 0) - Math.abs(a.share ?? 0),
  );
  return (
    <div className="factor-risk" data-testid="factor-risk">
      <p className="hint-warning" role="note">
        {tr(
          `研究用风险估计，参数未经验证（${d.rule_version}），不是投资建议；平台不会下单。`,
          `Research risk estimate; the parameters are not validated (${d.rule_version}). Not investment advice; the platform places no orders.`,
        )}
        {d.portfolio.hypothetical &&
          tr(
            " 当前是假设组合：监控列表个股等权，尚未接入真实持仓。",
            " This is a hypothetical portfolio: watch-list stocks at equal weight, not your real holdings.",
          )}
      </p>
      {isFF && (
        <p className="small muted" data-testid="ff-lag">
          {tr(
            `Fama-French 因子来自 Kenneth French 数据库，按月更新，数据截止 ${d.data_end ?? "—"}（距今 ${d.lag_days ?? "—"} 天）；估计窗口到此为止，最近几周不做补足。`,
            `Fama-French factors come from the Kenneth French data library, updated monthly; data ends ${d.data_end ?? "—"} (${d.lag_days ?? "—"} days ago). The estimation window stops there; the latest weeks are not filled in.`,
          )}
        </p>
      )}
      {isFF && d.cross_check && <CrossCheckPanel c={d.cross_check} />}
      <div className="grid">
        <Panel
          title={tr("组合波动率（年化）", "Portfolio volatility (annualised)")}
        >
          <dl className="kv">
            <dt>{tr("模型预测", "Model prediction")}</dt>
            <dd className="big-num">{pct(r.predicted_vol)}</dd>
            <dt>{tr("同期实际", "Actual, same period")}</dt>
            <dd>{pct(r.realized_vol)}</dd>
            <dt>{tr("因子部分 / 特有部分", "Factor part / specific part")}</dt>
            <dd>
              {pct(r.factor_vol)} / {pct(r.specific_vol)}
            </dd>
            <dt>{tr("估计窗口", "Estimation window")}</dt>
            <dd>
              {d.estimation_window
                ? `${d.estimation_window[0]} → ${d.estimation_window[1]}`
                : "—"}
              {tr(`（${d.observations} 天）`, ` (${d.observations} days)`)}
            </dd>
          </dl>
        </Panel>
        <Panel
          title={tr(
            "风险来源（占总方差）",
            "Sources of risk (share of total variance)",
          )}
        >
          {isPCA ? (
            <ShareBar
              label={tr("统计因子", "Statistical factors")}
              value={r.share.statistical ?? null}
            />
          ) : (
            <>
              <ShareBar label={tr("大盘", "Market")} value={r.share.market} />
              <ShareBar label={tr("行业", "Sector")} value={r.share.sector} />
              <ShareBar label={tr("风格", "Style")} value={r.share.style} />
            </>
          )}
          <ShareBar
            label={tr("个股特有", "Stock-specific")}
            value={r.share.specific}
          />
          <p className="small muted">
            {tr(
              "因子之间相互抵消时，单项占比可能为负，合计仍为 100%。",
              "When factors offset each other a single share can be negative; the total is still 100%.",
            )}
          </p>
        </Panel>
      </div>

      <Panel
        title={tr(
          "因子暴露和风险贡献",
          "Factor exposures and risk contributions",
        )}
      >
        <table className="hint-table">
          <thead>
            <tr>
              <th>{tr("因子", "Factor")}</th>
              <th>{tr("类别", "Group")}</th>
              <th>{tr("暴露", "Exposure")}</th>
              <th>{tr("因子波动", "Factor volatility")}</th>
              <th>{tr("占总方差", "Share of total variance")}</th>
            </tr>
          </thead>
          <tbody>
            {factors.map((f) => (
              <tr key={f.key}>
                <td>
                  {f.label}{" "}
                  <span className="muted small">
                    {f.key === "MKT" ? "SPY" : f.key}
                  </span>
                </td>
                <td>{lbl(GROUP_LABEL, f.group)}</td>
                <td
                  className={
                    f.exposure > 0 ? "pos" : f.exposure < 0 ? "neg" : ""
                  }
                >
                  {f.exposure.toFixed(2)}
                </td>
                <td>{pct(f.factor_vol)}</td>
                <td>{pct(f.share)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="small muted">
          {isPCA
            ? tr(
                "暴露是组合对每个主成分（标准化后的因子收益）的敏感度，单位与其他两个模型不同，不能直接比较大小。",
                "Exposure is the portfolio's sensitivity to each principal component (standardised factor returns); the units differ from the other two models, so the sizes cannot be compared directly.",
              )
            : isFF
              ? tr(
                  "市场超额暴露即组合 beta；其余是对 Fama-French 多空因子的敏感度。",
                  "The market excess exposure is the portfolio beta; the rest are sensitivities to the Fama-French long-short factors.",
                )
              : tr(
                  "大盘暴露即组合 beta；行业、风格暴露是相对 SPY 的超额敏感度。",
                  "The market exposure is the portfolio beta; sector and style exposures are sensitivities in excess of SPY.",
                )}
        </p>
      </Panel>

      <Panel title={tr("个股风险贡献", "Risk contribution by stock")}>
        <table className="hint-table">
          <thead>
            <tr>
              <th>{tr("股票", "Stock")}</th>
              <th>{tr("权重", "Weight")}</th>
              <th>{tr("大盘 beta", "Market beta")}</th>
              <th>{tr("拟合度 R²", "Fit R²")}</th>
              <th>{tr("风险贡献", "Risk contribution")}</th>
            </tr>
          </thead>
          <tbody>
            {r.assets.map((a) => (
              <tr key={a.symbol}>
                <td>{a.symbol}</td>
                <td>{pct(a.weight)}</td>
                <td>{a.beta_market.toFixed(2)}</td>
                <td>{a.r_squared === null ? "—" : a.r_squared.toFixed(2)}</td>
                <td>{pct(a.share)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {(r.excluded.length > 0 || d.portfolio.unavailable.length > 0) && (
          <p className="small state-error">
            {tr(
              `未纳入（没有数据或历史不足）：${[...new Set([...r.excluded, ...d.portfolio.unavailable])].join(", ")}；其余权重已重新归一。`,
              `Left out (no data or not enough history): ${[...new Set([...r.excluded, ...d.portfolio.unavailable])].join(", ")}; the remaining weights were rescaled to 100%.`,
            )}
          </p>
        )}
      </Panel>

      {isPCA && d.pca && <PcaPanel p={d.pca} />}
      {isPCA && d.comparison && <ComparisonPanel c={d.comparison} />}
      {isPCA ? (
        <Panel title={tr("历史情景压力测试", "Historical stress scenarios")}>
          <p className="muted">
            {tr(
              "统计因子模型不做历史回放：主成分是用最近一年数据算出来的，换一个时期就不是同一组因子。压力测试请看 ETF 或 Fama-French 模型。",
              "The statistical factor model does not replay history: its components come from the last year of data, and a different period would give a different set of factors. For stress tests use the ETF or Fama-French model.",
            )}
          </p>
        </Panel>
      ) : (
        <Panel title={tr("历史情景压力测试", "Historical stress scenarios")}>
          <table className="hint-table">
            <thead>
              <tr>
                <th>{tr("情景", "Scenario")}</th>
                <th>{tr("区间", "Period")}</th>
                <th>{tr("模型估算", "Model estimate")}</th>
                <th>{tr("组合实际", "Portfolio actual")}</th>
                <th>
                  {isFF
                    ? tr("同期市场", "Market, same period")
                    : tr("同期 SPY", "SPY, same period")}
                </th>
                <th>{tr("缺失因子", "Missing factors")}</th>
              </tr>
            </thead>
            <tbody>
              {(d.stress ?? []).map((s) => (
                <tr key={s.key}>
                  <td>{s.label}</td>
                  <td className="small">
                    {s.start} → {s.end}
                  </td>
                  <td className={(s.model_return ?? 0) < 0 ? "neg" : "pos"}>
                    {signed(s.model_return)}
                  </td>
                  <td
                    title={
                      s.actual_missing.length
                        ? tr(
                            `当时未上市：${s.actual_missing.join(", ")}`,
                            `Not yet listed then: ${s.actual_missing.join(", ")}`,
                          )
                        : ""
                    }
                  >
                    {s.actual_return === null
                      ? tr(
                          `—（${s.actual_missing.join(", ")} 当时无数据）`,
                          `— (no data then for ${s.actual_missing.join(", ")})`,
                        )
                      : signed(s.actual_return)}
                  </td>
                  <td>{signed(s.market_return)}</td>
                  <td className="small">
                    {s.missing_factors.length
                      ? tr(
                          `${s.missing_factors.join(", ")}（占暴露 ${pct(s.missing_exposure_share, 0)}）`,
                          `${s.missing_factors.join(", ")} (${pct(s.missing_exposure_share, 0)} of exposure)`,
                        )
                      : tr("无", "None")}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="small muted">
            {isFF
              ? tr(
                  "模型估算 = 当前因子暴露 × 当时各因子日收益之和 + 同期无风险收益（线性近似，不含个股特有部分）。FF 数据覆盖所有情景。",
                  "Model estimate = current factor exposures × the sum of each factor's daily returns at the time + the risk-free return for the period (a linear approximation, without the stock-specific part). FF data covers every scenario.",
                )
              : tr(
                  "模型估算 = 当前因子暴露 × 当时各因子的真实累计涨跌（线性近似，不含个股特有部分）。缺失因子表示对应 ETF 当时还没上市，不做替代。",
                  "Model estimate = current factor exposures × each factor's actual cumulative move at the time (a linear approximation, without the stock-specific part). A missing factor means its ETF was not listed yet; nothing is substituted.",
                )}
          </p>
        </Panel>
      )}
      <p className="small muted">
        {tr(`规则 ${d.rule_version}`, `Rule ${d.rule_version}`)}
        {d.flags.length > 0 &&
          tr(` · 标记 ${d.flags.join(", ")}`, ` · flags ${d.flags.join(", ")}`)}
      </p>
    </div>
  );
}

const MODEL_TITLE: Record<RiskModelKind, [string, string]> = {
  etf: ["ETF 因子模型", "ETF factor model"],
  ff: ["Fama-French 五因子 + 动量", "Fama-French five factors + momentum"],
  pca: ["统计因子 PCA", "Statistical factors (PCA)"],
};
function modelTitle(k: RiskModelKind): string {
  return tr(MODEL_TITLE[k][0], MODEL_TITLE[k][1]);
}

export function FactorRiskPage() {
  const [symbols, setSymbols] = useState("");
  const [weights, setWeights] = useState("");
  const [model, setModel] = useState<RiskModelKind>("etf");
  const [query, setQuery] = useState({ symbols: "", weights: "" });
  const [res, reload] = useResource(
    (signal) =>
      model === "ff"
        ? riskApi.famaFrench(query.symbols, query.weights, { signal })
        : model === "pca"
          ? riskApi.pca(query.symbols, query.weights, { signal })
          : riskApi.factorModel(query.symbols, query.weights, { signal }),
    [model, query.symbols, query.weights],
  );
  return (
    <div className="page">
      <h1>
        {tr(
          `因子风险（${modelTitle(model)}）`,
          `Factor risk (${modelTitle(model)})`,
        )}
      </h1>
      <div
        className="model-tabs"
        role="tablist"
        aria-label={tr("因子模型", "Factor model")}
      >
        {(Object.keys(MODEL_TITLE) as RiskModelKind[]).map((k) => (
          <button
            key={k}
            type="button"
            role="tab"
            aria-selected={model === k}
            className={model === k ? "tab active" : "tab"}
            onClick={() => setModel(k)}
          >
            {modelTitle(k)}
          </button>
        ))}
      </div>
      <form
        className="factor-form"
        onSubmit={(e) => {
          e.preventDefault();
          setQuery({ symbols, weights });
        }}
      >
        <label>
          {tr(
            "股票代码（逗号分隔，留空 = 监控列表个股等权）",
            "Stock symbols (comma-separated; blank = watch-list stocks at equal weight)",
          )}
          <input
            value={symbols}
            onChange={(e) => setSymbols(e.target.value)}
            placeholder="AAPL,MSFT,NVDA"
          />
        </label>
        <label>
          {tr(
            "权重（可选，与代码一一对应）",
            "Weights (optional, one per symbol)",
          )}
          <input
            value={weights}
            onChange={(e) => setWeights(e.target.value)}
            placeholder="40,30,30"
          />
        </label>
        <button type="submit">{tr("计算", "Calculate")}</button>
      </form>
      <p className="small muted">
        {tr(
          `首次计算要从 Yahoo 拉取 2007 年以来的日线${model === "ff" ? "，并下载 French 因子数据库" : ""}，可能需要几十秒；如果第一次显示"超时"，后台其实还在下载，稍等十几秒点"重试"即可。之后 24 小时内走缓存。`,
          `The first calculation pulls daily prices since 2007 from Yahoo${model === "ff" ? " and downloads the French factor library" : ""}, which can take tens of seconds. If it first shows "timed out", the download is still running in the background: wait 10–20 seconds and click "Retry". After that, results are cached for 24 hours.`,
        )}
      </p>
      <ResourceView
        resource={res}
        what={tr("因子风险", "factor risk")}
        onRetry={reload}
      >
        {(d) => <FactorRiskBody d={d} />}
      </ResourceView>
    </div>
  );
}
