import { describe, expect, it, vi } from "vitest";
import {
  ApiError,
  buildUrl,
  parseEnvelope,
  setUnauthenticatedHandler,
} from "../src/api/client";
import { api } from "../src/api/endpoints";
import { STATUSES } from "../src/api/types";
import { envelope, errorBody, json, mockFetch, never } from "./helpers";

describe("API client: envelope parsing", () => {
  it("parses meta, data and page", async () => {
    mockFetch(() =>
      json(
        envelope(
          [{ id: "w1", name: "Core", size: 3 }],
          {},
          { limit: 50, next_cursor: "c2" },
        ),
      ),
    );
    const env = await api.watchlists();
    expect(env.meta.status).toBe("OK");
    expect(env.meta.calibration).toBe("UNVALIDATED");
    expect(env.meta.sources).toEqual(["test-source"]);
    expect(env.data?.[0]?.name).toBe("Core");
    expect(env.page).toEqual({ limit: 50, next_cursor: "c2" });
  });

  it.each(STATUSES)("accepts meta.status %s", (status) => {
    expect(parseEnvelope(envelope(null, { status })).meta.status).toBe(status);
  });

  it("rejects an unknown status / trust / missing meta as INVALID_RESPONSE", () => {
    expect(() =>
      parseEnvelope({
        meta: { ...envelope(null).meta, status: "GREAT" },
        data: null,
      }),
    ).toThrow(ApiError);
    expect(() =>
      parseEnvelope({
        meta: { ...envelope(null).meta, trust: "MAYBE" },
        data: null,
      }),
    ).toThrow(/trust/);
    expect(() => parseEnvelope({ data: 1 })).toThrow(/envelope/);
  });

  it("keeps null data null (never coerces to 0 or [])", async () => {
    mockFetch(() =>
      json(
        envelope(null, {
          status: "INSUFFICIENT_DATA",
          flags: ["NO_DATA_SOURCE_CONFIGURED"],
        }),
      ),
    );
    const env = await api.marketOverview();
    expect(env.data).toBeNull();
    expect(env.meta.flags).toContain("NO_DATA_SOURCE_CONFIGURED");
  });

  it("builds relative /api/v1 URLs and drops empty query params", () => {
    expect(
      buildUrl("/watchlists", { limit: 10, cursor: null, as_of: undefined }),
    ).toBe("/api/v1/watchlists?limit=10");
    expect(buildUrl("/health")).toBe("/api/v1/health");
  });

  it("URL-encodes path ids", async () => {
    const f = mockFetch(() => json(envelope(null)));
    await api.instrument("a/b c");
    expect(String(f.mock.calls[0]?.[0])).toBe("/api/v1/instruments/a%2Fb%20c");
  });
});

describe("API client: error format", () => {
  it.each([
    [400, "VALIDATION_ERROR"],
    [403, "FORBIDDEN"],
    [404, "NOT_FOUND"],
    [429, "RATE_LIMITED"],
    [504, "TIMEOUT"],
    [500, "INTERNAL_ERROR"],
  ])("maps HTTP %i error body to %s", async (status, code) => {
    mockFetch(() => errorBody(code, "human text", status));
    const err = (await api.health().catch((e: unknown) => e)) as ApiError;
    expect(err).toBeInstanceOf(ApiError);
    expect(err.code).toBe(code);
    expect(err.message).toBe("human text");
    expect(err.requestId).toBe("req-1");
    expect(err.httpStatus).toBe(status);
  });

  it("falls back to the HTTP status when the body is not the contract format", async () => {
    mockFetch(() => new Response("<html>bad gateway</html>", { status: 422 }));
    const err = (await api.health().catch((e: unknown) => e)) as ApiError;
    expect(err.code).toBe("VALIDATION_ERROR");
  });

  it("reports network failures as NETWORK_ERROR", async () => {
    mockFetch(() => {
      throw new TypeError("Failed to fetch");
    });
    const err = (await api.health().catch((e: unknown) => e)) as ApiError;
    expect(err.code).toBe("NETWORK_ERROR");
  });

  it("times out via AbortController", async () => {
    mockFetch((_p, init) => {
      return new Promise<Response>((_res, rej) => {
        init.signal?.addEventListener("abort", () =>
          rej(new DOMException("aborted", "AbortError")),
        );
      });
    });
    const err = (await api
      .health({ timeoutMs: 20 })
      .catch((e: unknown) => e)) as ApiError;
    expect(err.code).toBe("TIMEOUT");
  });
});

