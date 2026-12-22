// Factor risk page body (factor-risk-etf-v1). Hand-made TEST DATA, no network.
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { FactorRiskOut } from "../src/api/riskmodel";
import { FactorRiskBody } from "../src/pages/FactorRiskPage";

afterEach(cleanup);

const D: FactorRiskOut = {
  status: "OK",
  rule_version: "factor-risk-etf-v1",
  status_note: "UNVERIFIED",
  estimation_window: ["2025-12-17", "2026-12-18"],
  observations: 252,
  parameters: {},
  portfolio: { symbols: ["AAA", "BBB"], hypothetical: true, unavailable: [] },
  unavailable_factor_etfs: [],
  risk: {
    status: "OK",
    weights: { AAA: 0.5, BBB: 0.5 },
    excluded: [],
    predicted_vol: 0.25,
    factor_vol: 0.22,
    specific_vol: 0.12,
    realized_vol: 0.24,
    share: {
      factor: 0.77,
      specific: 0.23,
      market: 0.6,
      sector: 0.12,
      style: 0.05,
    },
    factors: [
      {
        key: "MKT",
        label: "大盘",
        group: "MARKET",
        exposure: 1.1,
        factor_vol: 0.18,
        contribution: 0.04,
        share: 0.6,
      },
      {
        key: "XLK",
        label: "科技",
        group: "SECTOR",
        exposure: 0.5,
        factor_vol: 0.08,
        contribution: 0.008,
        share: 0.12,
      },
    ],
    assets: [
      {
        symbol: "AAA",
        weight: 0.5,
        beta_market: 1.2,
        contribution: 0.03,
        share: 0.55,
        r_squared: 0.6,
      },
    ],
  },
  stress: [
    {
      key: "GFC_2008",
      label: "2008 金融危机",
      start: "2008-09-01",
      end: "2009-03-09",
      status: "PARTIAL",
      model_return: -0.42,
      market_return: -0.46,
      actual_return: null,
      actual_missing: ["BBB"],
      missing_factors: ["XLC", "MTUM"],
      missing_exposure_share: 0.1,
    },
  ],
  flags: ["HYPOTHETICAL_PORTFOLIO"],
};

describe("FactorRiskBody", () => {
  it("shows volatility, the risk sources, the hypothetical note and the stress gaps", () => {
    render(<FactorRiskBody d={D} />);
    expect(screen.getByText("25.0%")).toBeTruthy();
    expect(screen.getByRole("note").textContent).toContain("假设组合");
    expect(screen.getByText("-42.0%")).toBeTruthy();
    expect(screen.getByText(/BBB 当时无数据/)).toBeTruthy();
    expect(screen.getByText(/XLC, MTUM/)).toBeTruthy();
    expect(screen.getByText("科技")).toBeTruthy();
  });

  it("explains insufficient data instead of showing numbers", () => {
    render(
      <FactorRiskBody
        d={{
          ...D,
          risk: undefined,
          missing_etfs: ["XLC"],
          flags: ["FACTOR_ETF_DATA_MISSING"],
        }}
      />,
    );
    expect(screen.getByText("数据不足，无法估计")).toBeTruthy();
    expect(screen.getByText(/XLC/)).toBeTruthy();
  });
});

