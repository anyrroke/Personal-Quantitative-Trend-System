// Phase 11 pages: fixtures are the server's own output for the synthetic test data of
// tests/unit/portfolio_risk (in-memory loader, no network), so the pages are tested against the
// real response shapes.
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { NAV } from "../src/App";
import { setLang } from "../src/i18n";
import {
  parsePositions,
  PortfolioRiskPage,
} from "../src/pages/PortfolioRiskPage";
import {
  applyFilters,
  StrategyCoordinationPage,
} from "../src/pages/StrategyCoordinationPage";
import type { Instrument } from "../src/api/portfolioRisk";
import fx from "./fixtures/portfolio_risk.json";
import { envelope, errorBody, json, mockFetch } from "./helpers";

const META = {
  status: "PARTIAL" as const,
  trust: "UNVERIFIED" as const,
  flags: ["UNVERIFIED_MODEL", "NO_ADVICE", "SIMULATION_ONLY", "NO_EXECUTION"],
};

interface Call {
  path: string;
  method: string;
  body: unknown;
  url: URL;
}

function routes(over: Record<string, () => Response> = {}) {
  const calls: Call[] = [];
  mockFetch((p, init, u) => {
    const method = init.method ?? "GET";
    calls.push({
      path: p,
      method,
      body: init.body ? JSON.parse(String(init.body)) : null,
      url: u,
    });
    for (const [k, f] of Object.entries(over))
      if (`${method} ${p}`.startsWith(k)) return f();
    if (p === "/portfolio-risk/portfolios" && method === "GET")
      return json(envelope(fx.list, META));
    if (p === "/portfolio-risk/portfolios")
      return json(envelope({ id: "x" }, META));
    if (p.startsWith("/portfolio-risk/report/"))
      return json(envelope(fx.report, META));
    if (p.startsWith("/portfolio-risk/whatif/"))
      return json(envelope(fx.whatif, META));
    if (p.startsWith("/portfolio-risk/optimize/"))
      return json(envelope(fx.optimize, META));
    if (p.startsWith("/portfolio-risk/stress/"))
      return json(envelope(fx.stress, META));
    if (p.startsWith("/coordination/overview/"))
      return json(envelope(fx.coord_overview, META));
    if (p.startsWith("/coordination/whatif/"))
      return json(envelope(fx.coord_whatif, META));
    return json(envelope(null));
  });
  return calls;
}

afterEach(() => setLang("zh"));

