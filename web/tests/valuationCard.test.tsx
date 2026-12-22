/** Valuation card (dcf-input-v1). TEST DATA only. */
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { StockValuation } from "../src/api/stockValuation";
import { ValuationBody, ValuationCard } from "../src/components/ValuationCard";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const META = {
  status: "PARTIAL",
  trust: "UNVERIFIED",
  calibration: null,
  as_of: null,
  known_at: null,
  sources: ["sec_edgar"],
  flags: [],
  errors: [],
  request_id: "t",
};
const INPUTS: StockValuation["inputs"] = {
  rule_version: "dcf-input-v1.1",
  calibration: "UNVALIDATED",
  company: {
    symbol: "TST",
    name: "Test Corp",
    cik: "1",
    sic: "3674",
    industry: "Semiconductors",
  },
  fetched_at: "2026-12-22T15:00:00+00:00",
  sources: ["sec_edgar", "longbridge"],
  notes: [],
  applicable: true,
  reasons: [],
  input_flags: ["GROWTH_LIMITED"],
  assumptions: [
    {
      name: "wacc",
      base: 0.1,
      bear: 0.11,
      bull: 0.09,
      formula: "E/(D+E) x ...",
      inputs: {},
    },
  ],
  market: {
    price: { value: 30, date: "2026-12-21", source: "longbridge:daily close" },
    price_1y_ago: null,
    risk_free: { value: 0.0498, date: "2026-12-18", source: "fred:DGS10" },
    beta: { value: 1.2, date: "2026-12-22", source: "fmp:profile.beta" },
  },
  crosscheck: {
    rule_version: "crosscheck-v1",
    threshold: 0.02,
    blocking: false,
    items: [
      {
        item: "price",
        primary: 30,
        primary_source: "longbridge:daily close",
        other: 30.1,
        other_source: "yahoo:daily close",
        difference: 0.0033,
        status: "OK",
        note: "",
      },
      {
        item: "revenue FY2026-09-03",
        primary: 100,
        primary_source: "sec_edgar",
        other: null,
        other_source: null,
        difference: null,
        status: "NOT_CHECKED",
        note: "no second source",
      },
    ],
  },
  fundamentals: {
    rule_version: "fundamentals-v1",
    price: 30,
    shares: 1.1e9,
    shares_source: "cover page (dei)",
    anchors: [
      {
        name: "ncav",
        per_share: null,
        formula: "x",
        inputs: {},
        reason: "current assets or total liabilities not reported",
      },
      {
        name: "epv",
        per_share: 12.5,
        formula: "mean operating income",
        inputs: {},
        reason: null,
      },
    ],
    growth_premium: 17.5,
    implied_growth: 0.0412,
    implied_growth_formula: "g = (EV x WACC - FCF) / (EV + FCF)",
    trend: [
      {
        period_end: "2026-09-03",
        revenue_growth: 0.5,
        operating_margin: 0.3,
        roe: 0.25,
      },
    ],
    flags: ["EPV_SHORT_HISTORY"],
  },
  financials: [
    {
      period: "FY2026",
      period_end: "2026-09-03",
      filed_at: "2026-10-30T20:00:00+00:00",
      revenue: 133188000000,
      operating_income: 99340000000,
      net_income: 84969000000,
      free_cash_flow: null,
      cash: 1e9,
      total_debt: 2e9,
    },
  ],
};
const D: StockValuation = {
  street: {
    rule_version: "street-v1",
    band: 0.2,
    methods: [
      {
        name: "analyst_target",
        value: 45,
        low: 35,
        high: 60,
        confidence: "HIGH",
        formula: "median",
        inputs: {},
        reason: null,
      },
      {
        name: "forward_pe_sector",
        value: null,
        low: null,
        high: null,
        confidence: "MEDIUM",
        formula: "x",
        inputs: {},
        reason: "sector ETF P/E unavailable",
      },
      {
        name: "consensus_dcf",
        value: 52,
        low: null,
        high: null,
        confidence: "MEDIUM",
        formula: "10y",
        inputs: {},
        reason: null,
      },
    ],
    price: 30,
    central: 45,
    low: 40,
    high: 52,
    verdict: "UNDERVALUED",
    indicators: {
      forward_pe: 8.51,
      peg: 0.1,
      recommendations: {
        strongBuy: 11,
        buy: 40,
        hold: 12,
        sell: 2,
        strongSell: 0,
      },
    },
    flags: [],
  },
  report: {
    scenarios: [
      { name: "BULL", fair_value: 50, status: "OK" },
      { name: "BASE", fair_value: 40, status: "OK" },
      { name: "BEAR", fair_value: null, status: "INSUFFICIENT_DATA" },
    ],
    fair_value: 40,
    margin_of_safety: 0.25,
    valuation_status: "INSUFFICIENT_DATA",
    data_status: "COMPLETE",
    wacc: 0.1,
    terminal_growth: 0.03,
    valuation_score: null,
    confidence: 0.5,
    current_price: 30,
    scenario_reasons: { BEAR: ["terminal-year FCF <= 0"] },
  },
  inputs: INPUTS,
};
const json = (body: unknown) =>
  new Response(JSON.stringify(body), {
    status: 200,
    headers: { "content-type": "application/json" },
  });

