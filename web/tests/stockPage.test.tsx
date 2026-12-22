// One-page stock view (edge-v1). Hand-made TEST DATA, no network.
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { OptionsEdge, StockPageOut } from "../src/api/stockPage";
import { isCollecting, sectionError, stockPageApi } from "../src/api/stockPage";
import { SymbolSearch } from "../src/components/SymbolSearch";
import { parseRef, pct, StockPageBody } from "../src/pages/StockPage";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.location.hash = "";
});

const EDGE: OptionsEdge = {
  symbol: "ZZT",
  as_of: "2026-12-19T20:00:00+00:00",
  provider: "yahoo_market",
  data_flags: ["UNOFFICIAL_SOURCE"],
  rule_version: "edge-v1",
  flags: ["UNVERIFIED_SIGNAL", "NO_ADVICE"],
  summary: {
    spot: 100,
    iv30: 0.3,
    atm_iv_30d_expiry: 0.3,
    put25_iv: 0.33,
    call25_iv: 0.28,
    expiry_30d: "2027-01-15",
    rv20: 0.2,
    rv60: 0.22,
    iv30_over_rv20: 1.5,
    iv30_rank: null,
    iv30_percentile: null,
    iv_history_sessions: 1,
    iv_history_status: "INSUFFICIENT_IV_HISTORY",
    earnings: null,
  },
  iv_rich: {
    contracts_checked: 120,
    rich: [
      {
        contract: "ZZT270115P00090000",
        type: "PUT",
        expiry: "2027-01-15",
        days: 27,
        strike: 90,
        iv: 0.45,
        fair_iv: 0.35,
        residual: 0.1,
        smile_z: 4.2,
        iv_over_iv30: 1.5,
        iv_over_rv20: 2.25,
        liquid: true,
        flags: ["IV_RICH", "IV_RICH_VS_RV"],
      },
    ],
    rich_vs_rv: 3,
  },
  sell_put: {
    verdict_counts: { WIN_RATE_HIGHER: 1, NO_CALL: 4 },
    best: [
      {
        contract: "ZZT270115P00095000",
        expiry: "2027-01-15",
        days: 27,
        strike: 95,
        premium: 1.5,
        break_even: 93.5,
        iv: 0.3,
        forecast_vol: 0.2,
        p_iv: 0.7,
        p_rv: 0.78,
        edge: 0.08,
        ev_per_contract: 42,
        return_on_capital: 0.0044,
        annualized_yield: 0.22,
        verdict: "WIN_RATE_HIGHER",
        reasons: ["AMERICAN_EXERCISE_IGNORED"],
      },
    ],
  },
  deep_otm_calls: {
    count: 10,
    speculation: [
      {
        contract: "ZZT270115C00130000",
        expiry: "2027-01-15",
        days: 27,
        strike: 130,
        otm_pct: 0.3,
        delta: 0.04,
        iv: 0.4,
        smile_z: 0.5,
        volume: 5000,
        open_interest: 100,
        volume_oi: 50,
        premium_traded: 60000,
        flags: ["FLOW_DIRECTION_UNCERTAIN", "DEEP_OTM_CALL_SPECULATION"],
      },
    ],
    overpriced: [],
    top_premium: [],
  },
  inputs: {
    spot_source: "TEST DATA",
    risk_free_rate: 0.04,
    rate_basis: "TEST",
    expiries: ["2027-01-15"],
    contracts: 120,
    daily_closes: 250,
    earnings_next: null,
    earnings_typical_move: null,
    earnings_history_n: 0,
    earnings_source: "none",
  },
  errors: {},
};

const PAGE: StockPageOut = {
  symbol: "ZZT",
  generated_at: "2026-12-19T20:00:00+00:00",
  cached: false,
  age_seconds: 0,
  iv_archive: null,
  iv_history_sessions: 1,
  flags: ["UNVERIFIED_SIGNAL", "NO_ADVICE"],
  note: "Research only",
  options_edge: EDGE,
  short: {
    flags: ["FINRA_FACILITIES_ONLY"],
    errors: {},
    short_ratio_last: 0.36,
    short_ratio_avg20: 0.33,
    short_interest: [],
  },
  news: {
    errors: {},
    sec: [
      {
        published_at: "2026-12-18T22:00:00+00:00",
        headline: "8-K - ZZT CORP: Item 2.02",
        url: "https://www.sec.gov/x",
        topics: [],
      },
    ],
    prnewswire: [],
  },
};