describe("Portfolio risk page", () => {
  it("is in the navigation and has all sections (12 required + options risk)", () => {
    routes();
    expect(NAV.some((n) => n.page === "portfolio-risk")).toBe(true);
    expect(NAV.some((n) => n.page === "coordination")).toBe(true);
    render(<PortfolioRiskPage id="my-book" />);
    const tabs = screen.getAllByRole("tab").map((t) => t.textContent);
    expect(tabs).toEqual([
      "组合总览",
      "资产配置",
      "行业与主题暴露",
      "相关性热力图",
      "风险贡献",
      "历史 VaR / ES",
      "压力测试矩阵",
      "因子暴露",
      "期权风险",
      "组合优化",
      "假设模拟",
      "风险预算预警",
      "数据质量",
    ]);
    expect(screen.getByTestId("pr-disclaimer").textContent).toContain(
      "平台不会下单",
    );
  });

  it("shows server numbers and missing values as a dash, never 0", async () => {
    const calls = routes();
    render(<PortfolioRiskPage id="my-book" />);
    const t = await screen.findByTestId("pr-positions");
    const mu = within(t)
      .getAllByRole("row")
      .find((r) => r.textContent?.startsWith("MU"));
    expect(mu?.textContent).toContain("14,111"); // market value from the server
    expect(mu?.textContent).toContain("—"); // no cost basis -> no unrealised P&L
    expect(calls.some((c) => c.path === "/portfolio-risk/report/my-book")).toBe(
      true,
    );
  });

  it("drills from a sector to its assets and on to the strategy layer", async () => {
    routes();
    render(<PortfolioRiskPage id="my-book" />);
    await screen.findByTestId("pr-positions");
    fireEvent.click(screen.getByTestId("pr-tab-exposure"));
    const ex = await screen.findByTestId("pr-exposure");
    const semi = within(ex)
      .getAllByRole("row")
      .find((r) => r.textContent?.includes("Semiconductors"))!;
    fireEvent.click(semi);
    expect((await screen.findByTestId("pr-drill")).textContent).toContain(
      "Semiconductors",
    );
    const rows = within(screen.getByTestId("pr-contribution"))
      .getAllByRole("row")
      .slice(1);
    expect(rows.map((r) => r.children[0]!.textContent)).toEqual(["MU"]);
    fireEvent.click(screen.getByTestId("pr-to-coord-MU"));
    expect(window.location.hash).toBe("#/coordination/my-book%2FMU");
  });

  it("renders the heatmap, VaR, stress matrix, factors, options, budget and quality", async () => {
    routes();
    render(<PortfolioRiskPage id="my-book" />);
    await screen.findByTestId("pr-positions");
    fireEvent.click(screen.getByTestId("pr-tab-correlation"));
    expect(
      within(await screen.findByTestId("pr-heatmap")).getAllByText("1.00")
        .length,
    ).toBeGreaterThan(0);
    fireEvent.click(screen.getByTestId("pr-tab-var"));
    expect(await screen.findByTestId("pr-var")).toBeTruthy();
    fireEvent.click(screen.getByTestId("pr-tab-stress"));
    const m = await screen.findByTestId("pr-stress");
    expect(m.textContent).toContain("Nasdaq -5%");
    expect(m.textContent).toContain("—"); // NDX history missing in the test data: no number
    fireEvent.click(screen.getByTestId("pr-tab-factors"));
    expect((await screen.findByTestId("pr-factors")).textContent).toContain(
      "Market",
    );
    fireEvent.click(screen.getByTestId("pr-tab-options"));
    expect((await screen.findByTestId("pr-options")).textContent).toContain(
      "MODEL_FROM_IV",
    );
    expect(screen.getByTestId("pr-option-grid")).toBeTruthy();
    fireEvent.click(screen.getByTestId("pr-tab-budget"));
    const b = await screen.findByTestId("pr-budget");
    expect(within(b).getAllByRole("row")[1]!.textContent).toContain("超限");
    fireEvent.click(screen.getByTestId("pr-tab-quality"));
    expect((await screen.findByTestId("pr-governance")).textContent).toContain(
      "portfolio-risk-v1",
    );
  });

  it("posts what-if, custom stress and optimisation with the CSRF header", async () => {
    const calls = routes();
    render(<PortfolioRiskPage id="my-book" />);
    fireEvent.click(screen.getByTestId("pr-tab-whatif"));
    fireEvent.click(screen.getByTestId("pr-whatif-add"));
    fireEvent.click(screen.getByTestId("pr-whatif-run"));
    const res = await screen.findByTestId("pr-whatif-result");
    expect(res.textContent).toContain("原组合未改动");
    const w = calls.find((c) => c.path === "/portfolio-risk/whatif/my-book")!;
    expect(w.method).toBe("POST");
    expect(w.body).toEqual({
      edits: [{ op: "add_weight", symbol: "NVDA", weight: 0.02 }],
    });
    fireEvent.click(screen.getByTestId("pr-tab-optimize"));
    fireEvent.click(screen.getByTestId("pr-opt-run"));
    expect((await screen.findByTestId("pr-opt-result")).textContent).toContain(
      "XLU",
    );
    fireEvent.click(screen.getByTestId("pr-tab-stress"));
    fireEvent.click(await screen.findByTestId("pr-stress-run"));
    await waitFor(() =>
      expect(
        calls.some((c) => c.path === "/portfolio-risk/stress/my-book"),
      ).toBe(true),
    );
    const s = calls.find((c) => c.path === "/portfolio-risk/stress/my-book")!;
    expect((s.body as { shocks: Record<string, number> }).shocks).toEqual({
      SOX: -0.15,
    });
  });

  it("parses typed positions and rejects lines it does not understand", () => {
    const r = parsePositions(
      "mu 100\nMU 2027-03-19 p 90 2 iv=0.5\nnonsense line here",
    );
    expect(r.positions).toEqual([
      { symbol: "MU", quantity: 100 },
      {
        asset_type: "OPTION",
        underlying: "MU",
        expiry: "2027-03-19",
        right: "P",
        strike: 90,
        quantity: 2,
        multiplier: 100,
        iv: 0.5,
      },
    ]);
    expect(r.errors).toEqual(["nonsense line here"]);
  });

  it("shows the collecting placeholder instead of crashing while prices load", async () => {
    const wait = envelope(
      { id: "my-book", collecting: ["MU", "XLU"], failed: {}, note: "polling" },
      { status: "INSUFFICIENT_DATA", flags: ["PORTFOLIO_RISK_COLLECTING"] },
    );
    routes({ "GET /portfolio-risk/report/": () => json(wait) });
    render(<PortfolioRiskPage id="my-book" />);
    expect((await screen.findByTestId("pr-collecting")).textContent).toContain(
      "MU, XLU",
    );
  });

  it("retries by itself after a cold-start TIMEOUT and then shows the report", async () => {
    let n = 0;
    routes({
      "GET /portfolio-risk/report/": () =>
        n++ === 0
          ? errorBody("TIMEOUT", "request timed out", 504)
          : json(envelope(fx.report, META)),
    });
    render(<PortfolioRiskPage id="my-book" />);
    expect(
      await screen.findByTestId("pr-positions", {}, { timeout: 6000 }),
    ).toBeTruthy();
    expect(n).toBe(2);
  }, 10_000);

  it("handles a report without option positions", async () => {
    const noOpt: Record<string, unknown> = { ...fx.report };
    delete noOpt["options"];
    routes({
      "GET /portfolio-risk/report/": () => json(envelope(noOpt, META)),
    });
    render(<PortfolioRiskPage id="my-book" />);
    await screen.findByTestId("pr-positions");
    fireEvent.click(screen.getByTestId("pr-tab-options"));
    expect(await screen.findByText("组合没有期权持仓")).toBeTruthy();
  });

  it("speaks English when switched", async () => {
    setLang("en");
    routes();
    render(<PortfolioRiskPage id="my-book" />);
    expect(screen.getAllByRole("tab")[0]!.textContent).toBe(
      "Portfolio overview",
    );
  });
});