describe("valuation card", () => {
  it("shows the verdict, scenarios, assumptions, filings and why a scenario is missing", () => {
    render(<ValuationBody d={D} />);
    expect(screen.getByTestId("val-verdict").textContent).toBe(
      "数据不足，不下结论",
    );
    expect(screen.getByText("terminal-year FCF <= 0")).toBeTruthy();
    expect(screen.getByTestId("val-assumptions").textContent).toContain(
      "10.0%",
    );
    expect(screen.getByTestId("val-financials").textContent).toContain(
      "133.19",
    );
    expect(screen.getByText(/fred:DGS10/)).toBeTruthy();
    expect(screen.getByText(/GROWTH_LIMITED/)).toBeTruthy();
    expect(screen.getByTestId("val-street-verdict").textContent).toBe("低估");
    const street = screen.getByTestId("val-street").textContent ?? "";
    expect(street).toContain("sector ETF P/E unavailable");
    expect(street).toContain("8.51");
    expect(street).toContain("强买 11");
    const check = screen.getByTestId("val-crosscheck").textContent ?? "";
    expect(check).toContain("一致");
    expect(check).toContain("未能核对");
    const ladder = screen.getByTestId("val-fundamentals").textContent ?? "";
    expect(ladder).toContain("total liabilities not reported");
    expect(ladder).toContain("12.50");
    expect(screen.getByTestId("val-premium").textContent).toBe("17.50");
    expect(screen.getByTestId("val-implied").textContent).toBe("4.1%");
    expect(screen.getByTestId("val-trend").textContent).toContain("50.0%");
  });

  it("says why a symbol has no statements", () => {
    render(
      <ValuationBody
        d={{
          report: null,
          inputs: {
            ...INPUTS,
            assumptions: [],
            financials: [],
            fundamentals: null,
            crosscheck: null,
            notes: ["not in the SEC company ticker list"],
          },
        }}
      />,
    );
    expect(screen.getByTestId("val-none").textContent).toContain(
      "not in the SEC company ticker list",
    );
  });

  it("waits while the filings are collected, explains a server without SEC", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        json({
          meta: { ...META, flags: ["VALUATION_COLLECTING"] },
          data: null,
        }),
      ),
    );
    render(<ValuationCard symbol="TST" />);
    await waitFor(() =>
      expect(screen.getByTestId("val-collecting")).toBeTruthy(),
    );
    cleanup();
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        json({
          meta: { ...META, flags: ["FINANCIALS_NOT_CONFIGURED"] },
          data: null,
        }),
      ),
    );
    render(<ValuationCard symbol="TST" />);
    await waitFor(() =>
      expect(screen.getByTestId("val-not-configured").textContent).toContain(
        "sec_edgar",
      ),
    );
  });
});