describe("parseRef", () => {
  it("maps seed ids, adhoc refs and bare tickers", () => {
    expect(parseRef("7")).toEqual({ ticker: null, hintRef: "7", seedId: "7" });
    expect(parseRef("adhoc:brk.b")).toEqual({
      ticker: "BRK.B",
      hintRef: "adhoc:BRK.B",
      seedId: null,
    });
    expect(parseRef("nvda").hintRef).toBe("adhoc:NVDA");
  });
});

describe("StockPageBody", () => {
  it("shows every section, the no-advice note and the sell-put verdict", () => {
    render(<StockPageBody d={PAGE} />);
    expect(screen.getByRole("note").textContent).toContain("不是投资建议");
    expect(screen.getByText("ZZT270115P00090000")).toBeTruthy();
    expect(screen.getAllByText("胜率增大").length).toBeGreaterThan(0);
    expect(screen.getByText("疑似投机买入")).toBeTruthy();
    expect(screen.getByText("36.0%")).toBeTruthy();
    const link = screen.getByText(
      "8-K - ZZT CORP: Item 2.02",
    ) as HTMLAnchorElement;
    expect(link.rel).toContain("noopener");
    expect(screen.getByText(/满 20 天才有百分位/)).toBeTruthy();
  });

  it("reports a failed section without hiding the others", () => {
    const d = { ...PAGE, short: { error: "ProviderUnavailableError: down" } };
    expect(sectionError(d.short)).toBe("ProviderUnavailableError: down");
    render(<StockPageBody d={d} />);
    expect(
      screen.getByText(/这一块没取到数据：ProviderUnavailableError/),
    ).toBeTruthy();
    expect(screen.getByText("ZZT270115P00090000")).toBeTruthy();
  });

  it("tells a COLLECTING answer from a finished page", () => {
    expect(
      isCollecting({
        symbol: "ZZT",
        collecting: true,
        note: "first fetch still running",
      }),
    ).toBe(true);
    expect(isCollecting(PAGE)).toBe(false);
    expect(isCollecting(null)).toBe(false);
  });

  it("warns when most of the chain has no quotes", () => {
    const stale = {
      ...EDGE,
      data_flags: ["QUOTES_MISSING_MOST_CHAIN"],
      inputs: {
        ...EDGE.inputs,
        quote_check: {
          contracts: 100,
          iv_dropped_no_quote: 90,
          iv_dropped_below_1pct: 0,
          share_dropped: 0.9,
          chain_quotes_missing: true,
        },
      },
    };
    render(<StockPageBody d={{ ...PAGE, options_edge: stale }} />);
    expect(screen.getByRole("alert").textContent).toContain("没有买卖报价");
    expect(screen.getByRole("alert").textContent).toContain("90%");
  });

  it("formats percentages and missing values", () => {
    expect(pct(0.1234)).toBe("12.3%");
    expect(pct(null)).toBe("—");
  });
});

describe("stock page client + search target", () => {
  it("calls /stock-page/<ticker> with refresh only when asked", async () => {
    const env = {
      meta: {
        status: "PARTIAL",
        trust: "UNVERIFIED",
        calibration: null,
        as_of: null,
        known_at: null,
        sources: [],
        flags: [],
        errors: [],
        request_id: "t",
      },
      data: PAGE,
    };
    const fetchMock = vi.fn(
      async (_url: string) =>
        new Response(JSON.stringify(env), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);
    await stockPageApi.page("BRK.B");
    await stockPageApi.page("NVDA", true);
    expect(String(fetchMock.mock.calls[0]?.[0])).toMatch(
      /\/api\/v1\/stock-page\/BRK\.B$/,
    );
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain(
      "/api/v1/stock-page/NVDA?refresh=true",
    );
  });

  it("search with target=stock opens the one-page view", async () => {
    const body = {
      meta: {
        status: "OK",
        trust: "VERIFIED",
        calibration: null,
        as_of: null,
        known_at: null,
        sources: [],
        flags: [],
        errors: [],
        request_id: "t",
      },
      data: {
        query: "zz",
        flags: [],
        results: [
          {
            ticker: "ZZA",
            name: "Test",
            cik: null,
            in_watchlist: false,
            instrument_ref: "adhoc:ZZA",
            match: "EXACT",
          },
        ],
      },
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify(body), {
            status: 200,
            headers: { "content-type": "application/json" },
          }),
      ),
    );
    render(<SymbolSearch target="stock" />);
    fireEvent.change(screen.getByLabelText("搜索股票"), {
      target: { value: "zz" },
    });
    await waitFor(() => expect(screen.getByText("ZZA")).toBeTruthy());
    fireEvent.click(screen.getByText("ZZA"));
    expect(window.location.hash).toBe("#/stock/adhoc%3AZZA");
  });
});
