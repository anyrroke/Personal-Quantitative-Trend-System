// CTA page: fixtures are the server's own output for in-memory synthetic bars
// (tests/unit/cta fake loader), so the page is tested against the real response shape.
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
import { CtaPage } from "../src/pages/CtaPage";
import fx from "./fixtures/cta.json";
import { envelope, json, mockFetch } from "./helpers";

const META = {
  status: "PARTIAL" as const,
  trust: "UNVERIFIED" as const,
  flags: ["UNVERIFIED_SIGNAL", "NO_ADVICE", "SIMULATED_POSITIONS_ONLY"],
};

function routes(over: Record<string, unknown> = {}) {
  const urls: URL[] = [];
  mockFetch((p, _init, u) => {
    urls.push(u);
    for (const [k, v] of Object.entries(over))
      if (p.startsWith(k)) return json(v);
    if (p === "/cta/overview") return json(envelope(fx.overview, META));
    if (p.startsWith("/cta/signal/")) return json(envelope(fx.signal, META));
    if (p === "/cta/portfolio") return json(envelope(fx.portfolio, META));
    if (p === "/cta/backtest")
      return json(
        envelope(fx.backtest, {
          ...META,
          flags: [...META.flags, "SURVIVORSHIP_BIAS_PRESENT"],
        }),
      );
    return json(envelope(null));
  });
  return urls;
}

afterEach(() => setLang("zh"));

describe("CTA page", () => {
  it("is in the navigation and has all 12 sections", () => {
    routes();
    expect(NAV.some((n) => n.page === "cta")).toBe(true);
    render(<CtaPage />);
    const tabs = screen.getAllByRole("tab");
    expect(tabs).toHaveLength(12);
    expect(tabs.map((t) => t.textContent)).toEqual([
      "总览",
      "市场状态",
      "趋势强度排行",
      "信号扫描",
      "突破扫描",
      "动量排行",
      "波动率监控",
      "仓位计算",
      "组合风险",
      "回测",
      "策略对比",
      "信号解释",
    ]);
    expect(screen.getByTestId("cta-disclaimer").textContent).toContain(
      "平台不会下单",
    );
  });

  it("ranks by trend score and sends the filters", async () => {
    const urls = routes();
    render(<CtaPage />);
    fireEvent.click(screen.getByTestId("cta-tab-ranking"));
    const table = await screen.findByTestId("cta-ranking");
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((r) => r.children[1]!.textContent)).toEqual([
      "SPY",
      "UPA",
      "DOWN",
    ]);
    expect(rows[2]!.textContent).toContain("偏空");
    fireEvent.change(screen.getByTestId("cta-symbols"), {
      target: { value: "mu, nvda" },
    });
    fireEvent.change(screen.getByTestId("cta-timeframe"), {
      target: { value: "4h" },
    });
    fireEvent.change(screen.getByTestId("cta-direction"), {
      target: { value: "LONG" },
    });
    fireEvent.click(screen.getByTestId("cta-apply"));
    await waitFor(() => expect(urls.length).toBeGreaterThan(1));
    const q = urls[urls.length - 1]!.searchParams;
    expect(q.get("symbols")).toBe("MU, NVDA");
    expect(q.get("timeframe")).toBe("4h");
    expect(q.get("direction")).toBe("LONG");
  });

  it("filters to index ETFs on the page", async () => {
    routes();
    render(<CtaPage />);
    fireEvent.change(screen.getByTestId("cta-scope"), {
      target: { value: "indexes" },
    });
    fireEvent.click(screen.getByTestId("cta-apply"));
    fireEvent.click(screen.getByTestId("cta-tab-ranking"));
    const table = await screen.findByTestId("cta-ranking");
    await waitFor(() =>
      expect(
        within(table)
          .getAllByRole("row")
          .slice(1)
          .map((r) => r.children[1]!.textContent),
      ).toEqual(["SPY"]),
    );
  });

  it("shows sizing with the binding limit and the volatility monitor", async () => {
    routes();
    render(<CtaPage />);
    fireEvent.click(screen.getByTestId("cta-tab-sizing"));
    const t = await screen.findByTestId("cta-sizing");
    expect(t.textContent).toContain("风险预算");
    fireEvent.click(screen.getByTestId("cta-tab-volatility"));
    expect((await screen.findByTestId("cta-vol")).textContent).toContain("%");
    fireEvent.click(screen.getByTestId("cta-tab-momentum"));
    expect((await screen.findByTestId("cta-momentum")).textContent).toContain(
      "UPA",
    );
  });

  it("clicking a symbol opens its full explanation", async () => {
    routes();
    render(<CtaPage />);
    fireEvent.click(screen.getByTestId("cta-tab-signals"));
    const t = await screen.findByTestId("cta-signals");
    fireEvent.click(within(t).getByText("UPA"));
    const ex = await screen.findByTestId("cta-explain");
    expect(ex.textContent).toContain("市场状态证据");
    expect(ex.textContent).toContain("时间序列动量");
    expect(ex.textContent).toContain("各策略贡献");
    expect(ex.textContent).toContain(fx.signal.config.params_hash);
    expect(screen.getByTestId("cta-chart")).toBeTruthy();
  });

  it("portfolio risk shows exposure, heat and correlation", async () => {
    routes();
    render(<CtaPage />);
    fireEvent.click(screen.getByTestId("cta-tab-portfolio"));
    const p = await screen.findByTestId("cta-portfolio");
    expect(p.textContent).toContain("总敞口");
    expect(p.textContent).toContain("组合热度");
    expect(screen.getByTestId("cta-corr")).toBeTruthy();
  });

  it("runs a back-test and compares strategies, including vol-matched", async () => {
    const urls = routes();
    render(<CtaPage />);
    fireEvent.click(screen.getByTestId("cta-tab-backtest"));
    fireEvent.change(screen.getByTestId("cta-bt-symbols"), {
      target: { value: "upa,down" },
    });
    fireEvent.click(screen.getByTestId("cta-bt-run"));
    const bt = await screen.findByTestId("cta-backtest");
    expect(bt.textContent).toContain("走步样本外检验");
    expect(bt.textContent).toContain("参数敏感性");
    const q = urls[urls.length - 1]!.searchParams;
    expect(q.get("symbols")).toBe("UPA,DOWN");
    fireEvent.click(screen.getByTestId("cta-tab-compare"));
    const cmp = await screen.findByTestId("cta-compare");
    expect(cmp.textContent).toContain("买入持有");
    expect(cmp.textContent).toContain("现有技术趋势规则");
    expect(cmp.textContent).toContain("同波动率对比");
  });

  it("reports a failed symbol instead of hiding it", async () => {
    routes({
      "/cta/overview": envelope(
        {
          ...fx.overview,
          failed: [
            {
              symbol: "BAD",
              error: "DATA_SOURCE_UNAVAILABLE",
              detail: "yahoo unreachable",
              sector: "Other",
            },
          ],
        },
        { ...META, flags: [...META.flags, "SOME_SYMBOLS_UNAVAILABLE"] },
      ),
    });
    render(<CtaPage />);
    expect((await screen.findByTestId("cta-failed")).textContent).toContain(
      "BAD",
    );
  });

  it("switches to English", async () => {
    setLang("en");
    routes();
    render(<CtaPage />);
    expect(screen.getAllByRole("tab")[11]!.textContent).toBe(
      "Signal explanation",
    );
    fireEvent.click(screen.getByTestId("cta-tab-ranking"));
    const t = await screen.findByTestId("cta-ranking");
    expect(t.textContent).toContain("Short");
    expect(t.textContent).not.toMatch(/[\u4e00-\u9fff]/);
  });
});