describe("API client: credentials and CSRF", () => {
  it("sends credentials: include on every request", async () => {
    const f = mockFetch(() => json(envelope(null)));
    await api.health();
    await api.logout();
    for (const call of f.mock.calls)
      expect(call[1]?.credentials).toBe("include");
  });

  it("adds X-Requested-With: pqp-web to POSTs only", async () => {
    const f = mockFetch(() =>
      json(envelope({ run_id: "r1", status: "QUEUED" })),
    );
    await api.submitBacktest({
      strategy: {},
      start: "2020-01-01",
      end: "2021-01-01",
    });
    await api.sizing({
      symbol: "X",
      entry_price: 1,
      equity: 1,
      available_cash: 1,
    });
    await api.portfolioAnalysis({
      base_currency: "USD",
      cash: 0,
      holdings: [],
    });
    await api.health();
    const [b, s, p, g] = f.mock.calls.map(
      (c) => c[1]?.headers as Record<string, string>,
    );
    expect(b?.["X-Requested-With"]).toBe("pqp-web");
    expect(s?.["X-Requested-With"]).toBe("pqp-web");
    expect(p?.["X-Requested-With"]).toBe("pqp-web");
    expect(g?.["X-Requested-With"]).toBeUndefined();
    expect(f.mock.calls[0]?.[1]?.method).toBe("POST");
    expect(JSON.parse(String(f.mock.calls[0]?.[1]?.body))).toEqual({
      strategy: {},
      start: "2020-01-01",
      end: "2021-01-01",
    });
  });

  it("never puts an Authorization header or token in requests", async () => {
    const f = mockFetch(() =>
      json(envelope({ user: { id: "1", username: "u", permissions: [] } })),
    );
    await api.login("u", "pw");
    await api.me();
    for (const call of f.mock.calls) {
      const h = call[1]?.headers as Record<string, string>;
      expect(Object.keys(h).map((k) => k.toLowerCase())).not.toContain(
        "authorization",
      );
    }
  });
});

