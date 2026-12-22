// Market sentiment page body (fear-greed-v1). Hand-made TEST DATA, no network.
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { SentimentOut } from "../src/api/sentiment";
import { bandClass, SentimentBody } from "../src/pages/MarketSentimentPage";

afterEach(cleanup);

function data(): SentimentOut {
  return {
    generated_at: "2026-12-18T22:00:00Z",
    unavailable: [],
    vix: {
      status: "OK",
      value: 16.4,
      value_source: "quote",
      level: "NORMAL",
      percentile_1y: 42,
      quote: {
        last: 16.4,
        prev_close: 15.9,
        time: "2026-12-18T20:45:00Z",
        source: "yahoo",
      },
      official_close: { date: "2026-12-17", close: 15.9 },
      term_structure: {
        vix_vix3m: { ratio: 0.85, state: "STEEP_CONTANGO", date: "2026-12-17" },
      },
      related: { VVIX: { date: "2026-12-17", close: 88.1 } },
      history: [
        { date: "2026-12-16", close: 15 },
        { date: "2026-12-17", close: 15.9 },
      ],
      flags: [],
    },
    fear_greed: {
      status: "OK",
      score: 68.2,
      band: "GREED",
      components_used: 5,
      as_of: "2026-12-18",
      rule_version: "fear-greed-v1",
      status_note: "UNVERIFIED",
      components: [
        {
          key: "momentum",
          label: "x",
          source: "Yahoo ^GSPC",
          proxy: false,
          status: "OK",
          score: 80,
          value: 0.04,
          percentile: 80,
          as_of: "2026-12-18",
        },
        {
          key: "put_call",
          label: "x",
          source: "Cboe",
          proxy: false,
          status: "NO_DATA",
          score: null,
        },
      ],
      history: [
        { date: "2026-12-17", score: 60, components_used: 5 },
        { date: "2026-12-18", score: 68.2, components_used: 5 },
      ],
    },
  };
}

describe("SentimentBody", () => {
  it("shows VIX, the index, its band and the components", () => {
    render(<SentimentBody d={data()} />);
    expect(screen.getByText("16.40")).toBeTruthy();
    expect(screen.getByText("+0.50")).toBeTruthy();
    expect(screen.getByText("68")).toBeTruthy();
    expect(screen.getByText(/贪婪/, { selector: "p.fg-score" })).toBeTruthy();
    expect(screen.getByText(/陡峭正价差/)).toBeTruthy();
    expect(screen.getByText("市场动量（标普 500 vs 125 日均线）")).toBeTruthy();
    expect(screen.getByText("取不到数据，未计入")).toBeTruthy();
    expect(screen.getByText(/数值和 CNN 官方的不会一样/)).toBeTruthy();
  });

  it("names unavailable inputs and falls back to the official close", () => {
    const d = data();
    d.unavailable = ["vix_quote", "hy_oas"];
    d.vix = {
      ...d.vix,
      value: 15.9,
      value_source: "official_close",
      quote: null,
    };
    d.fear_greed = {
      ...d.fear_greed,
      status: "INSUFFICIENT_DATA",
      score: null,
      components_used: 3,
    };
    render(<SentimentBody d={d} />);
    expect(
      screen.getByText(/暂时取不到：VIX 盘中报价、FRED 高收益利差/),
    ).toBeTruthy();
    expect(screen.getByText(/官方收盘 2026-12-17/)).toBeTruthy();
    expect(screen.getByText(/有效分项不足 4 个/)).toBeTruthy();
  });

  it("colours bands", () => {
    expect(bandClass("EXTREME_FEAR")).toBe("fg-fear");
    expect(bandClass("GREED")).toBe("fg-greed");
    expect(bandClass("NEUTRAL")).toBe("fg-neutral");
  });
});
