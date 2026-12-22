import type { SensitivityCell } from "../api/types";
import { api } from "../api/endpoints";
import { KeyValues, Panel } from "../components/Common";
import { InstrumentPicker } from "../components/InstrumentPicker";
import { ResourceView } from "../components/States";
import { TextStatus } from "../components/StatusBadge";
import { UnverifiedBanner } from "../components/UnverifiedBanner";
import { fmtNum, fmtRatio } from "../format";
import { tr } from "../i18n";
import { useResource } from "../state/useResource";

const SCENARIO_ORDER = ["BULL", "BASE", "BEAR", "EXTREME_BEAR"] as const;

function scenarioLabel(name: (typeof SCENARIO_ORDER)[number]): string {
  switch (name) {
    case "BULL":
      return tr("乐观", "Bull");
    case "BASE":
      return tr("中性", "Base");
    case "BEAR":
      return tr("悲观", "Bear");
    case "EXTREME_BEAR":
      return tr("极端悲观", "Extreme bear");
  }
}

function uniqueSorted(values: (number | null)[]): number[] {
  return [
    ...new Set(
      values.filter(
        (v): v is number => typeof v === "number" && Number.isFinite(v),
      ),
    ),
  ].sort((a, b) => a - b);
}

/** Lays out server-computed sensitivity cells as a WACC × g grid (no values are computed here). */
export function SensitivityTable({ cells }: { cells: SensitivityCell[] }) {
  const waccs = uniqueSorted(cells.map((c) => c.wacc));
  const gs = uniqueSorted(cells.map((c) => c.g));
  if (waccs.length === 0 || gs.length === 0)
    return <p className="muted">{tr("暂无敏感性表", "No sensitivity grid")}</p>;
  const lookup = new Map(cells.map((c) => [`${c.wacc}|${c.g}`, c.value]));
  return (
    <div className="table-wrap">
      <table
        className="sensitivity"
        aria-label={tr(
          "WACC / 永续增长敏感性",
          "WACC / terminal growth sensitivity",
        )}
      >
        <thead>
          <tr>
            <th>WACC \ g</th>
            {gs.map((g) => (
              <th key={g} className="num">
                {fmtRatio(g)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {waccs.map((w) => (
            <tr key={w}>
              <th className="num">{fmtRatio(w)}</th>
              {gs.map((g) => (
                <td key={g} className="num">
                  {fmtNum(lookup.get(`${w}|${g}`) ?? null)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function ValuationPage({ id }: { id: string | null }) {
  const key = id ?? "";
  const [res, reload] = useResource(
    (signal) => api.valuation(key, {}, { signal }),
    [key],
    id !== null,
  );
  return (
    <div className="page">
      <h1>{tr("估值", "Valuation")}</h1>
      {/* Always rendered, in every state, and cannot be dismissed. */}
      <UnverifiedBanner />
      <InstrumentPicker page="valuation" current={id} />
      {!id && (
        <p className="muted">
          {tr("请选择一只股票。", "Choose an instrument.")}
        </p>
      )}
      <ResourceView
        resource={res}
        what={tr("估值", "valuation")}
        onRetry={reload}
      >
        {(d) => {
          const byName = new Map(d.scenarios.map((s) => [s.name, s]));
          return (
            <div className="grid">
              <Panel title={tr("概要", "Summary")}>
                <KeyValues
                  items={[
                    [tr("合理价值", "Fair value"), fmtNum(d.fair_value)],
                    [
                      tr("安全边际", "Margin of safety"),
                      fmtRatio(d.margin_of_safety),
                    ],
                    [
                      tr("估值结论", "Valuation status"),
                      <TextStatus value={d.valuation_status} />,
                    ],
                    [
                      tr("输入数据（时点数据 PIT）", "Input data (PIT)"),
                      <TextStatus value={d.data_status ?? null} />,
                    ],
                    ["WACC", fmtRatio(d.wacc)],
                    [
                      tr("永续增长", "Terminal growth"),
                      fmtRatio(d.terminal_growth),
                    ],
                    [
                      tr("不用于决策", "Disabled for decisions"),
                      d.disabled_downstream ? tr("是", "yes") : tr("否", "no"),
                    ],
                  ]}
                />
              </Panel>
              <Panel title={tr("情景", "Scenarios")}>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>{tr("情景", "Scenario")}</th>
                        <th className="num">{tr("合理价值", "Fair value")}</th>
                        <th>{tr("状态", "Status")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {SCENARIO_ORDER.map((name) => {
                        const s = byName.get(name);
                        return (
                          <tr key={name}>
                            <td>{scenarioLabel(name)}</td>
                            <td className="num">
                              {fmtNum(s?.fair_value ?? null)}
                            </td>
                            <td>
                              <TextStatus value={s?.status ?? null} />
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </Panel>
              <Panel
                title={tr(
                  "敏感性（WACC × 永续增长）",
                  "Sensitivity (WACC × terminal growth)",
                )}
                className="span-2"
              >
                <SensitivityTable cells={d.sensitivity} />
              </Panel>
            </div>
          );
        }}
      </ResourceView>
    </div>
  );
}
