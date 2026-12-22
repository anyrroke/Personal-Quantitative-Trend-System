/** Language switch (zh default, en on toggle, kept in localStorage). TEST DATA only. */
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { MetaBar } from "../src/components/MetaBar";
import { flagText } from "../src/flags";
import { LangToggle, getLang, pick, setLang, tr } from "../src/i18n";
import type { Meta } from "../src/api/types";

const META: Meta = {
  status: "PARTIAL",
  trust: "UNVERIFIED",
  calibration: "UNVALIDATED",
  as_of: null,
  known_at: null,
  sources: ["longbridge"],
  flags: ["MOMENTUM:5m:MISSING", "NO_ADVICE"],
  errors: [],
  request_id: "t",
};

afterEach(() => {
  cleanup();
  act(() => setLang("zh"));
});

describe("i18n", () => {
  it("defaults to Chinese and switches to English", () => {
    expect(getLang()).toBe("zh");
    expect(tr("中", "en")).toBe("中");
    act(() => setLang("en"));
    expect(tr("中", "en")).toBe("en");
    expect(pick(1, 2)).toBe(2);
    expect(localStorage.getItem("pqp.lang")).toBe("en");
  });

  it("the toggle flips the language and its own label", () => {
    render(<LangToggle />);
    const b = screen.getByTestId("lang-toggle");
    expect(b.textContent).toBe("EN");
    fireEvent.click(b);
    expect(getLang()).toBe("en");
    expect(screen.getByTestId("lang-toggle").textContent).toBe("中文");
  });

  it("flags and the provenance strip follow the language", () => {
    act(() => setLang("en"));
    expect(flagText("MOMENTUM:5m:MISSING").text).toBe(
      "Momentum: 5-minute bars missing",
    );
    expect(flagText("NO_ADVICE").text).toBe("Not investment advice");
    expect(flagText("MOMENTUM_LIVE_BARS:5m=longbridge").text).toBe(
      "Momentum uses broker data: 5-minute bars from Longbridge",
    );
    expect(flagText("SOME_NEW_CODE").text).toBe("Some new code");
    render(<MetaBar meta={META} />);
    expect(screen.getByText("Status")).toBeTruthy();
    expect(screen.getByText("Partial")).toBeTruthy();
    expect(screen.getByText("Not calibrated")).toBeTruthy();
    expect(screen.getByText("Not investment advice")).toBeTruthy();
  });
});
