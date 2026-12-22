// Research hint card + search box (hint-v1). Hand-made TEST DATA, no network.
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { HintOut } from "../src/api/hints";
import { HintBody } from "../src/components/HintCard";
import { SymbolSearch } from "../src/components/SymbolSearch";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const HINT: HintOut = {
  hint: "LEAN_BUY",
  hint_label: "偏多观察",
  score: 21.4,
  coverage: 0.7,
  components: [
    {
      name: "M",
      label: "价格动量",
      x: 0.4,
      confidence: 0.8,
      weight: 0.2,
      raw: 70,
      source: "TEST DATA",
      as_of: null,
    },
    {
      name: "R",
      label: "个股风险",
      x: 0,
      confidence: 0.9,
      weight: 0.15,
      raw: "R1",
      source: "TEST DATA",
      as_of: null,
    },
  ],
  reasons: ["动量偏强"],
  blocked_by: ["估值缺失: 最多偏多观察"],
  invalidation: ["动量跌破 50"],
  flags: ["VALUATION_IN_DECISIONS_DISABLED"],
  rule_version: "hint-v1",
  status: "UNVERIFIED_SIGNAL",
  note: "研究提示, 不是投资建议",
  instrument: { ref: "1", symbol: "ZZS1", name: "Test", adhoc: false },
  missing_components: ["V", "O", "N"],
};

describe("HintBody", () => {
  it("shows the hint, the no-advice warning and every missing component", () => {
    render(<HintBody d={HINT} />);
    expect(screen.getByText("偏多观察")).toBeTruthy();
    expect(screen.getByRole("note").textContent).toContain("不是投资建议");
    expect(screen.getByText(/数据覆盖 70%/)).toBeTruthy();
    expect(screen.getByText(/估值不参与提示/)).toBeTruthy();
    expect(screen.getByText("期权情绪")).toBeTruthy();
    expect(screen.getByText("新闻")).toBeTruthy();
  });

  it("shows a dash, not a number, when there is no score", () => {
    render(
      <HintBody
        d={{
          ...HINT,
          hint: "INSUFFICIENT_DATA",
          hint_label: "数据不足",
          score: null,
        }}
      />,
    );
    expect(screen.getByText("数据不足")).toBeTruthy();
    expect(screen.getByText("—")).toBeTruthy();
  });
});

describe("SymbolSearch", () => {
  it("lists hits from /search/instruments and says when the SEC map is missing", async () => {
    const body = {
      meta: {
        status: "PARTIAL",
        trust: "UNVERIFIED",
        calibration: null,
        as_of: null,
        known_at: null,
        sources: [],
        flags: ["SEC_TICKER_MAP_UNAVAILABLE"],
        errors: [],
        request_id: "t",
      },
      data: {
        query: "zz",
        flags: ["SEC_TICKER_MAP_UNAVAILABLE"],
        results: [
          {
            ticker: "ZZS1",
            name: "Test",
            cik: null,
            in_watchlist: true,
            instrument_ref: "1",
            match: "PREFIX",
          },
        ],
      },
    };
    const fetchMock = vi.fn(
      async (_url: string) =>
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);
    render(<SymbolSearch />);
    fireEvent.change(screen.getByLabelText("搜索股票"), {
      target: { value: "zz" },
    });
    await waitFor(() => expect(screen.getByText("ZZS1")).toBeTruthy());
    expect(screen.getByText(/SEC 代码表不可用/)).toBeTruthy();
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain(
      "/api/v1/search/instruments?q=zz",
    );
  });
});
