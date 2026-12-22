import { vi } from "vitest";
import type { Meta } from "../src/api/types";

export function meta(over: Partial<Meta> = {}): Meta {
  return {
    status: "OK",
    trust: "VERIFIED",
    calibration: "UNVALIDATED",
    as_of: "2026-11-30T22:00:00+00:00",
    known_at: "2026-11-30T22:05:00+00:00",
    sources: ["test-source"],
    flags: [],
    errors: [],
    request_id: "abc123",
    ...over,
  };
}

export function envelope(
  data: unknown,
  over: Partial<Meta> = {},
  page?: { limit: number; next_cursor: string | null },
) {
  return page ? { meta: meta(over), data, page } : { meta: meta(over), data };
}

export const NO_SOURCE = envelope(null, {
  status: "INSUFFICIENT_DATA",
  flags: ["NO_DATA_SOURCE_CONFIGURED"],
  sources: [],
});

export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export function errorBody(
  code: string,
  message = "boom",
  status = 500,
): Response {
  return json({ error: { code, message, request_id: "req-1" } }, status);
}

export type Handler = (
  path: string,
  init: RequestInit,
  url: URL,
) => Response | Promise<Response>;

/** Installs a mocked fetch; `path` is the pathname relative to /api/v1. */
export function mockFetch(handler: Handler) {
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://localhost");
    const path = url.pathname.replace(/^\/api\/v1/, "");
    return handler(path, init ?? {}, url);
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

/** Route table: "GET /path" → body (200 envelope) or a Response factory. */
export function mockRoutes(routes: Record<string, unknown | (() => Response)>) {
  return mockFetch((path, init) => {
    const key = `${init.method ?? "GET"} ${path}`;
    if (!(key in routes)) return errorBody("NOT_FOUND", `no route ${key}`, 404);
    const r = routes[key];
    return typeof r === "function" ? (r as () => Response)() : json(r);
  });
}

export function never(): Promise<Response> {
  return new Promise<Response>(() => undefined);
}

export class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  readyState = 0;
  sent: unknown[] = [];
  onopen: ((ev: Event) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  constructor(public url: string) {
    FakeWebSocket.instances.push(this);
  }
  send(data: string): void {
    this.sent.push(JSON.parse(data));
  }
  close(code = 1000): void {
    this.readyState = 3;
    this.onclose?.({ code } as CloseEvent);
  }
  // test controls
  open(): void {
    this.readyState = 1;
    this.onopen?.(new Event("open"));
  }
  serverClose(code = 1006): void {
    this.readyState = 3;
    this.onclose?.({ code } as CloseEvent);
  }
  receive(msg: unknown): void {
    this.onmessage?.({ data: JSON.stringify(msg) } as MessageEvent);
  }
}
