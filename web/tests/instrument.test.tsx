// Search by code + instrument page. Hand-made TEST DATA, no network.
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { SearchHit } from "../src/api/hints";
import type { CodeHit, InstrumentQuote } from "../src/api/instrumentCodes";
import { mergeHits } from "../src/components/SymbolSearch";
import { InstrumentBody, Sparkline } from "../src/pages/InstrumentPage";

afterEach(() => cleanup());

const sec = (
  ticker: string,
  ref = `adhoc:${ticker}`,
  watch = false,
): SearchHit => ({
  ticker,
  name: `${ticker} Corp`,
  cik: null,
  in_watchlist: watch,
  instrument_ref: ref,
  match: "EXACT",
});
const code = (
  ticker: string,
  kind: CodeHit["kind"],
  label: string,
  ref: string,
  page: CodeHit["page"],
  verified = true,
): CodeHit => ({
  ticker,
  name: `${ticker} name`,
  kind,
  kind_label: label,
  instrument_ref: ref,
  page,
  verified,
  details: {},
  match: "CODE",
});

describe("mergeHits", () => {
  it("puts derivatives first, labels SEC hits and adds ETFs the SEC map lacks", () => {
    const rows = mergeHits(
      [sec("ES"), sec("ESE")],
      [
        code("ES=F", "FUTURE", "期货", "future:ES=F", "instrument"),
        code("ES", "STOCK", "股票", "adhoc:ES", "stock"),
      ],
    );
    expect(rows.map((r) => [r.ticker, r.tag, r.page])).toEqual([
      ["ES=F", "期货", "instrument"],
      ["ES", "股票", "stock"],
      ["ESE", null, "stock"],
    ]);
    const voo = mergeHits(
      [],
      [code("VOO", "ETF", "ETF", "adhoc:VOO", "stock")],
    );
    expect(voo.map((r) => [r.ticker, r.tag, r.ref])).toEqual([
      ["VOO", "ETF", "adhoc:VOO"],
    ]);
    const seed = mergeHits(
      [sec("NVDA", "2", true)],
      [code("NVDA", "STOCK", "股票", "adhoc:NVDA", "stock")],
    );
    expect(seed.map((r) => [r.ref, r.tag, r.inWatchlist])).toEqual([
      ["2", "股票", true],
    ]);
    const unverified = mergeHits(
      [],
      [
        code(
          "NVDA261231C00150000",
          "OPTION",
          "期权",
          "option:NVDA261231C00150000",
          "instrument",
          false,
        ),
      ],
    );
    expect(unverified[0]?.unverified).toBe(true);
  });
});

const OPTION: InstrumentQuote = {
  ref: "option:ZZT270115P00090000",
  ticker: "ZZT270115P00090000",
  name: "ZZT Jan 2027 90 put",
  kind: "OPTION",
  kind_label: "期权",
  verified: true,
  underlying: "ZZT",
  underlying_quote: { lastPrice: 100 },
  underlying_history: { rv20: 0.2, rv60: 0.25 },
  contract: {
    symbol: "ZZT270115P00090000",
    type: "PUT",
    expiry: "2027-01-15",
    days: 26,
    strike: 90,
    bid: 1,
    ask: 1.1,
    last: 1.05,
    mid: 1.05,
    volume: 500,
    open_interest: 2000,
    iv: 0.4,
    moneyness: -0.1,
    liquidity_issues: [],
    greeks: {
      price: 1,
      delta: -0.2,
      gamma: 0.01,
      theta: -0.03,
      vega: 0.1,
      rho: -0.01,
    },
    greeks_basis: "BS",
  },
  iv_check: {
    fair_iv: 0.33,
    residual: 0.07,
    smile_z: 2.6,
    iv_over_rv20: 2,
    liquid: true,
    flags: ["IV_RICH", "IV_RICH_VS_RV"],
  },
  sell_put: {
    p_iv: 0.85,
    p_rv: 0.92,
    edge: 0.07,
    ev_per_contract: 35,
    break_even: 88.95,
    forecast_vol: 0.22,
    annualized_yield: 0.16,
    verdict: "WIN_RATE_HIGHER",
    reasons: ["AMERICAN_EXERCISE_IGNORED"],
  },
  errors: {},
};

describe("InstrumentBody", () => {
  it("shows an option contract with greeks, the IV check and the sell-put verdict", () => {
    render(<InstrumentBody d={OPTION} />);
    expect(screen.getByRole("note").textContent).toContain("不是投资建议");
    expect(screen.getByText("胜率增大")).toBeTruthy();
    expect(screen.getByText(/IV 偏高（高于同到期日曲线）/)).toBeTruthy();
    expect(
      screen
        .getByText(/打开个股一页通/)
        .closest("a")
        ?.getAttribute("href"),
    ).toBe("#/stock/adhoc%3AZZT");
    expect(screen.getByText("-0.200")).toBeTruthy();
  });

  it("shows an index with a link to its options view, and a future's contract", () => {
    const idx: InstrumentQuote = {
      ref: "index:^ZZX",
      ticker: "^ZZX",
      name: "Test Index",
      kind: "INDEX",
      kind_label: "指数",
      quote: { lastPrice: 17.4 },
      history: {
        closes_60: [
          ["2026-12-17", 18],
          ["2026-12-18", 17.4],
        ],
      } as InstrumentQuote["history"],
    };
    render(<InstrumentBody d={idx} />);
    expect(
      screen
        .getByText(/期权一页通/)
        .closest("a")
        ?.getAttribute("href"),
    ).toBe("#/stock/%5EZZX");
    cleanup();
    render(
      <InstrumentBody
        d={{
          ref: "future:ZZ=F",
          ticker: "ZZ=F",
          kind: "FUTURE",
          kind_label: "期货",
          contract: {
            front_month_of: "ZZ=F",
            contract: "ZZH27.CME",
            expires: "2027-03-19",
            note: "",
          },
        }}
      />,
    );
    expect(screen.getByText("ZZH27.CME")).toBeTruthy();
  });

  it("reports an unknown code", () => {
    render(
      <InstrumentBody
        d={{ ref: "future:QQ=F", error: "vendor does not know this code" }}
      />,
    );
    expect(screen.getByText("vendor does not know this code")).toBeTruthy();
  });

  it("draws a sparkline only with two or more points", () => {
    const { container } = render(<Sparkline points={[["a", 1]]} />);
    expect(container.querySelector("svg")).toBeNull();
  });
});
