import { act, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { App, NAV } from "../src/App";
import { WsClient } from "../src/api/ws";
import { parseHash } from "../src/state/router";
import { FakeWebSocket, NO_SOURCE, envelope, json, mockFetch } from "./helpers";
import { setLang } from "../src/i18n";

// these page tests were written against the English UI: run them in English
beforeEach(() => setLang("en"));

describe("hash router", () => {
  it("parses pages and params", () => {
    expect(parseHash("")).toEqual({ page: "market", param: null });
    expect(parseHash("#/research/AAPL%20US")).toEqual({
      page: "research",
      param: "AAPL US",
    });
    expect(parseHash("#/login")).toEqual({ page: "login", param: null });
  });
});

describe("App shell", () => {
  it("shows navigation for all seven pages, connection state and latency", async () => {
    FakeWebSocket.instances = [];
    mockFetch((path) =>
      path === "/auth/me"
        ? json(
            envelope({ user: { id: "1", username: "alice", permissions: [] } }),
          )
        : json(NO_SOURCE),
    );
    const factory = () =>
      new WsClient({
        url: "ws://t/api/v1/ws",
        WebSocketImpl: FakeWebSocket as unknown as typeof WebSocket,
      });
    window.location.hash = "#/market";
    render(<App wsFactory={factory} />);
    expect(await screen.findByText("alice")).toBeTruthy();
    expect(
      screen.getByRole("navigation", { name: "Main" }).querySelectorAll("a"),
    ).toHaveLength(NAV.length);
    expect(screen.getByTestId("ws-state").dataset["state"]).toBe("connecting");
    act(() => FakeWebSocket.instances[0]!.open());
    expect(screen.getByTestId("ws-state").dataset["state"]).toBe("open");
    act(() =>
      FakeWebSocket.instances[0]!.receive({
        type: "heartbeat",
        ts: new Date(Date.now() - 120).toISOString(),
      }),
    );
    expect(screen.getByTestId("ws-latency").textContent).toMatch(/\d+ ms/);
    act(() => FakeWebSocket.instances[0]!.serverClose(1006));
    expect(screen.getByTestId("ws-state").textContent).toMatch(/reconnecting/);
    // subscribed to risk_alerts on the market page
    expect(FakeWebSocket.instances[0]!.sent).toContainEqual({
      op: "subscribe",
      topics: ["risk_alerts"],
    });
  });

  it("renders the login page on #/login", () => {
    window.location.hash = "#/login";
    render(<App wsFactory={() => null} />);
    expect(screen.getByRole("form", { name: "Sign in" })).toBeTruthy();
  });
});
