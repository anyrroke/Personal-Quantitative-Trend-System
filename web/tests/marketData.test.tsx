/** broker-data-v1 panel, the "2~NVDA" route and IBKR search hits. TEST DATA only. */
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { BrokerOverview } from "../src/api/brokerData";
import { CandleChart } from "../src/components/CandleChart";
import type { CodeHit } from "../src/api/instrumentCodes";
import {
  MarketDataBody,
  MarketDataPanel,
} from "../src/components/MarketDataPanel";
import { mergeHits, SymbolSearch } from "../src/components/SymbolSearch";
import { parseRef } from "../src/pages/StockPage";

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
  sources: ["ibkr"],
  flags: ["DELAYED_QUOTES"],
  errors: [],
  request_id: "t",
};
const bars = [1, 2, 3].map((c) => ({
  t: `2026-12-1${c}T14:30:00+00:00`,
  o: c,
  h: c,
  l: c,
  c,
  v: 1,
}));
const D: BrokerOverview = {
  rule_version: "broker-data-v1",
  symbol: "MU",
  kind: "STOCK",
  as_of: "2026-12-22T15:00:00+00:00",
  quote: {
    source: "ibkr",
    data: {
      last: 777.86,
      prev_close: 800,
      bid: null,
      ask: null,
      volume: 1000,
      feed: "DELAYED",
      timestamp: "2026-12-22T14:59:00+00:00",
      timestamp_basis: "RECEIVED",
    },
    attempts: [
      {
        source: "longbridge",
        status: "ERROR",
        detail: "PermissionDeniedError: no quote permission",
      },
      { source: "ibkr", status: "OK", detail: null },
    ],
  },
  bars_1d: {
    source: "longbridge",
    data: bars,
    attempts: [{ source: "longbridge", status: "OK", detail: null }],
  },
  bars_1h: {
    source: null,
    data: null,
    attempts: [
      {
        source: "longbridge",
        status: "TIMEOUT",
        detail: "no answer within 3.5 s",
      },
    ],
  },
  options: {
    source: "ibkr",
    data: ["2027-01-15"],
    attempts: [{ source: "ibkr", status: "OK", detail: null }],
  },
  unavailable: ["bars_1h"],
};

const json = (body: unknown) =>
  new Response(JSON.stringify(body), {
    status: 200,
    headers: { "content-type": "application/json" },
  });

describe("market data panel", () => {
  it("shows the source, the delayed feed and why other sources gave nothing", () => {
    render(<MarketDataBody d={D} />);
    expect(screen.getByTestId("md-quote").textContent).toContain("777.86");
    expect(screen.getByText("盈透")).toBeTruthy();
    expect(screen.getByText("延迟（约 15 分钟）")).toBeTruthy();
    expect(screen.getByTestId("why-quote").textContent).toContain(
      "长桥出错（PermissionDeniedError: no quote permission）",
    );
    expect(screen.getByTestId("why-bars_1h").textContent).toContain(
      "所有数据源都没给出数据",
    );
    expect(screen.getByTestId("candle-chart").textContent).toContain("日线");
    expect(screen.getAllByTestId("candle").length).toBeGreaterThan(1);
    fireEvent.click(screen.getByText("1 小时线"));
    expect(screen.getByText(/K 线数据不足（0 根）/)).toBeTruthy();
    expect(screen.getByText(/数据源没给成交时间/)).toBeTruthy();
  });

  it("says plainly when no quote came back", () => {
    render(
      <MarketDataBody
        d={{
          ...D,
          quote: {
            source: null,
            data: null,
            attempts: [
              { source: "ibkr", status: "NO_DATA", detail: "empty answer" },
            ],
          },
        }}
      />,
    );
    expect(screen.getByTestId("md-no-quote")).toBeTruthy();
    expect(screen.getByTestId("why-quote").textContent).toContain(
      "盈透没有数据",
    );
  });

  it("explains a server without sources instead of staying blank", async () => {
    const body = {
      meta: {
        ...META,
        status: "INSUFFICIENT_DATA",
        flags: ["NO_DATA_SOURCE_CONFIGURED", "BROKER_DATA_NOT_CONFIGURED"],
      },
      data: null,
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => json(body)),
    );
    render(<MarketDataPanel symbol="NVDA" />);
    await waitFor(() =>
      expect(screen.getByTestId("md-not-configured").textContent).toContain(
        "PQP_DATA_SOURCES",
      ),
    );
  });
});

describe("routes and search", () => {
  it("keeps the ticker next to a watch-list id", () => {
    expect(parseRef("2~NVDA")).toEqual({
      ticker: "NVDA",
      hintRef: "2",
      seedId: "2",
    });
    expect(parseRef("2")).toEqual({ ticker: null, hintRef: "2", seedId: "2" });
    expect(parseRef("adhoc:brk.b").ticker).toBe("BRK.B");
  });

  it("labels IBKR name matches and keeps the merge order", () => {
    const ib: CodeHit = {
      ticker: "MU",
      name: "MICRON TECHNOLOGY INC",
      kind: "STOCK",
      kind_label: "股票",
      instrument_ref: "adhoc:MU",
      page: "stock",
      verified: true,
      details: {},
      match: "NAME",
      source: "ibkr",
    };
    const rows = mergeHits([], [ib]);
    expect(rows[0]?.source).toBe("ibkr");
  });

  it("opens a watch-list hit with its ticker in the route", async () => {
    const sec = {
      meta: { ...META, status: "OK", flags: [] },
      data: {
        query: "nvda",
        flags: [],
        results: [
          {
            ticker: "NVDA",
            name: "NVIDIA",
            cik: null,
            in_watchlist: true,
            instrument_ref: "2",
            match: "EXACT",
          },
        ],
      },
    };
    const codes = {
      meta: { ...META, status: "OK", flags: [] },
      data: { query: "nvda", flags: [], results: [] },
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        json(String(url).includes("/search/codes") ? codes : sec),
      ),
    );
    render(<SymbolSearch target="stock" />);
    fireEvent.change(screen.getByLabelText("搜索股票"), {
      target: { value: "nvda" },
    });
    await waitFor(() => expect(screen.getByText("NVDA")).toBeTruthy());
    fireEvent.click(screen.getByText("NVDA"));
    expect(window.location.hash).toBe("#/stock/2~NVDA");
  });
});

describe("K-line chart", () => {
  it("draws one candle per complete bar, skips gaps and reads out the hovered bar", () => {
    const bars = [
      { t: "2026-12-17", o: 10, h: 12, l: 9, c: 11, v: 100 },
      { t: "2026-12-18", o: 11, h: 11.5, l: 9.5, c: 10, v: 200 },
      { t: "2026-12-19", o: null, h: null, l: null, c: 10, v: 50 },
      { t: "2026-12-20", o: 10, h: 13, l: 10, c: 12.5, v: 300 },
    ];
    render(<CandleChart bars={bars} title="日线" />);
    expect(screen.getAllByTestId("candle")).toHaveLength(3);
    expect(screen.getByTestId("candle-chart").textContent).toContain(
      "1 根缺开高低收",
    );
    const r = screen.getByTestId("candle-readout").textContent ?? "";
    expect(r).toContain("收 12.50");
    expect(r).toContain("2026-12-20");
  });
});