describe("Fama-French view", () => {
  const FF: FactorRiskOut = {
    ...D,
    rule_version: "factor-risk-ff-v1",
    data_end: "2026-10-30",
    lag_days: 51,
    stress: [],
    flags: ["FF_DATA_LAG", "HYPOTHETICAL_PORTFOLIO"],
    cross_check: {
      status: "OK",
      windows: {
        etf: ["2025-12-17", "2026-12-18"],
        ff: ["2025-10-29", "2026-10-30"],
      },
      predicted_vol: { etf: 0.3, ff: 0.33, relative_gap: 0.1 },
      market_beta: { etf: 1.1, ff: 1.2, gap: 0.1 },
      styles: [
        {
          ff: "SMB",
          etf: "IWM",
          ff_exposure: 0.4,
          etf_exposure: 0.3,
          verdict: "AGREE",
        },
        {
          ff: "HML",
          etf: "VLUE",
          ff_exposure: 0.3,
          etf_exposure: -0.2,
          verdict: "DISAGREE",
        },
      ],
      flags: ["CROSS_CHECK_STYLE_DISAGREE"],
    },
  };

  it("shows the data lag and the cross-check against the ETF model", () => {
    render(<FactorRiskBody d={FF} />);
    expect(screen.getByTestId("ff-lag").textContent).toContain("2026-10-30");
    expect(screen.getByTestId("ff-lag").textContent).toContain("51");
    expect(screen.getByText("与 ETF 模型交叉核对")).toBeTruthy();
    expect(screen.getByText("方向一致")).toBeTruthy();
    expect(screen.getByText("方向相反")).toBeTruthy();
    expect(screen.getByText(/有差异：CROSS_CHECK_STYLE_DISAGREE/)).toBeTruthy();
    expect(screen.getByText("同期市场")).toBeTruthy();
  });

  it("does not show FF notes on the ETF view", () => {
    render(<FactorRiskBody d={D} />);
    expect(screen.queryByTestId("ff-lag")).toBeNull();
    expect(screen.queryByText("与 ETF 模型交叉核对")).toBeNull();
  });
});

describe("PCA view", () => {
  const P: FactorRiskOut = {
    ...D,
    rule_version: "factor-risk-pca-v1",
    stress: [],
    stress_note: "NOT_APPLICABLE_STATISTICAL_FACTORS",
    flags: ["PCA_FACTOR_NOT_SPANNED_BY_ETFS"],
    risk: { ...D.risk!, share: { ...D.risk!.share, statistical: 0.77 } },
    pca: {
      universe: ["SPY", "AAA"],
      universe_etfs: ["SPY"],
      universe_stocks: ["AAA"],
      observations: 252,
      series: 30,
      lambda_plus: 1.81,
      k: 2,
      eigenvalues: [12.1, 2.4, 1.2],
      explained_by_k: 0.48,
      components: [
        {
          key: "PC1",
          eigenvalue: 12.1,
          explained: 0.4,
          spy_corr: 0.97,
          best_etf: "SPY",
          best_etf_corr: 0.97,
          spanned_by_etfs: true,
          top_loadings: [{ series: "SPY", loading: 0.28 }],
        },
        {
          key: "PC2",
          eigenvalue: 2.4,
          explained: 0.08,
          spy_corr: 0.05,
          best_etf: "XLE",
          best_etf_corr: 0.3,
          spanned_by_etfs: false,
          top_loadings: [{ series: "AAA", loading: 0.6 }],
        },
      ],
    },
    comparison: {
      models: [
        {
          model: "etf",
          rule_version: "x",
          status: "OK",
          window: ["2025-12-17", "2026-12-18"],
          predicted_vol: 0.36,
          realized_vol: 0.37,
          factor_share: 0.8,
          specific_share: 0.2,
        },
        {
          model: "pca",
          rule_version: "y",
          status: "OK",
          window: ["2025-12-17", "2026-12-18"],
          predicted_vol: 0.35,
          realized_vol: 0.37,
          factor_share: 0.7,
          specific_share: 0.3,
        },
      ],
      pca_vs_etf_vol_gap: -0.03,
      flags: [],
    },
  };

  it("shows components, the uncovered factor, the comparison and no stress replay", () => {
    render(<FactorRiskBody d={P} />);
    expect(screen.getByText("主成分（统计因子）")).toBeTruthy();
    expect(screen.getByText("ETF 模型未覆盖")).toBeTruthy();
    expect(
      screen.getByText("三个模型对比（同一组合、同一套价格）"),
    ).toBeTruthy();
    expect(screen.getByText(/Fama-French 数据这次没有取到/)).toBeTruthy();
    expect(screen.getByText(/统计因子模型不做历史回放/)).toBeTruthy();
    expect(screen.getByText("统计因子")).toBeTruthy();
  });
});