describe("API client: 401 → refresh", () => {
  it("refreshes once and retries the original request", async () => {
    let meCalls = 0;
    const f = mockFetch((path) => {
      if (path === "/auth/refresh")
        return json(
          envelope({ user: { id: "1", username: "u", permissions: [] } }),
        );
      meCalls += 1;
      return meCalls === 1
        ? errorBody("UNAUTHENTICATED", "expired", 401)
        : json(envelope({ ok: 1 }));
    });
    const env = await api.marketOverview();
    expect(env.data).toEqual({ ok: 1 });
    const paths = f.mock.calls.map((c) => [c[1]?.method, String(c[0])]);
    expect(paths).toEqual([
      ["GET", "/api/v1/market/overview"],
      ["POST", "/api/v1/auth/refresh"],
      ["GET", "/api/v1/market/overview"],
    ]);
    expect(
      (f.mock.calls[1]?.[1]?.headers as Record<string, string>)[
        "X-Requested-With"
      ],
    ).toBe("pqp-web");
  });

  it("redirects to login when refresh fails", async () => {
    const onUnauth = vi.fn();
    setUnauthenticatedHandler(onUnauth);
    const f = mockFetch(() => errorBody("UNAUTHENTICATED", "no session", 401));
    const err = (await api
      .marketOverview()
      .catch((e: unknown) => e)) as ApiError;
    expect(err.code).toBe("UNAUTHENTICATED");
    expect(onUnauth).toHaveBeenCalledTimes(1);
    expect(f).toHaveBeenCalledTimes(2); // original + one refresh, no retry loop
  });

  it("redirects when the retried request is still 401", async () => {
    const onUnauth = vi.fn();
    setUnauthenticatedHandler(onUnauth);
    const f = mockFetch((path) =>
      path === "/auth/refresh"
        ? json(envelope(null))
        : errorBody("UNAUTHENTICATED", "still", 401),
    );
    await expect(api.watchlists()).rejects.toBeInstanceOf(ApiError);
    expect(f).toHaveBeenCalledTimes(3);
    expect(onUnauth).toHaveBeenCalledTimes(1);
  });

  it("default handler sets the login hash", async () => {
    mockFetch(() => errorBody("UNAUTHENTICATED", "x", 401));
    await api.me().catch(() => undefined);
    expect(window.location.hash).toBe("#/login");
  });

  it("does not try to refresh on a failed login", async () => {
    const onUnauth = vi.fn();
    setUnauthenticatedHandler(onUnauth);
    const f = mockFetch(() =>
      errorBody("UNAUTHENTICATED", "bad credentials", 401),
    );
    await expect(api.login("u", "wrong")).rejects.toMatchObject({
      code: "UNAUTHENTICATED",
    });
    expect(f).toHaveBeenCalledTimes(1);
    expect(onUnauth).not.toHaveBeenCalled();
  });

  it("shares one refresh between concurrent 401s", async () => {
    let refreshes = 0;
    const seen = new Set<string>();
    mockFetch(async (path) => {
      if (path === "/auth/refresh") {
        refreshes += 1;
        return json(envelope(null));
      }
      if (!seen.has(path)) {
        seen.add(path);
        return errorBody("UNAUTHENTICATED", "x", 401);
      }
      return json(envelope({ path }));
    });
    await Promise.all([
      api.marketOverview(),
      api.watchlists(),
      api.portfolio(),
    ]);
    expect(refreshes).toBe(1);
  });

  it("covers every contract endpoint with the right method and path", async () => {
    const f = mockFetch(() => json(envelope(null)));
    await api.login("u", "p");
    await api.refresh();
    await api.logout();
    await api.me();
    await api.health();
    await api.marketOverview({ as_of: "2026-01-01" });
    await api.watchlists({ limit: 5 });
    await api.watchlist("w");
    await api.instrument("i");
    await api.bars("i");
    await api.instrumentIntelligence("i");
    await api.valuation("i");
    await api.submitBacktest({ strategy: {}, start: "a", end: "b" });
    await api.backtest("r");
    await api.portfolio();
    await api.portfolioAnalysis({
      base_currency: "USD",
      cash: 0,
      holdings: [],
    });
    await api.portfolioRisk();
    await api.sizing({
      symbol: "s",
      entry_price: 1,
      equity: 1,
      available_cash: 1,
    });
    await api.intelligenceFeed();
    await api.createReport("research", "s");
    await api.reports();
    await api.report("x");
    await api.submitWatchlistAnalysis("w");
    await api.jobs();
    await api.job("j");
    expect(f.mock.calls.map((c) => `${c[1]?.method} ${String(c[0])}`)).toEqual([
      "POST /api/v1/auth/login",
      "POST /api/v1/auth/refresh",
      "POST /api/v1/auth/logout",
      "GET /api/v1/auth/me",
      "GET /api/v1/health",
      "GET /api/v1/market/overview?as_of=2026-01-01",
      "GET /api/v1/watchlists?limit=5",
      "GET /api/v1/watchlists/w",
      "GET /api/v1/instruments/i",
      "GET /api/v1/instruments/i/bars?interval=1d",
      "GET /api/v1/instruments/i/intelligence",
      "GET /api/v1/instruments/i/valuation",
      "POST /api/v1/backtests",
      "GET /api/v1/backtests/r",
      "GET /api/v1/portfolio",
      "POST /api/v1/portfolio/analysis",
      "GET /api/v1/portfolio/risk",
      "POST /api/v1/sizing",
      "GET /api/v1/intelligence/feed",
      "POST /api/v1/reports",
      "GET /api/v1/reports",
      "GET /api/v1/reports/x",
      "POST /api/v1/jobs/watchlist-analysis",
      "GET /api/v1/jobs",
      "GET /api/v1/jobs/j",
    ]);
  });

  it("does not leave a hanging request when the caller aborts", async () => {
    mockFetch((_p, init) => {
      return new Promise<Response>((_r, rej) =>
        init.signal?.addEventListener("abort", () => rej(new Error("abort"))),
      );
    });
    const c = new AbortController();
    const p = api.health({ signal: c.signal });
    c.abort();
    await expect(p).rejects.toMatchObject({ code: "NETWORK_ERROR" });
    void never;
  });
});
