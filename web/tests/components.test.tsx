import { setLang } from "../src/i18n";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ApiError } from "../src/api/client";
import { STATUSES } from "../src/api/types";
import { LineChart } from "../src/components/charts/LineChart";
import { CandleChart } from "../src/components/charts/CandleChart";
import { MetaBar } from "../src/components/MetaBar";
import { EmptyState, ResourceView } from "../src/components/States";
import {
  RiskBadge,
  STATUS_LABEL,
  StatusBadge,
  TrustBadge,
} from "../src/components/StatusBadge";
import { UnverifiedBanner } from "../src/components/UnverifiedBanner";
import {
  MISSING,
  fmtDate,
  fmtNum,
  fmtPctUnits,
  fmtRatio,
  fmtText,
} from "../src/format";
import { envelope, meta } from "./helpers";

describe("StatusBadge", () => {
  it.each(STATUSES)("renders %s", (status) => {
    const { container } = render(<StatusBadge status={status} />);
    const el = container.querySelector(`[data-status="${status}"]`);
    expect(el?.textContent).toBe(STATUS_LABEL[status]);
  });

  it("renders UNVERIFIED trust", () => {
    const { container } = render(<StatusBadge status="UNVERIFIED" />);
    expect(
      container.querySelector('[data-status="UNVERIFIED"]')?.textContent,
    ).toBe("未复核");
  });

  it("TrustBadge distinguishes VERIFIED / UNVERIFIED", () => {
    render(
      <>
        <TrustBadge trust="VERIFIED" />
        <TrustBadge trust="UNVERIFIED" />
      </>,
    );
    expect(screen.getByText("已复核")).toBeTruthy();
    expect(screen.getByText("未复核")).toBeTruthy();
  });

  it("RiskBadge renders R0–R4 and missing as —", () => {
    const { container } = render(
      <>
        {(["R0", "R1", "R2", "R3", "R4"] as const).map((l) => (
          <RiskBadge key={l} level={l} />
        ))}
        <RiskBadge level={null} />
      </>,
    );
    expect(container.textContent).toBe("R0R1R2R3R4—");
  });
});

describe("MetaBar", () => {
  it("shows sources, as_of, known_at, trust, calibration and flags", () => {
    render(
      <MetaBar
        meta={meta({
          status: "STALE",
          trust: "UNVERIFIED",
          sources: ["a", "b"],
          flags: ["F1", "F2"],
          errors: ["e1"],
        })}
      />,
    );
    expect(screen.getByTestId("meta-sources").textContent).toBe("a, b");
    expect(screen.getByTestId("meta-as-of").textContent).toBe(
      "2026-11-30 22:00:00Z",
    );
    expect(screen.getByTestId("meta-known-at").textContent).toBe(
      "2026-11-30 22:05:00Z",
    );
    expect(screen.getByTestId("meta-flags").textContent).toContain("F1");
    expect(screen.getByTestId("meta-flags").textContent).toContain("原始代码");
    expect(screen.getByText("未校准")).toBeTruthy();
    expect(screen.getByText("数据过期")).toBeTruthy();
    expect(screen.getByText("未复核")).toBeTruthy();
    expect(screen.getByText("e1")).toBeTruthy();
  });

  it("renders missing provenance as —", () => {
    render(
      <MetaBar
        meta={meta({ as_of: null, known_at: null, sources: [], flags: [] })}
      />,
    );
    expect(screen.getByTestId("meta-sources").textContent).toBe(MISSING);
    expect(screen.getByTestId("meta-as-of").textContent).toBe(MISSING);
    expect(screen.getByTestId("meta-known-at").textContent).toBe(MISSING);
    expect(screen.getByTestId("meta-flags").textContent).toBe(MISSING);
  });
});

