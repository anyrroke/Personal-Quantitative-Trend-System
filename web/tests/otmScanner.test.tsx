import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { DeepOtmScanner } from "../src/components/DeepOtmScanner";
import { setLang } from "../src/i18n";
import { OptionsIntelPage } from "../src/pages/OptionsIntelPage";
import { envelope, json, mockFetch } from "./helpers";

const ROW = {
  symbol: "NVDA",
  contract: "NVDA270319P00100000",
  option_type: "PUT",
  strike: 100,
  expiration: "2027-03-19",
  spot: 134.63,
  bid: 1.7,
  ask: 1.88,
  mid: 1.79,
  last: 1.79,
  prev_close: 1.6,
  delta: -0.0858,
  gamma: 0.004,
  theta: -0.02,
  vega: 0.12,
  iv: 0.52,
  greeks_basis: "VENDOR",
  model_delta: -0.114,
  price_state: "OTM",
  otm_pct: 25.7224,
  moneyness: 0.7428,
  delta_class: "VERY_DEEP_OTM",
  classification: "VERY_DEEP_OTM",
  classification_confidence: "MEDIUM",
  dte: 87,
  dte_bucket: "61-90",
  open_interest: 184128,
  volume: 57741,
  volume_oi: 0.3136,
  multiplier: 100,
  unit_price: 1.79,
  unit_price_basis: "MID",
  day_premium: 10335639,
  single_trade_premium: null,
  risk: {
    side: "BUYER",
    max_loss_per_contract: 179,
    breakeven: 98.21,
    breakeven_distance_pct: -27.05,
    move_to_itm_pct: -25.72,
    spread_pct: 10.06,
    liquidity_risk: "MEDIUM",
    liquidity_reasons: ["WIDE_SPREAD"],
    delta: -0.0858,
    iv: 0.52,
    dte: 87,
    note: "Delta is not the probability of profit; a buyer can lose the whole premium.",
  },
  activity: "LARGE",
  tags: [],
  signals: ["LOW_DELTA_LARGE_PUT"],
  not_evaluated: ["VOLUME_ABOVE_HISTORY", "OI_CHANGE", "IV_JUMP"],
  direction: "UNKNOWN",
  multi_leg_partners: [],
  data_source: "cboe",
  data_timestamp: "2026-12-21T20:59:00+00:00",
  quote_timestamp: "2026-12-22T15:04:11+00:00",
  quality: "VALID",
  flags: ["DELTA_IS_NOT_PROBABILITY", "VENDOR_DELTA_INCONSISTENT_WITH_SPOT"],
};

const SCAN = {
  symbol: "NVDA",
  version: "otm-scan-v1",
  provider: "cboe",
  spot: 134.63,
  spot_at: "2026-12-22T15:04:11+00:00",
  newest_trade_at: "2026-12-21T20:59:59+00:00",
  counts: {
    contracts: 5144,
    expired_excluded: 180,
    matched: 1,
    by_class: { VERY_DEEP_OTM: 202, EXTREME_OTM: 1617 },
    invalid: 2,
    with_signals: 125,
  },
  rows: [ROW],
  total: 1,
  clusters: [
    {
      kind: "STRIKE_CLUSTER",
      type: "CALL",
      strikes: [137, 140, 141],
      contracts: [],
    },
  ],
  history_sessions: 0,
  history_rules: "NOT_EVALUATED_NO_HISTORY",
  flags: ["OPTION_DATA_FROM_EARLIER_SESSION", "HISTORY_UNAVAILABLE"],
  errors: {},
};

const META = {
  status: "PARTIAL" as const,
  trust: "UNVERIFIED" as const,
  sources: ["cboe options (delayed)"],
  flags: [
    "UNVERIFIED_SIGNAL",
    "NO_ADVICE",
    "FLOW_DIRECTION_UNKNOWN",
    "HISTORY_UNAVAILABLE",
  ],
};

function routes(scan: unknown = envelope(SCAN, META)) {
  const urls: URL[] = [];
  mockFetch((path, _init, url) => {
    urls.push(url);
    if (path.startsWith("/options/otm-scan/NVDA/contract/")) {
      return json(
        envelope(
          {
            ...ROW,
            iv_history: [],
            iv_history_note: "IV_HISTORY_UNAVAILABLE",
            multi_leg_note: null,
            spot_source: "cboe delayed current_price",
            spot_at: SCAN.spot_at,
            provider: "cboe",
            field_availability: {},
            version: "otm-scan-v1",
          },
          META,
        ),
      );
    }
    if (path.startsWith("/options/otm-scan/")) return json(scan);
    return json(envelope(null));
  });
  return urls;
}