describe("Strategy coordination page", () => {
  it("has the 12 sections and sends the query", async () => {
    const calls = routes();
    render(<StrategyCoordinationPage param="my-book" />);
    expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual([
      "组合策略总览",
      "CTA 信号矩阵",
      "多周期趋势矩阵",
      "期权动量确认",
      "基本面 / DCF 背景",
      "策略冲突监控",
      "风险预算监控",
      "行业风险集中度",
      "风险调整仓位",
      "策略到组合假设模拟",
      "风险调整建议",
      "信号新鲜度 / 数据质量",
    ]);
    await screen.findByTestId("co-instruments");
    fireEvent.change(screen.getByTestId("co-detail-symbols"), {
      target: { value: "nvda" },
    });
    fireEvent.change(screen.getByTestId("co-regime"), {
      target: { value: "HIGH_VOLATILITY" },
    });
    fireEvent.click(screen.getByTestId("co-apply"));
    await waitFor(() =>
      expect(
        calls.some(
          (c) => c.url.searchParams.get("regime") === "HIGH_VOLATILITY",
        ),
      ).toBe(true),
    );
    const last = calls
      .filter((c) => c.path === "/coordination/overview/my-book")
      .at(-1)!;
    expect(last.url.searchParams.get("detail")).toBe("NVDA");
  });

  it("filters by instrument, sector, strategy and horizon without asking the server", async () => {
    const calls = routes();
    render(<StrategyCoordinationPage param="my-book" />);
    const t = await screen.findByTestId("co-instruments");
    const n = calls.length;
    expect(within(t).getAllByRole("row")).toHaveLength(5);
    fireEvent.change(screen.getByTestId("co-f-sector"), {
      target: { value: "Semiconductors" },
    });
    const rows = within(screen.getByTestId("co-instruments"))
      .getAllByRole("row")
      .slice(1);
    expect(rows.map((r) => r.children[0]!.textContent)).toEqual(["MU", "NVDA"]);
    expect(calls.length).toBe(n);
    const inst = fx.coord_overview.instruments as unknown as Instrument[];
    const f = {
      instrument: "",
      sector: "",
      theme: "",
      strategy: "",
      horizon: "",
      level: "",
    };
    expect(
      applyFilters(inst, { ...f, instrument: "nv" }).map((i) => i.symbol),
    ).toEqual(["NVDA"]);
    expect(
      applyFilters(inst, { ...f, theme: "AI Infrastructure" }).map(
        (i) => i.symbol,
      ),
    ).toEqual(["MU", "NVDA"]);
    expect(
      applyFilters(inst, { ...f, strategy: "MTF", horizon: "INTRADAY" }),
    ).toHaveLength(4);
  });

  it("drills into an instrument with its signals, sizing basis and trace", async () => {
    routes();
    render(<StrategyCoordinationPage param="my-book/MU" />);
    const d = await screen.findByTestId("co-detail");
    expect(d.textContent).toContain("MU:CTA".split(":")[1]!);
    expect(screen.getByTestId("co-explanation").textContent).toContain(
      "model target",
    );
    expect(screen.getByTestId("co-trace").textContent).toContain("MU:MTF_4H");
    fireEvent.click(screen.getByTestId("co-detail-whatif"));
    const edits = await screen.findByTestId("co-whatif-edits");
    expect(edits.textContent).toContain('"symbol":"MU"');
  });

  it("shows the collecting placeholder while signals load", async () => {
    const wait = envelope(
      {
        id: "my-book",
        collecting_prices: ["NVDA"],
        collecting: { cta: ["MU"], options: [], valuation: [] },
        failed: {},
      },
      { status: "INSUFFICIENT_DATA", flags: ["COORDINATION_COLLECTING"] },
    );
    routes({ "GET /coordination/overview/": () => json(wait) });
    render(<StrategyCoordinationPage param="my-book" />);
    expect((await screen.findByTestId("pr-collecting")).textContent).toContain(
      "NVDA",
    );
  });

  it("shows conflicts, suggestions with reasons, and a traceable what-if", async () => {
    const calls = routes();
    render(<StrategyCoordinationPage param="my-book" />);
    await screen.findByTestId("co-instruments");
    fireEvent.click(screen.getByTestId("co-tab-conflicts"));
    expect((await screen.findByTestId("co-conflicts")).textContent).toContain(
      "数据冲突",
    );
    fireEvent.click(screen.getByTestId("co-tab-adjust"));
    const s = await screen.findByTestId("co-suggestions");
    expect(s.textContent).toContain("model target");
    expect(screen.getByTestId("co-plans").textContent).toContain(
      "RISK_CONSTRAINED_TARGETS",
    );
    fireEvent.click(screen.getByTestId("co-tab-fresh"));
    expect((await screen.findByTestId("co-versions")).textContent).toContain(
      "coordination=",
    );
    fireEvent.click(screen.getByTestId("co-tab-whatif"));
    fireEvent.click(screen.getByTestId("co-whatif-add"));
    fireEvent.click(screen.getByTestId("co-whatif-run"));
    expect((await screen.findByTestId("co-alignment")).textContent).toContain(
      "100.00%",
    );
    const w = calls.find((c) => c.path === "/coordination/whatif/my-book")!;
    expect(w.body).toEqual({
      edits: [
        {
          op: "scale_group",
          dimension: "sector",
          group: "Semiconductors",
          factor: 0.8,
        },
      ],
    });
  });
});