describe("States", () => {
  it("explains NO_DATA_SOURCE_CONFIGURED as no data source, not zero", () => {
    setLang("en"); // English wording asserted below
    render(
      <EmptyState
        meta={meta({
          status: "INSUFFICIENT_DATA",
          flags: ["NO_DATA_SOURCE_CONFIGURED"],
        })}
      />,
    );
    expect(screen.getByText("No data source configured")).toBeTruthy();
    expect(screen.getByTestId("no-data-source").textContent).toMatch(
      /not a zero value/,
    );
  });

  it("ResourceView renders loading / error / stale / unverified", () => {
    setLang("en"); // English wording asserted below
    const child = () => <p>CHILD</p>;
    const { rerender } = render(
      <ResourceView resource={{ kind: "loading" }} what="x">
        {child}
      </ResourceView>,
    );
    expect(screen.getByRole("status").textContent).toMatch(/Loading/);
    rerender(
      <ResourceView
        resource={{
          kind: "error",
          error: new ApiError("TIMEOUT", "slow", 504, "r9"),
        }}
        what="x"
      >
        {child}
      </ResourceView>,
    );
    expect(screen.getByRole("alert").textContent).toMatch(/TIMEOUT/);
    rerender(
      <ResourceView
        resource={{
          kind: "ok",
          envelope: envelope(
            { a: 1 },
            { status: "STALE", trust: "UNVERIFIED" },
          ) as never,
        }}
        what="x"
      >
        {child}
      </ResourceView>,
    );
    expect(screen.getByTestId("stale-notice")).toBeTruthy();
    expect(screen.getByTestId("unverified-notice")).toBeTruthy();
    expect(screen.getByText("CHILD")).toBeTruthy();
  });

  it("ResourceView renders INSUFFICIENT_DATA without children", () => {
    render(
      <ResourceView
        resource={{
          kind: "ok",
          envelope: envelope(null, { status: "INSUFFICIENT_DATA" }) as never,
        }}
        what="x"
      >
        {() => <p>CHILD</p>}
      </ResourceView>,
    );
    expect(screen.queryByText("CHILD")).toBeNull();
    expect(screen.getByTestId("insufficient-data")).toBeTruthy();
  });

  it("UnverifiedBanner has no dismiss control", () => {
    setLang("en"); // English wording asserted below
    render(<UnverifiedBanner />);
    const b = screen.getByTestId("valuation-unverified-banner");
    expect(b.textContent).toMatch(/pending independent review/);
    expect(b.textContent).toMatch(/disabled for decisions/);
    expect(b.querySelector("button")).toBeNull();
  });
});

describe("format: missing values are —, never 0", () => {
  it.each([null, undefined, Number.NaN, Number.POSITIVE_INFINITY])(
    "%s",
    (v) => {
      expect(fmtNum(v as number | null)).toBe(MISSING);
      expect(fmtRatio(v as number | null)).toBe(MISSING);
      expect(fmtPctUnits(v as number | null)).toBe(MISSING);
    },
  );
  it("formats real values including a true zero", () => {
    expect(fmtNum(0)).toBe("0.00");
    expect(fmtRatio(0.1234)).toBe("12.34%");
    expect(fmtPctUnits(1.5)).toBe("+1.50%");
    expect(fmtText(null)).toBe(MISSING);
    expect(fmtDate(null)).toBe(MISSING);
  });
});

describe("charts", () => {
  it("LineChart breaks on null values and draws nothing for no data", () => {
    const { container, rerender } = render(
      <LineChart
        title="Equity"
        points={[
          { label: "a", value: 1 },
          { label: "b", value: null },
          { label: "c", value: 2 },
          { label: "d", value: 3 },
        ]}
      />,
    );
    expect(container.querySelectorAll("path.line")).toHaveLength(2);
    expect(container.querySelector("svg")?.getAttribute("width")).toBe("100%");
    rerender(
      <LineChart title="Equity" points={[{ label: "a", value: null }]} />,
    );
    expect(container.querySelector("svg")).toBeNull();
  });

  it("CandleChart skips bars with missing OHLC", () => {
    const bar = (ts: string, close: number | null) => ({
      ts,
      open: 1,
      high: 3,
      low: 0.5,
      close,
      volume: 10,
      is_final: true,
    });
    render(
      <CandleChart
        bars={[
          bar("2026-01-01", 2),
          bar("2026-01-02", null),
          bar("2026-01-03", 0.8),
        ]}
      />,
    );
    expect(screen.getAllByTestId("candle")).toHaveLength(2);
  });
});

describe("flag texts", () => {
  it("translates known, prefixed and timeframe flags into Chinese", async () => {
    const { flagText } = await import("../src/flags");
    expect(flagText("UNVERIFIED_SIGNAL").text).toBe("研究信号，未经回测验证");
    expect(flagText("MOMENTUM:5m:MISSING").text).toBe("价格动量：5 分钟线缺失");
    expect(flagText("ENTRY_SAFETY:FUNDAMENTALS_NOT_AVAILABLE").text).toBe(
      "入场安全：没有基本面数据",
    );
    expect(
      flagText("SECTOR_BENCHMARK:SMH (sector-map-v1, SIC 3674)").text,
    ).toBe("行业基准：SMH");
    expect(flagText("CROSSCHECK_DISAGREE:revenue").tone).toBe("bad");
    expect(flagText("PRICE_NOT_AVAILABLE").text).toBe("价格不可用");
    expect(flagText("MOMENTUM_LIVE_BARS:5m=longbridge,1h=ibkr").text).toBe(
      "价格动量用券商行情：5 分钟线来自长桥、1 小时线来自盈透",
    );
  });

  it("shows each flag as its own item with the code as a tooltip", () => {
    render(
      <MetaBar meta={meta({ flags: ["NO_ADVICE", "MOMENTUM:15m:MISSING"] })} />,
    );
    const items = document.querySelectorAll(".flag-item");
    expect(items).toHaveLength(2);
    expect(items[1]?.getAttribute("title")).toBe("MOMENTUM:15m:MISSING");
    expect(items[1]?.textContent).toBe("价格动量：15 分钟线缺失");
  });
});