describe("Deep OTM scanner", () => {
  it("is a tab of the Options Intelligence page", async () => {
    routes();
    render(<OptionsIntelPage />);
    fireEvent.click(screen.getByTestId("tab-otm"));
    expect(screen.getByTestId("otm-scanner")).toBeTruthy();
    expect(screen.getByTestId("otm-idle")).toBeTruthy();
  });

  it("sends the filters and shows the table, summary, clusters and flags in Chinese", async () => {
    const urls = routes();
    render(<DeepOtmScanner />);
    fireEvent.change(screen.getByTestId("otm-symbol"), {
      target: { value: "nvda" },
    });
    fireEvent.change(screen.getByTestId("otm-type"), {
      target: { value: "PUT" },
    });
    fireEvent.change(screen.getByLabelText("|Delta| 范围 max"), {
      target: { value: "0.1" },
    });
    fireEvent.change(screen.getByLabelText("隐含波动率 IV（%） min"), {
      target: { value: "40" },
    });
    fireEvent.change(screen.getByTestId("otm-sort"), {
      target: { value: "otm" },
    });
    fireEvent.click(screen.getByTestId("otm-run"));
    const table = await screen.findByTestId("otm-table");
    const q = urls[0]!.searchParams;
    expect(urls[0]!.pathname).toBe("/api/v1/options/otm-scan/NVDA");
    expect(q.get("option_type")).toBe("PUT");
    expect(q.get("delta_max")).toBe("0.1");
    expect(q.get("iv_min")).toBe("0.4"); // the form takes percent, the API a fraction
    expect(q.get("sort")).toBe("otm");
    expect(q.get("classes")).toBe("DEEP_OTM,VERY_DEEP_OTM,EXTREME_OTM");
    const row = within(table).getAllByTestId("otm-row")[0]!;
    expect(row.textContent).toContain("很深虚值");
    expect(row.textContent).toContain("$10,335,639");
    expect(row.textContent).toContain("25.72%");
    expect(screen.getByTestId("otm-summary").textContent).toContain("5,144");
    expect(screen.getByTestId("otm-clusters").textContent).toContain(
      "多个执行价集中成交",
    );
    expect(
      screen.getByText("期权成交量和 Greeks 来自上一个交易日"),
    ).toBeTruthy();
  });

  it("opens the contract detail with buyer risk and says direction is unknown", async () => {
    routes();
    render(<DeepOtmScanner initialSymbol="NVDA" />);
    fireEvent.click((await screen.findAllByTestId("otm-row"))[0]!);
    const detail = await screen.findByTestId("otm-detail");
    expect(detail.textContent).toContain("方向无法确认");
    expect(detail.textContent).toContain("$179");
    expect(detail.textContent).toContain("98.21");
    expect(detail.textContent).toContain("Delta 不是盈利概率");
    expect(screen.getByTestId("otm-iv-history").textContent).toContain("暂无");
  });

  it("shows DATA_SOURCE_UNAVAILABLE, never an empty-looking page", async () => {
    routes(
      envelope(
        {
          symbol: "NVDA",
          error: "DATA_SOURCE_UNAVAILABLE",
          detail: "cboe: ConnectError",
          rows: [],
          total: 0,
        },
        {
          status: "INSUFFICIENT_DATA",
          trust: "UNVERIFIED",
          flags: ["DATA_SOURCE_UNAVAILABLE"],
        },
      ),
    );
    render(<DeepOtmScanner initialSymbol="NVDA" />);
    const box = await screen.findByTestId("otm-no-source");
    expect(box.textContent).toContain("DATA_SOURCE_UNAVAILABLE");
    expect(box.textContent).toContain("cboe: ConnectError");
    expect(screen.queryByTestId("otm-table")).toBeNull();
  });

  it("polls while the first fetch is collecting", async () => {
    let n = 0;
    mockFetch(() => {
      n += 1;
      return json(
        n === 1
          ? envelope(
              { symbol: "NVDA", collecting: true },
              { status: "INSUFFICIENT_DATA", flags: ["OTM_SCAN_COLLECTING"] },
            )
          : envelope(SCAN, META),
      );
    });
    render(<DeepOtmScanner initialSymbol="NVDA" />);
    expect(await screen.findByTestId("otm-collecting")).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId("otm-table")).toBeTruthy(), {
      timeout: 5000,
    });
  }, 8000);

  it("switches to English", async () => {
    setLang("en");
    routes();
    render(<DeepOtmScanner initialSymbol="NVDA" />);
    const row = (await screen.findAllByTestId("otm-row"))[0]!;
    expect(row.textContent).toContain("Very deep OTM");
    expect(row.textContent).toContain("Put");
    expect(
      screen.getByText("Option volume and Greeks are from an earlier session"),
    ).toBeTruthy();
  });
});
