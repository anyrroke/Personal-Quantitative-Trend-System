import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  BACKOFF_MAX_MS,
  HEARTBEAT_TIMEOUT_MS,
  WsClient,
  backoffDelay,
  type WsStatus,
} from "../src/api/ws";
import { vi } from "vitest";
import { FakeWebSocket } from "./helpers";

function make(now = () => Date.now()) {
  FakeWebSocket.instances = [];
  return new WsClient({
    url: "ws://test/api/v1/ws",
    WebSocketImpl: FakeWebSocket as unknown as typeof WebSocket,
    now,
  });
}
const last = (): FakeWebSocket =>
  FakeWebSocket.instances[FakeWebSocket.instances.length - 1]!;

describe("WsClient", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("back-off sequence is 1s → 2s → 4s → 8s → 16s → 30s cap", () => {
    expect([0, 1, 2, 3, 4, 5, 6, 10].map(backoffDelay)).toEqual([
      1000, 2000, 4000, 8000, 16000, 30000, 30000, 30000,
    ]);
    expect(BACKOFF_MAX_MS).toBe(30000);
  });

  it("reconnects with exponential back-off and re-subscribes all topics", () => {
    const c = make();
    const states: string[] = [];
    c.onStatus((s) => states.push(s.state));
    c.subscribe("quotes:AAPL", () => undefined);
    c.subscribe("risk_alerts", () => undefined);
    c.connect();
    expect(FakeWebSocket.instances).toHaveLength(1);
    last().open();
    expect(last().sent).toEqual([
      { op: "subscribe", topics: ["quotes:AAPL", "risk_alerts"] },
    ]);

    // drop the connection repeatedly without a successful open
    for (let i = 0; i < 7; i += 1) {
      last().serverClose(1006);
      vi.advanceTimersByTime(c.reconnectDelays[c.reconnectDelays.length - 1]!);
    }
    expect(c.reconnectDelays).toEqual([
      1000, 2000, 4000, 8000, 16000, 30000, 30000,
    ]);
    expect(FakeWebSocket.instances).toHaveLength(8);
    expect(c.getStatus().state).toBe("reconnecting");

    last().open();
    expect(c.getStatus().state).toBe("open");
    expect(c.getStatus().attempt).toBe(0);
    expect(last().sent).toEqual([
      { op: "subscribe", topics: ["quotes:AAPL", "risk_alerts"] },
    ]);
    expect(states).toContain("connecting");
    expect(states).toContain("reconnecting");

    // after a successful open the back-off restarts at 1 s
    last().serverClose(1006);
    expect(c.reconnectDelays[c.reconnectDelays.length - 1]).toBe(1000);
    c.close();
  });

  it("does not reconnect before the back-off delay elapses", () => {
    const c = make();
    c.connect();
    last().serverClose();
    vi.advanceTimersByTime(999);
    expect(FakeWebSocket.instances).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(FakeWebSocket.instances).toHaveLength(2);
    c.close();
  });

  it("stops on close code 4401 (unauthorized)", () => {
    const c = make();
    c.connect();
    last().open();
    last().serverClose(4401);
    vi.advanceTimersByTime(60_000);
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(c.getStatus().state).toBe("unauthorized");
  });

  it("sends subscribe / unsubscribe / ping and dispatches events", () => {
    const c = make();
    c.connect();
    last().open();
    const got: unknown[] = [];
    const off = c.subscribe("watchlist:w1", (e) => got.push(e.data));
    c.ping();
    last().receive({
      type: "event",
      topic: "watchlist:w1",
      data: { x: 1 },
      ts: new Date().toISOString(),
    });
    last().receive({
      type: "event",
      topic: "other",
      data: { x: 2 },
      ts: new Date().toISOString(),
    });
    off();
    expect(got).toEqual([{ x: 1 }]);
    expect(last().sent).toEqual([
      { op: "subscribe", topics: ["watchlist:w1"] },
      { op: "ping" },
      { op: "unsubscribe", topics: ["watchlist:w1"] },
    ]);
    expect(c.subscribedTopics()).toEqual([]);
    c.close();
  });

  it("tracks heartbeat and data latency", () => {
    let now = Date.parse("2026-12-01T00:00:10.000Z");
    const c = make(() => now);
    let status: WsStatus | null = null;
    c.onStatus((s) => (status = s));
    c.connect();
    last().open();
    last().receive({ type: "heartbeat", ts: "2026-12-01T00:00:09.750Z" });
    expect(status!.latencyMs).toBe(250);
    expect(status!.lastHeartbeatAt).toBe(now);
    now += 1000;
    last().receive({ type: "error", code: "UNKNOWN_TOPIC", message: "nope" });
    expect(status!.lastError).toBe("UNKNOWN_TOPIC: nope");
    c.close();
    expect(status!.state).toBe("closed");
  });

  it("treats a missing heartbeat as a dead connection and reconnects", () => {
    let now = 1_000_000;
    const c = make(() => now);
    c.connect();
    last().open();
    now += HEARTBEAT_TIMEOUT_MS + 1;
    vi.advanceTimersByTime(15_000);
    expect(c.getStatus().state).toBe("reconnecting");
    vi.advanceTimersByTime(1000);
    expect(FakeWebSocket.instances).toHaveLength(2);
    c.close();
  });

  it("close() stops reconnecting", () => {
    const c = make();
    c.connect();
    last().serverClose();
    c.close();
    vi.advanceTimersByTime(60_000);
    expect(FakeWebSocket.instances).toHaveLength(1);
  });
});
